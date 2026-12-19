"""Modelo anual de planilha ("Minhas finanças"): meses, gastos fixos e variáveis.

O modelo tem uma aba por mês (``Jan``…``Dez``) e duas tabelas de gastos em cada uma:
gastos fixos (``K5:Q24``) e gastos do dia a dia/variáveis (``K30:Q105``). O bot grava as
compras na tabela de variáveis do mês da compra; compras parceladas viram uma linha por
mês (uma parcela em cada mês).

Spec: specs/tasks/T36-planilha-existente-modelo-anual.md
"""

from __future__ import annotations

import logging
import re
import threading
import time
from calendar import monthrange
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.domain import Category, _normalize_key, _strip_accents
from app.numeros_br import ler_valor_br
from app.payment import MetodoPagamento, calcular_parcelas
from app.queries import ReadError, Registro, _parse_data, _parse_valor, _texto
from app.sheet_schema import SheetSchema
from app.sheets import SheetsError, _escape_formula_cells

logger = logging.getLogger(__name__)

# Aba de cada mês (1 = janeiro).
ABAS: dict[int, str] = {
    1: "Jan",
    2: "Fev",
    3: "Mar",
    4: "Abr",
    5: "Mai",
    6: "Jun",
    7: "Jul",
    8: "Ago",
    9: "Set",
    10: "Out",
    11: "Nov",
    12: "Dez",
}

# Cabeçalhos (índices 1-based das colunas K..P).
COLUNAS = {
    "categoria": 11,  # K
    "descricao": 12,  # L
    "data": 13,  # M
    "parcelas": 14,  # N
    "pagamento": 15,  # O
    "valor": 16,  # P
}
CABECALHO_ESPERADO = ["Categoria", "Descrição", "Data", "Parcela", "Pagamento", "Valor"]

LINHA_CABECALHO = 30
PRIMEIRA_LINHA = 31
ULTIMA_LINHA = 105

# Tabela de gastos fixos (também entra na leitura; o bot não escreve nela).
FIXOS_LINHA_CABECALHO = 5
FIXOS_PRIMEIRA_LINHA = 6
FIXOS_ULTIMA_LINHA = 24

# "Fontes de renda (entradas)" de cada aba mensal: G=Data, H=Descrição, I=Valor (T42).
ENTRADAS_PRIMEIRA_LINHA = 5
ENTRADAS_ULTIMA_LINHA = 15

# "Quanto vou guardar/investir?" de cada aba mensal: G=Local, I=Valor (T42).
INVESTIMENTOS_PRIMEIRA_LINHA = 20
INVESTIMENTOS_ULTIMA_LINHA = 24

# Resumo do mês (B9=Entradas, C9=Saídas, D9=Investido, E9=Saldo atual) e total investido no
# ano (aba "Investimentos", O10). São fórmulas do modelo: o bot só lê.
RESUMO_INTERVALO = "B9:E9"
ABA_INVESTIMENTOS = "Investimentos"
CELULA_TOTAL_INVESTIDO = "O10"

# Nome de cada mês para as mensagens (1 = janeiro).
MESES: dict[int, str] = {
    1: "Janeiro",
    2: "Fevereiro",
    3: "Março",
    4: "Abril",
    5: "Maio",
    6: "Junho",
    7: "Julho",
    8: "Agosto",
    9: "Setembro",
    10: "Outubro",
    11: "Novembro",
    12: "Dezembro",
}

# Quantos `id_gasto` o writer lembra (os mais antigos são descartados).
_MAX_IDS_GRAVADOS = 1000

LAYOUT_ANUAL = "anual"
LAYOUT_FLAT = "flat"
LAYOUT_DESCONHECIDO = "desconhecido"

# Rótulos gravados na planilha para cada categoria canônica do bot.
CATEGORIA_LABEL: dict[Category, str] = {
    Category.ALIMENTACAO: "Alimentação",
    Category.COMPRAS_GERAIS: "Compras gerais",
    Category.LAZER: "Lazer",
    Category.BELEZA: "Beleza",
    Category.SAUDE: "Saúde",
    Category.TRANSFERENCIAS: "Tranferências",
    Category.TRANSPORTE: "Uber/transporte",
    Category.ROUPAS: "Roupas",
    Category.ESSENCIAL: "Essencial",
    Category.MERCADO: "Mercado",
    Category.CONTAS_GERAIS: "Contas gerais",
    Category.ASSINATURAS: "Assinaturas",
    Category.PETS: "Pets",
    Category.EDUCACAO: "Educação",
    Category.FILHOS: "Filhos",
    Category.PRESENTES: "Presentes",
    Category.HOSPEDAGEM: "Viagem",
    Category.CONTAS_PESSOAIS: "Contas pessoais",
    Category.FATURA_CARTAO: "Fatura cartão",
    Category.MORADIA: "Moradia",
    Category.ESTILO_VIDA: "Estilo de vida",
    Category.IMPREVISTOS: "Imprevistos",
    Category.MIMOS: "mimos p/mim",
    Category.LANCHES: "Lanches/cafes",
    Category.BOBEIRAS: "Bobeiras",
    Category.OUTROS: "Outros",
    # Categorias do modelo antigo: convertidas para a equivalente do modelo anual.
    Category.COMPRAS: "Compras gerais",
    Category.PASSEIOS: "Lazer",
}

