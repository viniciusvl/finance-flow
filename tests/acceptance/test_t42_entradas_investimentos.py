"""Aceite da T42: entradas, investimentos, saldo após cada registro e lembrete do dia 1.

Spec: specs/tasks/T42-entradas-investimentos-saldo.md
"""

import json
import re
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from cryptography.fernet import Fernet

from app import messages as M
from app.bot import BotService
from app.crypto import TokenCipher
from app.idempotency import IdempotencyStore
from app.lembrete import LembreteEntradas, chave_lembrete
from app.movimentos import RegistroPendente
from app.payment_extractor import PaymentExtractor
from app.pending_store import PendingStore
from app.prompts import ROUTER_CRITERIA, ROUTER_FALLBACK_SYSTEM_PROMPT, ROUTER_INSTRUCTIONS
from app.router import DeepSeekIntentFallback, Intencao, IntentRouter, Rota
from app.sheet_schema import SheetSchema
from app.template_anual import ABAS, escolher_local
from app.user_sheets import UserSheets
from app.users import UserRepository

pytestmark = pytest.mark.task("T42")

TZ = ZoneInfo("America/Sao_Paulo")
USER = 111
SCHEMA = SheetSchema.from_dict(
    {
        "aba": "Gastos",
        "colunas": [
            {"nome": "Data", "campo": "data", "tipo": "data"},
            {"nome": "Descrição", "campo": "descricao", "tipo": "texto"},
            {"nome": "Valor", "campo": "valor_compra", "tipo": "moeda"},
            {"nome": "ID", "campo": "id", "tipo": "texto"},
        ],
    }
)
CABECALHO = ["Categoria", "Descrição", "Data", "Parcela", "Pagamento", "Valor"]
EM_JANEIRO = datetime(2027, 1, 5, 10, 0, tzinfo=TZ)


# --- planilha falsa (modelo anual com as fórmulas do resumo) -------------------------------------

_A1 = re.compile(r"^([A-Z]+)(\d+)$")


def _coluna(letras):
    numero = 0
    for letra in letras:
        numero = numero * 26 + ord(letra) - 64
    return numero


def _ref(ref):
    m = _A1.match(ref)
    return int(m.group(2)), _coluna(m.group(1))


def _intervalo(intervalo):
    intervalo = intervalo.split("!")[-1]
    inicio, _, fim = intervalo.partition(":")
    (l1, c1), (l2, c2) = _ref(inicio), _ref(fim or inicio)
    return l1, c1, l2, c2


def _num(valor):
    if valor in (None, ""):
        return Decimal(0)
    return Decimal(str(valor))


class Aba:
    def __init__(self, titulo):
        self.title = titulo
        self.cells = {}
        self.escritas = []

    def __getitem__(self, ref):
        return self.cells.get(_ref(ref), "")

    def __setitem__(self, ref, valor):
        self.cells[_ref(ref)] = valor

    def row_values(self, linha):
        return [self.cells.get((linha, c), "") for c in range(1, 18)]

    def get(self, intervalo, **kwargs):
        l1, c1, l2, c2 = _intervalo(intervalo)
        linhas = [
            [self.cells.get((r, c), "") for c in range(c1, c2 + 1)] for r in range(l1, l2 + 1)
        ]
        while linhas and not any(v not in ("", None) for v in linhas[-1]):
            linhas.pop()  # como a API: linhas vazias no fim não vêm
        return linhas

    def update(self, range_name=None, values=None, value_input_option=None):
        l1, c1, _, _ = _intervalo(range_name)
        for i, linha in enumerate(values):
            for j, valor in enumerate(linha):
                self.cells[(l1 + i, c1 + j)] = valor
        self.escritas.append(range_name)
        return {}

    def batch_update(self, data, value_input_option=None):
        for item in data:
            self.update(item["range"], item["values"], value_input_option)
        return {}

    def soma(self, intervalo):
        l1, c1, l2, c2 = _intervalo(intervalo)
        return sum(
            (_num(self.cells.get((r, c))) for r in range(l1, l2 + 1) for c in range(c1, c2 + 1)),
            Decimal(0),
        )


