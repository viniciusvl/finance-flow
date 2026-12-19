"""Auditoria #8, #9 e item 14: criar planilha uma vez só (chaves de idempotência)."""

import asyncio
from datetime import date, datetime
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import messages as M
from app.annual_sheet import AnnualSheetCloner
from app.idempotency import CONCLUIDO, EM_ANDAMENTO, IdempotencyStore, executar_uma_vez
from app.setup_session import SetupSessionStore
from app.sheet_creator import SheetCreator, sheet_url
from app.sheet_recovery import CALLBACK_RECRIAR, SheetRecovery
from app.sheets import SheetsError
from app.template_anual import ABAS, ParcelasOutroAno, dividir_parcelas
from app.web_login import LoginDeps, build_login_router
from tests.unit.auditoria_fakes import (
    TZ,
    USER,
    FakeExtractor,
    FakeStore,
    FakeTelegram,
    callback_update,
    make_bot,
    pagamento,
    text_update,
)


@pytest.fixture
def idem(tmp_path):
    agora = [1000.0]
    store = IdempotencyStore(str(tmp_path / "bot.db"), clock=lambda: agora[0])
    store.init()
    store.agora = agora
    return store


async def devagar():
    for _ in range(5):
        await asyncio.sleep(0)


# --- store ---


def test_reservar_concluir_liberar_e_purgar(idem):
    assert idem.reservar("k", 1).dono is True
    outra = idem.reservar("k", 1)
    assert (outra.dono, outra.estado) == (False, EM_ANDAMENTO)

    idem.concluir("k", "S1")
    pronta = idem.reservar("k", 1)
    assert (pronta.dono, pronta.estado, pronta.resultado) == (False, CONCLUIDO, "S1")

    idem.liberar("k")
    assert idem.reservar("k", 1).dono is True

    idem.agora[0] += 24 * 3600 + 1
    assert idem.purge_expired() == 1
    assert idem.consultar("k") is None


def test_reserva_orfa_em_andamento_pode_ser_assumida(idem):
    assert idem.reservar("k", 1).dono is True
    idem.agora[0] += 601
    assert idem.reservar("k", 1).dono is True


async def test_executar_uma_vez_concorrente_falha_e_valido(idem):
    chamadas = []

    async def criar():
        chamadas.append(1)
        await devagar()
        return f"S{len(chamadas)}"

    resultados = await asyncio.gather(*(executar_uma_vez(idem, "k", 1, criar) for _ in range(3)))
    assert len(chamadas) == 1
    assert sorted(r.estado for r in resultados) == ["em_andamento", "em_andamento", "executado"]
    assert (await executar_uma_vez(idem, "k", 1, criar)).resultado == "S1"
    assert len(chamadas) == 1

    # Resultado que não vale mais (ex.: planilha trocada) roda a ação de novo.
    nova = await executar_uma_vez(idem, "k", 1, criar, ainda_valido=lambda r: False)
    assert (nova.estado, nova.resultado) == ("executado", "S2")

    async def falha():
        raise SheetsError("google fora")

    with pytest.raises(SheetsError):
        await executar_uma_vez(idem, "f", 1, falha)
    assert idem.consultar("f") is None
    assert (await executar_uma_vez(idem, "f", 1, criar)).estado == "executado"


# --- #8: SheetCreator.recreate ---


class RepoMemoria:
    def __init__(self, sheet="OLD"):
        self.sheet = sheet
        self.apagadas = 0

    def get_sheet(self, t_id):
        return self.sheet

    def set_sheet(self, t_id, sheet_id):
        self.sheet = sheet_id

    def delete_sheet(self, t_id):
        self.apagadas += 1
        self.sheet = None
        return True


def creator_contando(repo, exc=None):
    creator = SheetCreator(None, repo, None, "America/Sao_Paulo")
    creator.criadas = []

    async def criar(t_id):
        await devagar()
        if exc is not None:
            raise exc
        creator.criadas.append(t_id)
        novo = f"NEW{len(creator.criadas)}"
        repo.set_sheet(t_id, novo)
        return novo

    creator._criar = criar
    return creator


async def test_recreate_toque_duplo_cria_uma_planilha_so():
    repo = RepoMemoria()
    creator = creator_contando(repo)

    ids = await asyncio.gather(creator.recreate(1), creator.recreate(1), creator.recreate(1))

    assert ids == ["NEW1", "NEW1", "NEW1"]
    assert len(creator.criadas) == 1
    assert repo.sheet == "NEW1"