# Rótulo do modelo anual de volta para a categoria canônica (minúscula, sem acento).
_CATEGORIA_POR_CHAVE: dict[str, str] = {}
for _categoria, _rotulo in CATEGORIA_LABEL.items():
    _CATEGORIA_POR_CHAVE[_normalize_key(_rotulo)] = _categoria.value
_CATEGORIA_POR_CHAVE.setdefault("compras", Category.COMPRAS_GERAIS.value)
_CATEGORIA_POR_CHAVE.setdefault("passeios", Category.LAZER.value)

# Cartão padrão para compras no crédito (o modelo anual tem "Cartão 1"…"Cartão 5").
CARTAO_PADRAO = "Cartão 1"

_METODO_LABEL: dict[MetodoPagamento, str] = {
    MetodoPagamento.DINHEIRO: "Dinheiro",
    MetodoPagamento.DEBITO: "Débito",
    MetodoPagamento.CREDITO_A_VISTA: CARTAO_PADRAO,
    MetodoPagamento.CREDITO_PARCELADO: CARTAO_PADRAO,
    MetodoPagamento.PIX: "Pix",
    MetodoPagamento.BOLETO: "Boleto",
    MetodoPagamento.TRANSFERENCIA: "Transferência",
    MetodoPagamento.OUTRO: "Outro",
}

_METODO_CANONICO: dict[str, str] = {
    "dinheiro": "dinheiro",
    "debito": "debito",
    "cartaodedebito": "debito",
    "credito": "credito_a_vista",
    "creditoavista": "credito_a_vista",
    "cartaodecredito": "credito_a_vista",
    "pix": "pix",
    "boleto": "boleto",
    "transferencia": "transferencia",
    "outro": "outro",
}


def adicionar_meses(data_base: date, meses: int) -> date:
    """Data `data_base` deslocada `meses` à frente, com o dia limitado ao fim do mês."""
    total = data_base.year * 12 + (data_base.month - 1) + meses
    ano, mes = divmod(total, 12)
    mes += 1
    dia = min(data_base.day, monthrange(ano, mes)[1])
    return date(ano, mes, dia)


class ParcelasOutroAno(Exception):
    """A compra tem parcelas em outro ano (a planilha conectada é de um ano só)."""

    def __init__(self, ano_atual: int, parcelas_por_ano: dict[int, list[tuple[date, Decimal]]]):
        self.ano_atual = ano_atual
        self.parcelas_por_ano = parcelas_por_ano
        self.parcelas_atuais = parcelas_por_ano.get(ano_atual, [])
        self.parcelas_futuras = [
            parcela
            for ano, parcelas in parcelas_por_ano.items()
            if ano != ano_atual
            for parcela in parcelas
        ]
        self.anos_futuros = sorted(a for a in parcelas_por_ano if a > ano_atual)
        # Anos antes do da planilha: não há planilha "anterior" para criar; o bot pede para
        # corrigir a data ou trocar de planilha.
        self.anos_anteriores = sorted(a for a in parcelas_por_ano if a < ano_atual)
        super().__init__(f"compra com {len(self.parcelas_futuras)} parcela(s) fora de {ano_atual}")

    @property
    def ano_futuro(self) -> int | None:
        """Primeiro ano com parcelas fora da planilha atual (normalmente o seguinte)."""
        return self.anos_futuros[0] if self.anos_futuros else None


class RegistroRecusado(Exception):
    """Entrada/investimento que não pôde ser gravado por uma regra da planilha (nada gravado)."""


class AreaCheia(RegistroRecusado):
    """Não sobrou linha livre na área de entradas ou de investimentos do mês."""

    def __init__(
        self, area: str, mes: int, locais: list[str] | None = None, local: str = ""
    ) -> None:
        self.area = area  # "entradas" | "investimentos"
        self.mes = mes
        self.locais = list(locais or [])
        self.local = local  # local novo que não coube (investimentos)
        super().__init__(f"área de {area} cheia em {ABAS.get(mes, mes)}")