class Planilha:
    """Modelo anual: 12 abas + "Investimentos"; B9:E9 e O10 calculados como as fórmulas."""

    def __init__(self, titulo="2027 - Controle de gastos"):
        self.title = titulo
        self.abas = {aba: Aba(aba) for aba in ABAS.values()}
        for aba in self.abas.values():
            for indice, nome in enumerate(CABECALHO):
                aba.cells[(30, 11 + indice)] = nome
        self.abas["Investimentos"] = Aba("Investimentos")
        self.batch_gets = []
        self.falhar_resumo = False

    def worksheets(self):
        return list(self.abas.values())

    def worksheet(self, titulo):
        if titulo not in self.abas:
            raise KeyError(titulo)
        return self.abas[titulo]

    def _resumo(self, aba):
        entradas = aba.soma("I5:I15")
        saidas = aba.soma("P6:P24") + aba.soma("P31:P105")
        investido = aba.soma("I20:I24")
        return [entradas, saidas, investido, entradas - saidas - investido]

    def values_batch_get(self, ranges, params=None):
        self.batch_gets.append((list(ranges), params))
        if self.falhar_resumo:
            raise RuntimeError("API fora do ar")
        blocos = []
        for intervalo in ranges:
            aba = intervalo.split("!")[0].strip("'")
            if aba == "Investimentos":
                total = sum((self.abas[a].soma("I20:I24") for a in ABAS.values()), Decimal(0))
                valores = [[float(total)]]
            else:
                valores = [[float(v) for v in self._resumo(self.abas[aba])]]
            blocos.append({"range": intervalo, "values": valores})
        return {"valueRanges": blocos}

    def escritas(self):
        return [(a.title, r) for a in self.abas.values() for r in a.escritas]


class FakeGoogle:
    def __init__(self, planilha):
        self.planilha = planilha

    def client(self, token):
        planilha = self.planilha
        return SimpleNamespace(open_by_key=lambda sheet_id: planilha)


class FakeCredentials:
    async def access_token(self, t_id):
        return "token-1"


class FakeRepo:
    def get_sheet(self, t_id):
        return "sheet-1"


# --- bot, LLM e Telegram falsos ------------------------------------------------------------------


class FakeTelegram:
    def __init__(self):
        self.sent, self.edits, self.answers = [], [], []

    async def send_message(self, chat_id, text, reply_markup=None):
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})
        return {"message_id": 99}

    async def edit_message_text(self, chat_id, message_id, text, reply_markup=None):
        self.edits.append({"text": text, "reply_markup": reply_markup})

    async def answer_callback_query(self, callback_query_id, text=None):
        self.answers.append(text)
        return True


class FakeRouter:
    def __init__(self, intencao):
        self.intencao = intencao

    async def route(self, texto):
        return Rota(self.intencao, 0.95, origem="jev")


class FakeLLM:
    """Cliente OpenAI falso: devolve as respostas em sequência e guarda as mensagens."""

    def __init__(self, *respostas):
        self.respostas = list(respostas)
        self.chamadas = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **kwargs):
        self.chamadas.append(kwargs["messages"])
        resposta = self.respostas.pop(0)
        conteudo = resposta if isinstance(resposta, str) else json.dumps(resposta)
        msg = SimpleNamespace(content=conteudo)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


def montar(tmp_path, intencao, *respostas, planilha=None, sheets=None):
    planilha = planilha if planilha is not None else Planilha()
    if sheets is None:
        sheets = UserSheets(
            FakeCredentials(), FakeRepo(), SCHEMA, client_factory=FakeGoogle(planilha).client
        )
    llm = FakeLLM(*respostas)
    extractor = PaymentExtractor(api_key="x", schema=SCHEMA, client=llm)
    store = PendingStore(str(tmp_path / "bot.db"), model=RegistroPendente)
    store.init()
    telegram = FakeTelegram()
    bot = BotService(
        telegram,
        None,
        FakeRouter(intencao),
        extractor,
        None,
        store,
        None,
        allowed_user_ids={USER},
        clock=lambda: EM_JANEIRO,
        sheets=sheets,
    )
    return SimpleNamespace(
        bot=bot, telegram=telegram, planilha=planilha, llm=llm, store=store, sheets=sheets
    )