async def test_recreate_falhando_mantem_o_vinculo_antigo():
    repo = RepoMemoria()
    creator = creator_contando(repo, exc=SheetsError("google fora"))

    with pytest.raises(SheetsError):
        await creator.recreate(1)

    assert repo.apagadas == 0
    assert repo.sheet == "OLD"


# --- recuperação (callback "Criar nova planilha") ---


class CreatorRecreate:
    def __init__(self, falhas=0):
        self.calls, self.falhas = [], falhas

    async def recreate(self, t_id):
        self.calls.append(t_id)
        await devagar()
        if self.falhas:
            self.falhas -= 1
            raise SheetsError("google fora")
        return "NEW1"


class UserSheetsFake:
    def forget(self, t_id):
        pass


async def test_recuperacao_toques_repetidos_criam_uma_planilha(idem):
    tg, creator = FakeTelegram(), CreatorRecreate()
    rec = SheetRecovery(tg, creator, UserSheetsFake(), idem)

    await asyncio.gather(
        *(rec.handle_callback(f"cb{i}", 1, 7, 50, CALLBACK_RECRIAR) for i in range(3))
    )

    assert creator.calls == [1]
    assert tg.answers.count(M.MSG_JA_CRIANDO) == 2
    assert tg.edits == [
        {"text": M.MSG_PLANILHA_RECRIADA.format(url=sheet_url("NEW1")), "reply_markup": None}
    ]
    # Toque depois de pronto: não cria de novo.
    await rec.handle_callback("cb9", 1, 7, 50, CALLBACK_RECRIAR)
    assert creator.calls == [1]
    assert tg.answers[-1] == M.MSG_CALLBACK_PLANILHA_CRIADA


async def test_recuperacao_falha_libera_a_chave(idem):
    tg, creator = FakeTelegram(), CreatorRecreate(falhas=1)
    rec = SheetRecovery(tg, creator, UserSheetsFake(), idem)

    await rec.handle_callback("cb1", 1, 7, 50, CALLBACK_RECRIAR)
    assert tg.answers == [M.MSG_PLANILHA_FALHA_CRIAR]

    await rec.handle_callback("cb2", 1, 7, 50, CALLBACK_RECRIAR)
    assert creator.calls == [1, 1]
    assert tg.answers[-1] == M.MSG_CALLBACK_PLANILHA_CRIADA


# --- #9: cópia do ano seguinte ---


class Aba:
    def __init__(self, titulo, falhar=False):
        self.title, self.falhar, self.limpezas = titulo, falhar, 0

    def batch_clear(self, ranges):
        if self.falhar:
            self.falhar = False
            raise RuntimeError("Google fora no meio da limpeza")
        self.limpezas += 1


class Planilha:
    def __init__(self, sheet_id, titulo, falhar_limpeza=False):
        self.id, self.title = sheet_id, titulo
        self.abas = {aba: Aba(aba) for aba in ABAS.values()}
        self.abas["Jun"].falhar = falhar_limpeza

    def worksheet(self, titulo):
        return self.abas[titulo]


class Drive:
    def __init__(self, falhar_limpeza=False):
        self.planilhas = {"S2026": Planilha("S2026", "2026 - Controle de gastos")}
        self.copias = []
        self.falhar_limpeza = falhar_limpeza

    def client(self, token):
        drive = self

        class Client:
            def open_by_key(self, sheet_id):
                return drive.planilhas[sheet_id]

            def copy(self, file_id, titulo):
                drive.copias.append(titulo)
                nova = Planilha(f"COPIA{len(drive.copias)}", titulo, drive.falhar_limpeza)
                drive.planilhas[nova.id] = nova
                return nova

        return Client()


class Credenciais:
    async def access_token(self, t_id):
        await devagar()
        return "token"


class UsersAno:
    def __init__(self):
        self.por_ano = {}

    def get_sheet(self, t_id):
        return "S2026"

    def get_sheet_ano(self, t_id, ano):
        return self.por_ano.get(ano)

    def set_sheet_ano(self, t_id, ano, sheet_id):
        self.por_ano[ano] = sheet_id