class DataOutroAno(RegistroRecusado):
    """A data do registro é de outro ano que o da planilha conectada."""

    def __init__(self, ano: int, ano_atual: int) -> None:
        self.ano = ano
        self.ano_atual = ano_atual
        super().__init__(f"registro de {ano} na planilha de {ano_atual}")


@dataclass(frozen=True)
class LocalInvestimento:
    """Uma linha preenchida de "Quanto vou guardar/investir?"."""

    nome: str
    valor: Decimal
    linha: int


@dataclass(frozen=True)
class AreaInvestimentos:
    """Locais já usados no mês e a primeira linha livre (ou `None` se a área está cheia)."""

    locais: list[LocalInvestimento]
    linha_livre: int | None

    def nomes(self) -> list[str]:
        return [local.nome for local in self.locais]

    def do_local(self, nome: str) -> LocalInvestimento | None:
        """Linha do local com exatamente este nome (já escolhido por `escolher_local`)."""
        return next((local for local in self.locais if local.nome == nome), None)


@dataclass(frozen=True)
class ResultadoInvestimento:
    """Como ficou o local depois da gravação: `total = anterior + valor` (em `Decimal`)."""

    local: str
    valor: Decimal
    anterior: Decimal
    total: Decimal
    novo: bool


@dataclass(frozen=True)
class ResumoMes:
    """Resumo do mês lido da planilha logo após uma gravação (T42)."""

    mes: int
    ano: int | None
    entradas: Decimal
    saidas: Decimal
    investido: Decimal
    saldo: Decimal
    total_investido_ano: Decimal


def normalizar_local(texto: object) -> str:
    """Chave de comparação de locais: casefold, sem acentos e com espaços colapsados."""
    return " ".join(_strip_accents(str(texto or "")).casefold().split())


def escolher_local(sugerido: str, existentes: list[str]) -> str | None:
    """Local existente igual ao `sugerido` (comparação normalizada), ou `None` se for novo.

    A decisão é do código, não da IA: "tesouro  SELIC" e "Tesouro Selic" são o mesmo
    local; "Tesouro" e "Tesouro Selic" não são.
    """
    chave = normalizar_local(sugerido)
    if not chave:
        return None
    for existente in existentes:
        if normalizar_local(existente) == chave:
            return existente
    return None


def numero_da_celula(valor: Any) -> Decimal:
    """Número de uma célula lida com `UNFORMATTED_VALUE`; vazia vale 0.

    Texto só no padrão brasileiro; qualquer outra coisa dá `ValueError` (o bot não soma nem
    mostra um valor que não entendeu).
    """
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        return Decimal(0)
    if isinstance(valor, bool):
        raise ValueError(f"célula com valor inválido: {valor!r}")
    if isinstance(valor, int):
        return Decimal(valor)
    if isinstance(valor, float):
        numero = Decimal(str(valor))
    elif isinstance(valor, str):
        numero = ler_valor_br(valor)
    else:
        raise ValueError(f"célula com valor inválido: {valor!r}")
    if not numero.is_finite():
        raise ValueError(f"célula com valor inválido: {valor!r}")
    return numero


def ler_investimentos(worksheet: Any) -> AreaInvestimentos:
    """Lê `G20:I24` (UNFORMATTED_VALUE): locais preenchidos e a primeira linha livre."""
    linhas = _ler_area(
        worksheet,
        f"G{INVESTIMENTOS_PRIMEIRA_LINHA}:I{INVESTIMENTOS_ULTIMA_LINHA}",
        "falha ao ler a área de investimentos da planilha",
    )
    locais: list[LocalInvestimento] = []
    livre: int | None = None
    for indice in range(INVESTIMENTOS_ULTIMA_LINHA - INVESTIMENTOS_PRIMEIRA_LINHA + 1):
        linha = linhas[indice] if indice < len(linhas) else []
        numero = INVESTIMENTOS_PRIMEIRA_LINHA + indice
        nome = _texto(_celula(linha, 0)).strip()
        valor_bruto = _celula(linha, 2)
        if not nome:
            if livre is None and not _texto(valor_bruto).strip():
                livre = numero
            continue
        try:
            valor = numero_da_celula(valor_bruto)
        except ValueError as exc:
            raise SheetsError(f"valor ilegível em I{numero} ({nome!r})") from exc
        locais.append(LocalInvestimento(nome=nome, valor=valor, linha=numero))
    return AreaInvestimentos(locais=locais, linha_livre=livre)