def mensagem(texto, quando=EM_JANEIRO):
    return {
        "message": {
            "message_id": 10,
            "date": int(quando.timestamp()),
            "from": {"id": USER, "first_name": "Vini"},
            "chat": {"id": USER},
            "text": texto,
        }
    }


def toque(data):
    return {
        "callback_query": {
            "id": "cb1",
            "from": {"id": USER, "first_name": "Vini"},
            "message": {"message_id": 20, "chat": {"id": USER}},
            "data": data,
        }
    }


def id_do_pendente(enviada):
    botao = enviada["reply_markup"]["inline_keyboard"][0][0]
    assert botao["text"] == "✅ Confirmar"
    return botao["callback_data"].split(":", 1)[1]


def entrada_json(valor="5.000,00", descricao="Salário", data="2027-01-05"):
    return {
        "is_entrada": True,
        "valor": valor,
        "descricao": descricao,
        "data": data,
        "motivo": None,
    }


def investimento_json(valor="500,00", local="Tesouro"):
    return {"is_investimento": True, "valor": valor, "local": local, "motivo": None}


# --- 1. roteador ---------------------------------------------------------------------------------


def test_intencoes_novas_existem_e_os_criterios_descrevem_cada_uma():
    assert {i.value for i in Intencao} == {
        "escrita",
        "entrada",
        "investimento",
        "leitura",
        "outro",
    }
    assert set(ROUTER_CRITERIA) == {i.value for i in Intencao}
    for criterio in ROUTER_CRITERIA.values():
        assert "Exemplos" in criterio and "NÃO é" in criterio
    assert "recebi 5.000 de salário" in ROUTER_CRITERIA["entrada"]
    assert "transferi 500 pra minha poupança" in ROUTER_CRITERIA["investimento"]
    assert "paguei a fatura do cartão" in ROUTER_CRITERIA["escrita"]
    assert "qual meu saldo?" in ROUTER_CRITERIA["leitura"]
    assert "quanto investi esse ano?" in ROUTER_CRITERIA["leitura"]
    fallback = ROUTER_FALLBACK_SYSTEM_PROMPT.format(**ROUTER_CRITERIA)
    for intencao in Intencao:
        assert f'"{intencao.value}"' in fallback
        assert f"- {intencao.value}: {ROUTER_CRITERIA[intencao.value]}" in fallback
    assert "investimento" in ROUTER_INSTRUCTIONS and "entrada" in ROUTER_INSTRUCTIONS


class FakeHttp:
    def __init__(self, choice):
        self.choice = choice
        self.bodies = []

    async def post(self, url, headers=None, json=None):
        self.bodies.append(json)
        probs = {i.value: 0.01 for i in Intencao}
        probs[self.choice] = 0.96
        data = {
            "model": "jev",
            "answers": {"intencao": {"choice": self.choice, "probabilities": probs}},
        }
        return SimpleNamespace(status_code=200, headers={}, json=lambda: data)

    async def aclose(self):
        pass


@pytest.mark.parametrize(
    ("texto", "choice", "esperada"),
    [
        ("recebi 5.000 de salário", "entrada", Intencao.ENTRADA),
        ("investi 500 no Tesouro", "investimento", Intencao.INVESTIMENTO),
        ("paguei a fatura", "escrita", Intencao.ESCRITA),
        ("qual meu saldo?", "leitura", Intencao.LEITURA),
    ],
)
async def test_jev_classifica_as_intencoes_novas(texto, choice, esperada):
    http = FakeHttp(choice)
    router = IntentRouter(api_key="k", http=http)
    rota = await router.route(texto)
    assert rota.intencao is esperada
    criterios = http.bodies[0]["questions"]["intencao"]["criteria"]
    assert {"entrada", "investimento"} <= set(criterios)


@pytest.mark.parametrize("intencao", ["entrada", "investimento"])
async def test_fallback_classifica_as_intencoes_novas(intencao):
    llm = FakeLLM({"intencao": intencao, "confianca": 0.9})
    router = IntentRouter(api_key="", fallback=DeepSeekIntentFallback(api_key="x", client=llm))
    rota = await router.route("guardei 200 na caixinha")
    assert rota.intencao is Intencao(intencao)
    assert rota.origem == "fallback"


# --- 2. entrada ----------------------------------------------------------------------------------