async def test_copia_do_ano_concorrente_copia_uma_vez(idem):
    drive, users = Drive(), UsersAno()
    cloner = AnnualSheetCloner(Credenciais(), users, drive.client, idempotency=idem)

    resultados = await asyncio.gather(*(cloner.garantir_para_ano(1, 2027) for _ in range(3)))

    assert len(drive.copias) == 1
    assert {sheet for sheet, _ in resultados} == {"COPIA1"}
    assert [url is not None for _, url in resultados].count(True) == 1
    assert idem.consultar("ano:1:2027").estado == CONCLUIDO


async def test_limpeza_que_falha_registra_a_copia_e_a_retentativa_so_termina_a_limpeza(idem):
    drive, users = Drive(falhar_limpeza=True), UsersAno()
    cloner = AnnualSheetCloner(Credenciais(), users, drive.client, idempotency=idem)

    with pytest.raises(RuntimeError):
        await cloner.garantir_para_ano(1, 2027)
    assert users.por_ano == {2027: "COPIA1"}  # registrada antes da limpeza
    assert idem.consultar("ano:1:2027") is None  # chave liberada para tentar de novo

    sheet_id, url = await cloner.garantir_para_ano(1, 2027)

    assert sheet_id == "COPIA1" and url is not None
    assert len(drive.copias) == 1
    assert drive.planilhas["COPIA1"].abas["Jun"].limpezas == 1
    # Depois de pronta, é só reutilizada.
    assert await cloner.garantir_para_ano(1, 2027) == ("COPIA1", None)


# --- bot: "Criar planilha de {ano}" e /criar_planilha ---


class SheetsAno:
    def __init__(self):
        self.parcelas = []

    async def ano(self, t_id):
        return 2026

    async def append_pagamento(self, t_id, pag, *args):
        raise ParcelasOutroAno(2026, dividir_parcelas(pag))

    async def append_parcelas(self, t_id, pag, parcelas, total):
        self.parcelas.append(parcelas)
        return True

    def forget(self, t_id):
        pass


class ClonerDevagar:
    def __init__(self):
        self.garantidos = []

    async def garantir_para_ano(self, t_id, ano):
        self.garantidos.append(ano)
        await devagar()
        return f"sheet-{ano}", sheet_url(f"sheet-{ano}")

    async def gravar_parcelas(self, *args):
        return True


class UsersBot:
    def __init__(self, sheet="sheet-2026"):
        self.sheet = sheet

    def get_tokens(self, t_id):
        return object()

    def get_sheet(self, t_id):
        return self.sheet

    def set_sheet(self, t_id, sheet_id):
        self.sheet = sheet_id


async def test_botao_criar_planilha_do_ano_tocado_3x_cria_uma(idem):
    from app.payment_extractor import ResultadoExtracao

    gasto = pagamento(
        metodo_pagamento="credito_parcelado", quant_parcelas=3, valor_compra=Decimal("300")
    )
    bot, deps = make_bot(
        store=FakeStore(),
        extractor=FakeExtractor(resultado=ResultadoExtracao(pagamento=gasto)),
        sheets=SheetsAno(),
        cloner=ClonerDevagar(),
        users=UsersBot(),
        idempotency=idem,
    )
    await bot.handle_update(text_update("tv 300 em 3x"))
    pid = next(iter(bot.store.items))

    await asyncio.gather(*(bot.handle_update(callback_update(f"prox:{pid}")) for _ in range(3)))

    assert bot.cloner.garantidos == [2027]
    assert len(bot.sheets.parcelas) == 1
    assert deps["telegram"].answers.count(M.MSG_JA_CRIANDO) == 2


class CreatorEnsure:
    def __init__(self, users, falhas=0):
        self.users, self.calls, self.falhas = users, [], falhas

    async def ensure_sheet(self, t_id):
        self.calls.append(t_id)
        await devagar()
        if self.falhas:
            self.falhas -= 1
            raise SheetsError("google fora")
        if self.users.sheet is not None:
            return self.users.sheet, False
        self.users.sheet = "NEW1"
        return "NEW1", True


async def test_comando_criar_planilha_repetido_cria_uma(idem):
    users = UsersBot(sheet=None)
    creator = CreatorEnsure(users)
    bot, deps = make_bot(
        sheets=object(),
        users=users,
        creator=creator,
        idempotency=idem,
        now=datetime(2026, 5, 1, tzinfo=TZ),
    )

    await asyncio.gather(*(bot.handle_update(text_update("/criar_planilha")) for _ in range(3)))

    assert creator.calls == [USER]
    textos = [m["text"] for m in deps["telegram"].sent]
    assert textos.count(M.MSG_PLANILHA_CRIADA.format(url=sheet_url("NEW1"))) == 1
    assert textos.count(M.MSG_SUA_PLANILHA.format(url=sheet_url("NEW1"))) == 2