def ler_resumo(spreadsheet: Any, mes: int, ano: int | None) -> ResumoMes:
    """Lê o resumo do mês e o total investido no ano numa chamada só (batchGet).

    Células: aba do mês `B9:E9` (entradas, saídas, investido, saldo) e `Investimentos!O10`.
    Qualquer falha vira `SheetsError` (o bot confirma sem o resumo).
    """
    aba = _aba_do_mes(mes)
    intervalos = [
        f"'{aba}'!{RESUMO_INTERVALO}",
        f"'{ABA_INVESTIMENTOS}'!{CELULA_TOTAL_INVESTIDO}",
    ]
    try:
        resposta = spreadsheet.values_batch_get(
            intervalos, params={"valueRenderOption": "UNFORMATTED_VALUE"}
        )
        blocos = resposta.get("valueRanges") or []
        mes_linha = _primeira_linha(blocos[0] if len(blocos) > 0 else {})
        total_linha = _primeira_linha(blocos[1] if len(blocos) > 1 else {})
        entradas, saidas, investido, saldo = (
            numero_da_celula(_celula(mes_linha, i)) for i in range(4)
        )
        total = numero_da_celula(_celula(total_linha, 0))
    except SheetsError:
        raise
    except Exception as exc:  # noqa: BLE001 - resumo é best effort
        raise SheetsError("falha ao ler o resumo do mês") from exc
    return ResumoMes(
        mes=mes,
        ano=ano,
        entradas=entradas,
        saidas=saidas,
        investido=investido,
        saldo=saldo,
        total_investido_ano=total,
    )


def _primeira_linha(bloco: Any) -> list[Any]:
    valores = bloco.get("values") if isinstance(bloco, dict) else None
    return list(valores[0]) if valores else []


def _ler_area(worksheet: Any, intervalo: str, erro: str) -> list[list[Any]]:
    """Valores crus de um intervalo (linhas vazias no fim podem vir omitidas)."""
    try:
        valores = worksheet.get(
            intervalo,
            value_render_option="UNFORMATTED_VALUE",
            date_time_render_option="SERIAL_NUMBER",
        )
    except SheetsError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise SheetsError(erro) from exc
    return [list(linha) for linha in valores]


# Ano no título da planilha ("2026 - Minhas finanças 2026"): o último ano citado.
_ANO_RE = re.compile(r"\b(20\d{2})\b")


def ano_da_planilha(spreadsheet: Any) -> int | None:
    """Ano do modelo anual a partir do título da planilha (ou `None` se não houver)."""
    titulo = getattr(spreadsheet, "title", "") or ""
    anos = _ANO_RE.findall(str(titulo))
    return int(anos[-1]) if anos else None


def dividir_parcelas(pagamento: Any) -> dict[int, list[tuple[date, Decimal]]]:
    """Parcelas do pagamento agrupadas por ano: ``{2026: [(data, valor)], 2027: [...]}``."""
    valores = calcular_parcelas(pagamento.valor_compra, pagamento.quant_parcelas)
    por_ano: dict[int, list[tuple[date, Decimal]]] = defaultdict(list)
    for indice, valor in enumerate(valores):
        data_parcela = adicionar_meses(pagamento.data, indice)
        por_ano[data_parcela.year].append((data_parcela, valor))
    return dict(por_ano)


def _aba_do_mes(mes: int) -> str:
    try:
        return ABAS[mes]
    except KeyError as exc:  # pragma: no cover - mês sempre vem de 1 a 12
        raise SheetsError(f"mês inválido: {mes}") from exc


def _cabecalho_ok(header: list[str]) -> bool:
    """True quando as colunas K..P do cabeçalho são as esperadas."""
    return [h.strip() for h in header] == CABECALHO_ESPERADO


def detectar_layout(spreadsheet: Any, schema: SheetSchema) -> str:
    """Classifica a planilha em ``anual``, ``flat`` (modelo antigo) ou ``desconhecido``."""
    listar = getattr(spreadsheet, "worksheets", None)
    if listar is None:
        # Fakes antigos (T25/T29) só expõem `worksheet`; seguem o caminho do schema.
        return LAYOUT_FLAT
    try:
        titulos = {ws.title for ws in listar()}
    except Exception as exc:  # noqa: BLE001 - planilha inacessível vira erro de leitura
        raise SheetsError("falha ao listar as abas da planilha") from exc

    if all(aba in titulos for aba in ABAS.values()):
        try:
            header = spreadsheet.worksheet(ABAS[1]).row_values(LINHA_CABECALHO)
        except Exception as exc:  # noqa: BLE001
            raise SheetsError("falha ao ler o cabeçalho do modelo anual") from exc
        if _cabecalho_ok(header[10:16]):
            return LAYOUT_ANUAL

    if schema.aba in titulos:
        try:
            header = spreadsheet.worksheet(schema.aba).row_values(1)
        except Exception as exc:  # noqa: BLE001
            raise SheetsError("falha ao ler o cabeçalho da planilha") from exc
        if header == schema.header():
            return LAYOUT_FLAT

    return LAYOUT_DESCONHECIDO