async def test_entrada_previa_confirmar_grava_em_g5_i15_e_mostra_o_resumo(tmp_path):
    t = montar(tmp_path, Intencao.ENTRADA, entrada_json())
    await t.bot.handle_update(mensagem("recebi 5.000 de salário"))

    previa = t.telegram.sent[-1]
    assert "💰 Entrada: Salário · R$ 5.000,00 · 05/01/2027" in previa["text"]
    pid = id_do_pendente(previa)
    assert t.planilha.escritas() == []  # nada gravado antes de confirmar

    await t.bot.handle_update(toque(f"confirm:{pid}"))

    jan = t.planilha.abas["Jan"]
    assert (jan["G5"], jan["H5"], jan["I5"]) == ("2027-01-05", "Salário", 5000.0)
    texto = t.telegram.edits[-1]["text"]
    assert "Entrada registrada" in texto
    assert (
        "📊 Resumo de Janeiro\n"
        "• Entradas: R$ 5.000,00\n"
        "• Saídas: R$ 0,00\n"
        "• Investido: R$ 0,00\n"
        "• Saldo atual: R$ 5.000,00\n"
        "📈 Total investido em 2027: R$ 0,00"
    ) in texto
    # Resumo lido numa chamada só (batchGet) e sem formatação.
    assert t.planilha.batch_gets == [
        (["'Jan'!B9:E9", "'Investimentos'!O10"], {"valueRenderOption": "UNFORMATTED_VALUE"})
    ]
    assert t.store.get(pid) is None


async def test_segunda_entrada_vai_para_a_proxima_linha_livre(tmp_path):
    planilha = Planilha()
    planilha.abas["Jan"]["G5"] = "2027-01-02"
    planilha.abas["Jan"]["H5"] = "Freela"
    planilha.abas["Jan"]["I5"] = 1200
    t = montar(tmp_path, Intencao.ENTRADA, entrada_json(), planilha=planilha)
    await t.bot.handle_update(mensagem("recebi 5.000 de salário"))
    await t.bot.handle_update(toque(f"confirm:{id_do_pendente(t.telegram.sent[-1])}"))
    jan = planilha.abas["Jan"]
    assert (jan["H6"], jan["I6"]) == ("Salário", 5000.0)
    assert "• Entradas: R$ 6.200,00" in t.telegram.edits[-1]["text"]


async def test_entrada_confirmada_por_texto_tambem_grava(tmp_path):
    t = montar(tmp_path, Intencao.ENTRADA, entrada_json())
    await t.bot.handle_update(mensagem("recebi 5.000 de salário"))
    await t.bot.handle_update(mensagem("sim"))
    assert t.planilha.abas["Jan"]["I5"] == 5000.0
    assert "📊 Resumo de Janeiro" in t.telegram.sent[-1]["text"]


async def test_entrada_cancelada_nao_grava(tmp_path):
    t = montar(tmp_path, Intencao.ENTRADA, entrada_json())
    await t.bot.handle_update(mensagem("recebi 5.000 de salário"))
    await t.bot.handle_update(toque(f"cancel:{id_do_pendente(t.telegram.sent[-1])}"))
    assert t.planilha.escritas() == []


async def test_entrada_sem_valor_pergunta_o_valor(tmp_path):
    t = montar(tmp_path, Intencao.ENTRADA, entrada_json(valor=None))
    await t.bot.handle_update(mensagem("caiu meu salário"))
    assert t.telegram.sent[-1]["text"] == M.MSG_PERGUNTA_VALOR_ENTRADA
    assert t.store.latest_for_chat(USER) is None


# --- 3. investimento -----------------------------------------------------------------------------


def com_tesouro(valor=1000):
    planilha = Planilha()
    planilha.abas["Jan"]["G20"] = "Tesouro"
    planilha.abas["Jan"]["I20"] = valor
    return planilha