async def test_comando_criar_planilha_em_andamento_responde_aguarde(idem):
    users = UsersBot(sheet=None)
    creator = CreatorEnsure(users)
    bot, deps = make_bot(
        sheets=object(),
        users=users,
        creator=creator,
        idempotency=idem,
        now=datetime(2026, 5, 1, tzinfo=TZ),
    )
    idem.reservar(f"cmd:{USER}:criar:2026", USER)  # outro processo criando agora

    await bot.handle_update(text_update("/criar_planilha"))

    assert creator.calls == []
    assert deps["telegram"].sent[-1]["text"] == M.MSG_JA_CRIANDO


async def test_comando_criar_planilha_falha_libera_e_retentativa_cria(idem):
    users = UsersBot(sheet=None)
    creator = CreatorEnsure(users, falhas=1)
    bot, deps = make_bot(
        sheets=object(),
        users=users,
        creator=creator,
        idempotency=idem,
        now=datetime(2026, 5, 1, tzinfo=TZ),
    )

    await bot.handle_update(text_update("/criar_planilha"))
    assert deps["telegram"].sent[-1]["text"] == M.MSG_CRIAR_PLANILHA_FALHA

    await bot.handle_update(text_update("/criar_planilha"))
    assert len(creator.calls) == 2
    assert deps["telegram"].sent[-1]["text"] == M.MSG_PLANILHA_CRIADA.format(url=sheet_url("NEW1"))


# --- web: POST /planilha/criar ---


class UsersWeb:
    def __init__(self):
        self.sheet = None

    def get_sheet(self, t_id):
        return self.sheet

    def set_sheet(self, t_id, sheet_id):
        self.sheet = sheet_id


def app_web(tmp_path, idem, falhas=0):
    sessions = SetupSessionStore(str(tmp_path / "bot.db"))
    sessions.init()
    users = UsersWeb()
    creator = CreatorEnsure(users, falhas=falhas)

    async def notify(t_id, texto):
        pass

    deps = LoginDeps(
        states=None,
        oauth=None,
        users=users,
        sessions=sessions,
        creator=creator,
        notify=notify,
        idempotency=idem,
    )
    app = FastAPI()
    app.include_router(build_login_router(deps))
    return TestClient(app), sessions, creator


def test_web_criar_duas_vezes_cria_uma_e_mostra_o_link(tmp_path, idem):
    http, sessions, creator = app_web(tmp_path, idem)
    token = sessions.create(5)

    primeira = http.post("/planilha/criar", data={"s": token})
    segunda = http.post("/planilha/criar", data={"s": token})

    assert creator.calls == [5]
    assert primeira.status_code == segunda.status_code == 200
    assert sheet_url("NEW1") in segunda.text
    assert "expirado" not in segunda.text


def test_web_criar_em_andamento_pede_para_aguardar(tmp_path, idem):
    http, sessions, creator = app_web(tmp_path, idem)
    token = sessions.create(5)
    idem.reservar(f"web:{token}", 5)  # primeiro clique ainda criando

    resposta = http.post("/planilha/criar", data={"s": token})

    assert creator.calls == []
    assert resposta.status_code == 202
    assert "Já estou criando a sua planilha" in resposta.text


def test_web_criar_falha_libera_a_chave(tmp_path, idem):
    http, sessions, creator = app_web(tmp_path, idem, falhas=1)
    token = sessions.create(5)

    falha = http.post("/planilha/criar", data={"s": token})

    assert falha.status_code == 503
    assert idem.consultar(f"web:{token}") is None
    novo = falha.text.split('name="s" value="')[1].split('"')[0]
    assert http.post("/planilha/criar", data={"s": novo}).status_code == 200
    assert len(creator.calls) == 2


def test_parcelas_usadas_no_teste_cruzam_o_ano():
    gasto = pagamento(
        metodo_pagamento="credito_parcelado",
        quant_parcelas=3,
        valor_compra=Decimal("300"),
        data=date(2026, 12, 13),
    )
    assert set(dividir_parcelas(gasto)) == {2026, 2027}