class TemplateAnualWriter:
    """Grava pagamentos na tabela de gastos variáveis da aba do mês.

    Compra parcelada vira uma linha por mês (uma parcela em cada aba), com a coluna
    ``Parcela`` igual ao número total de parcelas. A conta das parcelas é feita por
    ``app.payment.calcular_parcelas`` — o LLM nunca calcula valores.
    """

    def __init__(
        self,
        spreadsheet: Any,
        cartao: str = CARTAO_PADRAO,
        ano: int | None = None,
        gravados: dict[str, set[date]] | None = None,
    ) -> None:
        self.spreadsheet = spreadsheet
        self.cartao = cartao
        self.ano = ano if ano is not None else ano_da_planilha(spreadsheet)
        # Um lock por instância: dois callbacks do mesmo chat não intercalam linhas.
        self._lock = threading.Lock()
        # Parcelas (pela data) já gravadas de cada `id_gasto`. O modelo anual não tem coluna
        # de ID: a idempotência é por pendente, como no modelo antigo. Quem recria o writer
        # (ex.: `UserSheets` ao renovar o token) passa o mesmo dict para não esquecer.
        self._gravados: dict[str, set[date]] = gravados if gravados is not None else {}

    def append_pagamento(
        self, pagamento: Any, usuario: str, registrado_em: datetime, id_gasto: str
    ) -> bool:
        """Grava o pagamento (uma linha por parcela); ``False`` se já estava gravado.

        Compra com parcela em outro ano levanta ``ParcelasOutroAno`` sem gravar nada: o
        bot pede aprovação para criar a planilha do ano seguinte (T39).
        """
        por_ano = dividir_parcelas(pagamento)
        if self.ano is not None and any(ano != self.ano for ano in por_ano):
            raise ParcelasOutroAno(self.ano, por_ano)
        parcelas = [
            (adicionar_meses(pagamento.data, indice), valor)
            for indice, valor in enumerate(
                calcular_parcelas(pagamento.valor_compra, pagamento.quant_parcelas)
            )
        ]
        return self.append_parcelas(
            pagamento, parcelas, pagamento.quant_parcelas, id_gasto=id_gasto
        )

    def append_parcelas(
        self,
        pagamento: Any,
        parcelas: list[tuple[date, Decimal]],
        total_parcelas: int,
        id_gasto: str | None = None,
    ) -> bool:
        """Grava as parcelas informadas (todas do ano desta planilha), sem duplicar.

        Com `id_gasto`, a idempotência é por pendente: repetir o mesmo id grava só as
        parcelas que faltaram (falha no meio), e dois pendentes iguais gravam os dois.
        Sem id, cada parcela é conferida na planilha (data, descrição, valor, categoria,
        pagamento e parcelas). ``False`` quando não havia nada a gravar.
        """
        categoria = CATEGORIA_LABEL[pagamento.categoria]
        metodo = _metodo_label(pagamento, self.cartao)

        with self._lock:
            feitas: set[date] | None = None
            if id_gasto is not None:
                feitas = self._parcelas_do_id(id_gasto)
                faltando = [(d, v) for d, v in parcelas if d not in feitas]
            else:
                faltando = [
                    (d, v)
                    for d, v in parcelas
                    if not self._ja_gravado(pagamento, categoria, metodo, v, d, total_parcelas)
                ]
            if not faltando:
                return False

            for data_parcela, valor in faltando:
                worksheet = self._aba(data_parcela)
                linha = self._proxima_linha_livre(worksheet)
                if linha is None:
                    raise SheetsError(
                        f"sem linha livre na aba {worksheet.title!r} para {data_parcela:%m/%Y}"
                    )
                self._gravar_linha(
                    worksheet,
                    linha,
                    pagamento,
                    data_parcela,
                    valor,
                    total_parcelas,
                    categoria,
                    metodo,
                )
                if feitas is not None:
                    feitas.add(data_parcela)
        return True

    def append_entrada(self, entrada: Any, id_gasto: str) -> bool:
        """Grava a entrada na primeira linha livre de `G5:I15` da aba do mês (T42).

        Idempotente por `id_gasto`; ``False`` se já estava gravada. Sem linha livre levanta
        `AreaCheia` sem gravar nada.
        """
        self._conferir_ano(entrada.data)
        with self._lock:
            feitas = self._parcelas_do_id(id_gasto)
            if entrada.data in feitas:
                return False
            worksheet = self._aba(entrada.data)
            linhas = _ler_area(
                worksheet,
                f"G{ENTRADAS_PRIMEIRA_LINHA}:I{ENTRADAS_ULTIMA_LINHA}",
                "falha ao ler a área de entradas da planilha",
            )
            linha = _primeira_linha_vazia(linhas, ENTRADAS_PRIMEIRA_LINHA, ENTRADAS_ULTIMA_LINHA)
            if linha is None:
                raise AreaCheia("entradas", entrada.data.month)
            valores = _escape_formula_cells(
                [entrada.data.isoformat(), entrada.descricao, float(entrada.valor)]
            )
            self._escrever(
                worksheet,
                [{"range": f"G{linha}:I{linha}", "values": [valores]}],
                "falha ao gravar a entrada na planilha",
            )
            feitas.add(entrada.data)
        return True

    def investimentos(self, mes: int) -> AreaInvestimentos:
        """Locais de "Quanto vou guardar/investir?" do mês (para a prévia e o prompt)."""
        return ler_investimentos(self._aba(date(self.ano or date.today().year, mes, 1)))

    def somar_investimento(self, investimento: Any, id_gasto: str) -> ResultadoInvestimento | None:
        """Soma o valor no local do mês (ou usa a primeira linha livre de `G20:I24`).

        A soma é feita aqui, em `Decimal` (valor lido da planilha + valor novo), e a célula I
        da mesma linha é regravada. Local novo sem linha livre → `AreaCheia` (nada gravado).
        Idempotente por `id_gasto`: ``None`` se já estava gravado.
        """
        self._conferir_ano(investimento.data)
        with self._lock:
            feitas = self._parcelas_do_id(id_gasto)
            if investimento.data in feitas:
                return None
            worksheet = self._aba(investimento.data)
            area = ler_investimentos(worksheet)
            nome = escolher_local(investimento.local, area.nomes())
            existente = area.do_local(nome) if nome is not None else None
            if existente is not None:
                total = existente.valor + investimento.valor
                self._escrever(
                    worksheet,
                    [{"range": f"I{existente.linha}", "values": [[float(total)]]}],
                    "falha ao gravar o investimento na planilha",
                )
                resultado = ResultadoInvestimento(
                    local=existente.nome,
                    valor=investimento.valor,
                    anterior=existente.valor,
                    total=total,
                    novo=False,
                )
            else:
                if area.linha_livre is None:
                    raise AreaCheia(
                        "investimentos", investimento.data.month, area.nomes(), investimento.local
                    )
                linha = area.linha_livre
                self._escrever(
                    worksheet,
                    [
                        {
                            "range": f"G{linha}",
                            "values": [_escape_formula_cells([investimento.local])],
                        },
                        {"range": f"I{linha}", "values": [[float(investimento.valor)]]},
                    ],
                    "falha ao gravar o investimento na planilha",
                )
                resultado = ResultadoInvestimento(
                    local=investimento.local,
                    valor=investimento.valor,
                    anterior=Decimal(0),
                    total=investimento.valor,
                    novo=True,
                )
            feitas.add(investimento.data)
        return resultado

    def resumo(self, mes: int) -> ResumoMes:
        """Resumo do mês e total investido no ano (lidos da planilha agora)."""
        return ler_resumo(self.spreadsheet, mes, self.ano)

    def _conferir_ano(self, data_registro: date) -> None:
        """Entrada/investimento só vai para a planilha do mesmo ano."""
        if self.ano is not None and data_registro.year != self.ano:
            raise DataOutroAno(data_registro.year, self.ano)

    @staticmethod
    def _escrever(worksheet: Any, dados: list[dict[str, Any]], erro: str) -> None:
        """`batch_update` com `USER_ENTERED`; falha da API vira `SheetsError`."""
        try:
            worksheet.batch_update(dados, value_input_option="USER_ENTERED")
        except SheetsError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise SheetsError(erro) from exc

    def _parcelas_do_id(self, id_gasto: str) -> set[date]:
        """Datas das parcelas já gravadas do `id_gasto` (guarda só os ids mais recentes)."""
        feitas = self._gravados.get(id_gasto)
        if feitas is None:
            while len(self._gravados) >= _MAX_IDS_GRAVADOS:
                del self._gravados[next(iter(self._gravados))]
            feitas = self._gravados[id_gasto] = set()
        return feitas

    def _aba(self, data_parcela: date) -> Any:
        """Aba do mês da parcela (falha de acesso vira ``SheetsError``)."""
        try:
            return self.spreadsheet.worksheet(_aba_do_mes(data_parcela.month))
        except SheetsError:
            raise
        except Exception as exc:  # noqa: BLE001 - aba ausente/inacessível
            raise SheetsError(
                f"aba {_aba_do_mes(data_parcela.month)!r} não encontrada na planilha"
            ) from exc

    def _linhas(self, worksheet: Any) -> list[list[Any]]:
        """Linhas da tabela de variáveis (``K31:Q105``), já com célula vazia como ``''``."""
        try:
            valores = worksheet.get(
                f"K{PRIMEIRA_LINHA}:Q{ULTIMA_LINHA}",
                value_render_option="UNFORMATTED_VALUE",
                date_time_render_option="SERIAL_NUMBER",
            )
        except SheetsError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise SheetsError("falha ao ler as linhas de gastos da planilha") from exc
        return [list(linha) for linha in valores]

    def _proxima_linha_livre(self, worksheet: Any) -> int | None:
        """Primeira linha sem categoria e sem descrição na tabela de variáveis.

        A API omite as linhas vazias do fim do intervalo: as que não vieram contam como livres.
        """
        linhas = self._linhas(worksheet)
        for indice in range(ULTIMA_LINHA - PRIMEIRA_LINHA + 1):
            linha = linhas[indice] if indice < len(linhas) else []
            categoria = _texto(_celula(linha, 0))
            descricao = _texto(_celula(linha, 1))
            if not categoria and not descricao:
                return PRIMEIRA_LINHA + indice
        return None

    def _ja_gravado(
        self,
        pagamento: Any,
        categoria: str,
        metodo: str,
        primeira_parcela: Decimal,
        data_primeira: date,
        total_parcelas: int | None = None,
    ) -> bool:
        """True quando a parcela (`data_primeira`, `primeira_parcela`) já está na planilha.

        Usado só sem `id_gasto` (gravação das parcelas de outro ano): a checagem é pela
        combinação de data, descrição, valor, categoria, pagamento e parcelas.
        """
        worksheet = self._aba(data_primeira)
        esperado = (
            data_primeira,
            pagamento.descricao.strip().lower(),
            primeira_parcela,
            _normalize_key(categoria),
            _normalize_key(metodo),
            total_parcelas if total_parcelas is not None else pagamento.quant_parcelas,
        )
        for linha in self._linhas(worksheet):
            try:
                data_linha = _parse_data(_celula(linha, 2), None)
                valor_linha = _parse_valor(_celula(linha, 5))
                parcelas_linha = _parse_parcelas(_celula(linha, 3))
            except ValueError:
                continue
            atual = (
                data_linha,
                _texto(_celula(linha, 1)).strip().lower(),
                valor_linha,
                _normalize_key(_texto(_celula(linha, 0))),
                _normalize_key(_texto(_celula(linha, 4))),
                parcelas_linha,
            )
            if atual == esperado:
                return True
        return False

    def _gravar_linha(
        self,
        worksheet: Any,
        linha: int,
        pagamento: Any,
        data_parcela: date,
        valor: Decimal,
        parcelas: int,
        categoria: str,
        metodo: str,
    ) -> None:
        """Escreve ``K..P`` da linha; a data vai em ISO (inequívoca) e o valor numérico."""
        valores = _escape_formula_cells(
            [
                categoria,
                pagamento.descricao,
                data_parcela.isoformat(),
                parcelas,
                metodo,
                float(valor),
            ]
        )
        try:
            worksheet.update(
                range_name=f"K{linha}:P{linha}",
                values=[valores],
                value_input_option="USER_ENTERED",
            )
        except SheetsError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise SheetsError("falha ao gravar o pagamento na planilha") from exc