async def test_investimento_soma_no_local_existente_em_codigo(tmp_path):
    # A IA devolve o nome com outra grafia: quem decide que é o mesmo local é o código.
    t = montar(
        tmp_path,
        Intencao.INVESTIMENTO,
        investimento_json(local="tesouro "),
        planilha=com_tesouro(),
    )
    await t.bot.handle_update(mensagem("investi 500 no Tesouro"))

    # O prompt recebeu os locais existentes do mês.
    assert '"Tesouro"' in t.llm.chamadas[0][0]["content"]
    previa = t.telegram.sent[-1]
    assert (
        "📈 Investimento: Tesouro · R$ 500,00 "
        "(somando aos R$ 1.000,00 que já estão lá → R$ 1.500,00)"
    ) in previa["text"]

    await t.bot.handle_update(toque(f"confirm:{id_do_pendente(previa)}"))

    jan = t.planilha.abas["Jan"]
    assert jan["I20"] == 1500.0
    assert jan["G21"] == "" and jan["I21"] == ""  # sem linha nova
    texto = t.telegram.edits[-1]["text"]
    assert "Investimento registrado" in texto
    assert "• Investido: R$ 1.500,00" in texto
    assert "📈 Total investido em 2027: R$ 1.500,00" in texto


async def test_investimento_soma_com_o_valor_lido_na_hora_de_gravar(tmp_path):
    planilha = com_tesouro()
    t = montar(tmp_path, Intencao.INVESTIMENTO, investimento_json(), planilha=planilha)
    await t.bot.handle_update(mensagem("investi 500 no Tesouro"))
    planilha.abas["Jan"]["I20"] = 1200.5  # a pessoa mexeu na planilha depois da prévia
    await t.bot.handle_update(toque(f"confirm:{id_do_pendente(t.telegram.sent[-1])}"))
    assert planilha.abas["Jan"]["I20"] == 1700.5


async def test_investimento_confirmado_duas_vezes_soma_uma_vez(tmp_path):
    t = montar(tmp_path, Intencao.INVESTIMENTO, investimento_json(), planilha=com_tesouro())
    await t.bot.handle_update(mensagem("investi 500 no Tesouro"))
    pid = id_do_pendente(t.telegram.sent[-1])
    await t.bot.handle_update(toque(f"confirm:{pid}"))
    await t.bot.handle_update(toque(f"confirm:{pid}"))
    assert t.planilha.abas["Jan"]["I20"] == 1500.0


async def test_investimento_em_local_novo_usa_a_primeira_linha_livre(tmp_path):
    t = montar(
        tmp_path,
        Intencao.INVESTIMENTO,
        investimento_json(valor="300,00", local="Poupança"),
        planilha=com_tesouro(),
    )
    await t.bot.handle_update(mensagem("coloquei 300 na poupança"))
    previa = t.telegram.sent[-1]
    assert "📈 Investimento: Poupança · R$ 300,00 (local novo)" in previa["text"]
    await t.bot.handle_update(toque(f"confirm:{id_do_pendente(previa)}"))
    jan = t.planilha.abas["Jan"]
    assert (jan["G21"], jan["I21"]) == ("Poupança", 300.0)
    assert jan["I20"] == 1000  # o Tesouro não mudou


async def test_area_de_investimentos_cheia_avisa_e_nao_grava(tmp_path):
    planilha = Planilha()
    locais = ["Tesouro", "Poupança", "CDB", "Ações", "Caixinha"]
    for linha, local in enumerate(locais, start=20):
        planilha.abas["Jan"][f"G{linha}"] = local
        planilha.abas["Jan"][f"I{linha}"] = 100
    t = montar(
        tmp_path,
        Intencao.INVESTIMENTO,
        investimento_json(local="Cripto"),
        planilha=planilha,
    )
    await t.bot.handle_update(mensagem("investi 500 em cripto"))
    texto = t.telegram.sent[-1]["text"]
    assert t.telegram.sent[-1]["reply_markup"] is None
    for local in locais:
        assert local in texto
    assert "não gravei nada" in texto
    assert planilha.escritas() == []
    assert t.store.latest_for_chat(USER) is None


