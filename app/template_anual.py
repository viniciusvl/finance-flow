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
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.domain import Category, _normalize_key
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
        """Primeira linha sem categoria e sem descrição na tabela de variáveis."""
        for indice, linha in enumerate(self._linhas(worksheet)):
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