class TemplateAnualRepository:
    """Lê os gastos do modelo anual (tabelas fixa e variável de todos os meses)."""

    def __init__(
        self,
        spreadsheet: Any,
        ttl_seconds: float = 60,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.spreadsheet = spreadsheet
        self._ttl_seconds = ttl_seconds
        self._clock = clock
        self._cache: list[Registro] | None = None
        self._cache_at = 0.0

    def registros(self) -> list[Registro]:
        """Todos os gastos das 12 abas, em cache por ``ttl_seconds``."""
        agora = self._clock()
        if self._cache is not None and (agora - self._cache_at) < self._ttl_seconds:
            return self._cache
        self._cache = self._carregar()
        self._cache_at = agora
        return self._cache

    def invalidate(self) -> None:
        """Descarta o cache (após uma gravação)."""
        self._cache = None

    def _carregar(self) -> list[Registro]:
        registros: list[Registro] = []
        for aba in ABAS.values():
            try:
                worksheet = self.spreadsheet.worksheet(aba)
            except Exception as exc:  # noqa: BLE001
                raise ReadError(f"aba {aba!r} não encontrada na planilha") from exc
            registros.extend(
                self._ler_intervalo(worksheet, FIXOS_PRIMEIRA_LINHA, FIXOS_ULTIMA_LINHA)
            )
            registros.extend(self._ler_intervalo(worksheet, PRIMEIRA_LINHA, ULTIMA_LINHA))
        return registros

    def _ler_intervalo(self, worksheet: Any, primeira: int, ultima: int) -> list[Registro]:
        try:
            valores = worksheet.get(
                f"K{primeira}:Q{ultima}",
                value_render_option="UNFORMATTED_VALUE",
                date_time_render_option="SERIAL_NUMBER",
            )
        except Exception as exc:  # noqa: BLE001
            raise ReadError(f"falha ao ler a aba {worksheet.title!r}") from exc

        registros: list[Registro] = []
        for indice, linha in enumerate(valores):
            registro = self._parse_linha(linha, worksheet.title, primeira + indice)
            if registro is not None:
                registros.append(registro)
        return registros

    @staticmethod
    def _parse_linha(linha: list[Any], aba: str, numero: int) -> Registro | None:
        """Converte uma linha da tabela em ``Registro``; linhas vazias/inválidas são ignoradas."""
        descricao = _texto(_celula(linha, 1))
        if not descricao:
            return None
        try:
            data = _parse_data(_celula(linha, 2), None)
            valor = _parse_valor(_celula(linha, 5))
        except ValueError as exc:
            logger.warning("linha %s!%d ignorada: %s", aba, numero, exc)
            return None
        return Registro(
            data=data,
            valor_compra=valor,
            moeda="BRL",
            categoria=_categoria_canonica(_texto(_celula(linha, 0))),
            metodo_pagamento=_metodo_canonico(_texto(_celula(linha, 4))),
            # Cada linha já é uma parcela; a expansão de parcelas futuras não se aplica.
            quant_parcelas=1,
            descricao=descricao,
        )


def _celula(linha: list[Any], indice: int) -> Any:
    return linha[indice] if indice < len(linha) else None


def _primeira_linha_vazia(linhas: list[list[Any]], primeira: int, ultima: int) -> int | None:
    """Primeira linha do intervalo sem nenhum valor (linhas omitidas no fim contam como vazias)."""
    for indice in range(ultima - primeira + 1):
        linha = linhas[indice] if indice < len(linhas) else []
        if not any(_texto(celula).strip() for celula in linha):
            return primeira + indice
    return None


def _parse_parcelas(valor: Any) -> int:
    """Número de parcelas da linha; vazio/inválido vira 1."""
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        return 1
    try:
        numero = int(Decimal(str(valor).replace(",", ".")))
    except (ValueError, ArithmeticError):
        return 1
    return max(numero, 1)


def _metodo_label(pagamento: Any, cartao: str) -> str:
    """Rótulo de pagamento da planilha; crédito usa o cartão configurado."""
    if pagamento.metodo_pagamento in (
        MetodoPagamento.CREDITO_A_VISTA,
        MetodoPagamento.CREDITO_PARCELADO,
    ):
        return cartao
    return _METODO_LABEL[pagamento.metodo_pagamento]


def _categoria_canonica(texto: str) -> str:
    """Categoria da planilha (ex.: "Uber/transporte") na forma canônica ("transporte")."""
    if not texto:
        return Category.OUTROS.value
    return _CATEGORIA_POR_CHAVE.get(_normalize_key(texto), Category.OUTROS.value)


def _metodo_canonico(texto: str) -> str:
    """Forma de pagamento da planilha (ex.: "Cartão 1") na forma canônica do bot."""
    if not texto:
        return "outro"
    chave = _normalize_key(texto)
    if chave.startswith("cartao"):
        return "credito_a_vista"
    return _METODO_CANONICO.get(chave, "outro")