async def test_area_que_encheu_depois_da_previa_avisa_e_nao_grava(tmp_path):
    planilha = com_tesouro()
    t = montar(
        tmp_path,
        Intencao.INVESTIMENTO,
        investimento_json(local="Cripto"),
        planilha=planilha,
    )
    await t.bot.handle_update(mensagem("investi 500 em cripto"))
    for linha, local in enumerate(["Poupança", "CDB", "Ações", "Caixinha"], start=21):
        planilha.abas["Jan"][f"G{linha}"] = local
        planilha.abas["Jan"][f"I{linha}"] = 100
    await t.bot.handle_update(toque(f"confirm:{id_do_pendente(t.telegram.sent[-1])}"))
    texto = t.telegram.edits[-1]["text"]
    assert "Tesouro" in texto and "não gravei nada" in texto
    assert "<b>Cripto</b>" in texto
    assert planilha.escritas() == []


# --- 4. escolher_local ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sugerido", "esperado"),
    [
        ("Tesouro Selic", "Tesouro Selic"),
        ("tesouro selic", "Tesouro Selic"),
        ("TESOURO   SELIC", "Tesouro Selic"),
        ("  Tesouro Selic  ", "Tesouro Selic"),
        ("Poupanca", "Poupança"),
        ("poupança", "Poupança"),
        ("AÇÕES", "Ações"),
        ("Tesouro", None),
        ("Cripto", None),
        ("", None),
    ],
)
def test_escolher_local_normaliza_acentos_maiusculas_e_espacos(sugerido, esperado):
    assert escolher_local(sugerido, ["Tesouro Selic", "Poupança", "Ações"]) == esperado


def test_escolher_local_sem_existentes_e_local_novo():
    assert escolher_local("Tesouro", []) is None


# --- 5. gasto também mostra o resumo -------------------------------------------------------------


def gasto_json():
    return {
        "is_pagamento": True,
        "valor_compra": "35,00",
        "moeda": "BRL",
        "metodo_pagamento": "pix",
        "quant_parcelas": None,
        "categoria": "alimentação",
        "descricao": "almoço",
        "data": "2027-01-05",
        "hora": "12:00",
        "motivo": None,
    }


async def test_gasto_aprovado_no_layout_anual_mostra_o_resumo(tmp_path):
    planilha = Planilha()
    planilha.abas["Jan"]["I5"] = 5000
    t = montar(tmp_path, Intencao.ESCRITA, gasto_json(), planilha=planilha)
    await t.bot.handle_update(mensagem("almoço 35 no pix"))
    await t.bot.handle_update(toque(f"confirm:{id_do_pendente(t.telegram.sent[-1])}"))
    texto = t.telegram.edits[-1]["text"]
    assert texto.startswith(M.MSG_SAVED_HEADER)
    assert "📊 Resumo de Janeiro" in texto
    assert "• Saídas: R$ 35,00" in texto
    assert "• Saldo atual: R$ 4.965,00" in texto


async def test_falha_ao_ler_o_resumo_confirma_sem_ele(tmp_path):
    planilha = Planilha()
    planilha.falhar_resumo = True
    t = montar(tmp_path, Intencao.ESCRITA, gasto_json(), planilha=planilha)
    await t.bot.handle_update(mensagem("almoço 35 no pix"))
    await t.bot.handle_update(toque(f"confirm:{id_do_pendente(t.telegram.sent[-1])}"))
    texto = t.telegram.edits[-1]["text"]
    assert texto.startswith(M.MSG_SAVED_HEADER)
    assert "Resumo" not in texto
    assert t.telegram.answers[-1] == M.MSG_CALLBACK_SAVED


# --- 6. valor fora do padrão brasileiro ----------------------------------------------------------


@pytest.mark.parametrize(
    ("intencao", "certo", "errado"),
    [
        (Intencao.ENTRADA, entrada_json(), entrada_json(valor="5000.00")),
        (Intencao.INVESTIMENTO, investimento_json(), investimento_json(valor=500)),
    ],
)
async def test_valor_fora_do_padrao_tem_segunda_chance(tmp_path, intencao, certo, errado):
    t = montar(tmp_path, intencao, errado, certo, planilha=com_tesouro())
    await t.bot.handle_update(mensagem("registra aí"))
    assert len(t.llm.chamadas) == 2
    pedido = t.llm.chamadas[1][-1]["content"]
    assert '"valor"' in pedido and "fora do padrão brasileiro" in pedido
    assert t.telegram.sent[-1]["reply_markup"] is not None  # prévia com os botões


@pytest.mark.parametrize(
    ("intencao", "errado"),
    [
        (Intencao.ENTRADA, entrada_json(valor="5000.00")),
        (Intencao.INVESTIMENTO, investimento_json(valor="1,500.00")),
    ],
)
async def test_valor_errado_duas_vezes_avisa_e_nao_grava(tmp_path, intencao, errado):
    t = montar(tmp_path, intencao, errado, errado, errado)
    await t.bot.handle_update(mensagem("registra aí"))
    assert len(t.llm.chamadas) == 2
    assert t.telegram.sent[-1]["text"] == M.MSG_VALOR_NAO_INSERIDO
    assert t.store.latest_for_chat(USER) is None
    assert t.planilha.escritas() == []


# --- 7. lembrete do dia 1 ------------------------------------------------------------------------


class TelegramDoLembrete:
    def __init__(self, falhar_para=()):
        self.enviados = []
        self.falhar_para = set(falhar_para)

    async def send_message(self, chat_id, text, reply_markup=None):
        if chat_id in self.falhar_para:
            raise RuntimeError("bot bloqueado")
        self.enviados.append((chat_id, text))
        return {}


@pytest.fixture
def base_lembrete(tmp_path):
    db = str(tmp_path / "bot.db")
    users = UserRepository(db, TokenCipher([Fernet.generate_key().decode()]))
    users.init()
    for t_id in (1, 2, 3, 4, 5):
        users.upsert_user(t_id)
    for t_id in (1, 2, 3, 5):
        users.save_tokens(t_id, "refresh")
    for t_id in (1, 2, 4, 5):
        users.set_sheet(t_id, f"sheet-{t_id}")
    idempotency = IdempotencyStore(db)
    idempotency.init()
    return users, db


def lembrete(base, agora, telegram, db=None):
    users, caminho = base
    store = IdempotencyStore(db or caminho)
    store.init()
    return LembreteEntradas(telegram, users, store, clock=lambda: agora[0], permitidos={1, 2, 3, 4})


async def test_lembrete_dia_1_as_9h_uma_vez_por_pessoa(base_lembrete):
    agora = [datetime(2027, 2, 1, 8, 59, tzinfo=TZ)]
    telegram = TelegramDoLembrete()
    servico = lembrete(base_lembrete, agora, telegram)

    assert await servico.verificar() == 0  # antes das 9h
    assert telegram.enviados == []

    agora[0] = datetime(2027, 2, 1, 9, 0, tzinfo=TZ)
    assert await servico.verificar() == 2
    # Só quem tem conta Google e planilha (e pode usar o bot).
    assert [t_id for t_id, _ in telegram.enviados] == [1, 2]
    assert telegram.enviados[0][1] == (
        "📥 Começou fevereiro! Você tem alguma entrada para registrar este mês? É só me "
        "mandar, por exemplo: <i>recebi 5.000,00 de salário</i>."
    )

    agora[0] = datetime(2027, 2, 1, 15, 0, tzinfo=TZ)
    assert await servico.verificar() == 0
    assert len(telegram.enviados) == 2


async def test_lembrete_nao_reenvia_depois_de_reiniciar(base_lembrete):
    agora = [datetime(2027, 3, 1, 9, 30, tzinfo=TZ)]
    primeiro = TelegramDoLembrete()
    assert await lembrete(base_lembrete, agora, primeiro).verificar() == 2

    # Processo novo (instância nova, mesmo banco).
    segundo = TelegramDoLembrete()
    agora[0] = datetime(2027, 3, 1, 10, 0, tzinfo=TZ)
    assert await lembrete(base_lembrete, agora, segundo).verificar() == 0
    assert segundo.enviados == []
    store = IdempotencyStore(base_lembrete[1])
    assert store.consultar(chave_lembrete(1, agora[0])) is not None
    assert chave_lembrete(1, agora[0]) == "lembrete:1:2027-03"


@pytest.mark.parametrize("dia", [2, 15, 28])
async def test_lembrete_nao_envia_em_outros_dias(base_lembrete, dia):
    agora = [datetime(2027, 2, dia, 9, 0, tzinfo=TZ)]
    telegram = TelegramDoLembrete()
    assert await lembrete(base_lembrete, agora, telegram).verificar() == 0
    assert telegram.enviados == []


async def test_lembrete_volta_no_mes_seguinte(base_lembrete):
    agora = [datetime(2027, 1, 1, 9, 0, tzinfo=TZ)]
    telegram = TelegramDoLembrete()
    servico = lembrete(base_lembrete, agora, telegram)
    assert await servico.verificar() == 2
    agora[0] = datetime(2027, 2, 1, 9, 0, tzinfo=TZ)
    assert await servico.verificar() == 2
    assert "Começou janeiro" in telegram.enviados[0][1]
    assert "Começou fevereiro" in telegram.enviados[2][1]


async def test_lembrete_usa_o_horario_de_brasilia(base_lembrete):
    from datetime import UTC

    # 11:30 UTC do dia 1 = 08:30 em Brasília: ainda não é hora.
    agora = [datetime(2027, 2, 1, 11, 30, tzinfo=UTC)]
    telegram = TelegramDoLembrete()
    assert await lembrete(base_lembrete, agora, telegram).verificar() == 0
    # 02:00 UTC do dia 1 = 23:00 do dia 31 em Brasília.
    agora[0] = datetime(2027, 2, 1, 2, 0, tzinfo=UTC)
    assert await lembrete(base_lembrete, agora, telegram).verificar() == 0


async def test_falha_para_uma_pessoa_nao_impede_as_outras(base_lembrete):
    agora = [datetime(2027, 4, 1, 9, 0, tzinfo=TZ)]
    telegram = TelegramDoLembrete(falhar_para={1})
    servico = lembrete(base_lembrete, agora, telegram)
    assert await servico.verificar() == 1
    assert [t_id for t_id, _ in telegram.enviados] == [2]
    # A falha libera a chave: na próxima rodada tenta de novo só quem falhou.
    telegram.falhar_para = set()
    assert await servico.verificar() == 1
    assert [t_id for t_id, _ in telegram.enviados] == [2, 1]


# --- 8. layout simples ---------------------------------------------------------------------------


class SheetsSimples:
    """Planilha conectada no layout simples (aba "Gastos")."""

    def __init__(self):
        self.gravacoes = []

    async def layout(self, t_id):
        return "flat"

    async def append_entrada(self, *args):
        self.gravacoes.append(args)

    async def somar_investimento(self, *args):
        self.gravacoes.append(args)


@pytest.mark.parametrize(
    ("intencao", "resposta"),
    [(Intencao.ENTRADA, entrada_json()), (Intencao.INVESTIMENTO, investimento_json())],
)
async def test_layout_simples_pede_a_planilha_do_modelo(tmp_path, intencao, resposta):
    sheets = SheetsSimples()
    t = montar(tmp_path, intencao, resposta, sheets=sheets)
    await t.bot.handle_update(mensagem("recebi 5.000 de salário"))
    assert t.telegram.sent[-1]["text"] == M.MSG_PRECISA_MODELO
    assert "/criar_planilha" in M.MSG_PRECISA_MODELO
    assert t.llm.chamadas == []  # nem chama a IA
    assert t.store.latest_for_chat(USER) is None
    assert sheets.gravacoes == []


async def test_layout_simples_real_detectado_pelo_user_sheets(tmp_path):
    aba = SimpleNamespace(title="Gastos", row_values=lambda linha: SCHEMA.header())
    # Planilha antiga sem `worksheets()`: o `UserSheets` a trata como layout simples.
    planilha = SimpleNamespace(worksheet=lambda titulo: aba)
    sheets = UserSheets(
        FakeCredentials(), FakeRepo(), SCHEMA, client_factory=FakeGoogle(planilha).client
    )
    t = montar(tmp_path, Intencao.INVESTIMENTO, investimento_json(), sheets=sheets)
    await t.bot.handle_update(mensagem("investi 500 no Tesouro"))
    assert t.telegram.sent[-1]["text"] == M.MSG_PRECISA_MODELO


async def test_modo_dono_tambem_pede_a_planilha_do_modelo(tmp_path):
    t = montar(tmp_path, Intencao.ENTRADA, entrada_json())
    t.bot.sheets = None
    await t.bot.handle_update(mensagem("recebi 5.000 de salário"))
    assert t.telegram.sent[-1]["text"] == M.MSG_PRECISA_MODELO
