"""Agente conversacional: o LLM conversa e consulta a planilha com ferramentas de leitura.

Spec: specs/tasks/T32-agente-conversacional.md
"""

import asyncio
import html
import json
import logging
import unicodedata
from collections.abc import Awaitable, Callable
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from openai import AsyncOpenAI

from app.memory import Context
from app.messages import MSG_CHAT_FALHOU, MSG_CHAT_SEM_CALCULO, MSG_LEITURA_NAO_SUPORTADA
from app.number_guard import numeros_nao_fundamentados
from app.prompts import CHAT_SYSTEM_PROMPT
from app.queries import (
    GRANULARIDADES,
    Registro,
    comparar_periodos,
    contar_gastos,
    evolucao_mensal,
    format_percentual,
    format_valor,
    maiores_gastos,
    media_por_periodo,
    parcelas_futuras,
    participacao_por_categoria,
    total_periodo,
    total_por_categoria,
    total_por_metodo,
    ultimos,
)

logger = logging.getLogger(__name__)

__all__ = ["TOOLS", "ChatAgent", "ChatError"]

# Nomes dos dias da semana (0 = segunda) para o placeholder `{dia_semana}` do prompt.
_DIAS_SEMANA = (
    "segunda-feira",
    "terça-feira",
    "quarta-feira",
    "quinta-feira",
    "sexta-feira",
    "sábado",
    "domingo",
)

# Faixa aceita em `ultimos_gastos` e padrão quando `n` não é informado.
_N_PADRAO = 5
_N_MIN = 1
_N_MAX = 50

# Limite de resultados de `buscar_gastos` (os mais recentes primeiro).
_MAX_RESULTADOS_BUSCA = 20

# Máximo de meses aceitos em `evolucao_mensal`.
_MAX_MESES_EVOLUCAO = 60

_MODELO_PADRAO = "deepseek-flash"
_BASE_URL_PADRAO = "https://api.deepseek.com"
_MAX_STEPS_PADRAO = 4
_TEMPERATURE = 0.3
# Tempo máximo de cada chamada ao LLM (segundos) e tentativas extras do cliente HTTP.
_LLM_TIMEOUT_SECONDS = 30
_MAX_RETRIES = 1

# Carregador assíncrono dos registros da pessoa (a planilha é lida no máximo uma vez).
RegistrosLoader = Callable[[], Awaitable[list[Registro]]]


def _ferramenta(nome: str, descricao: str, propriedades: dict[str, Any], obrigatorios: list[str]):
    """Definição de uma ferramenta no formato OpenAI (function calling)."""
    return {
        "type": "function",
        "function": {
            "name": nome,
            "description": descricao,
            "parameters": {
                "type": "object",
                "properties": propriedades,
                "required": obrigatorios,
                "additionalProperties": False,
            },
        },
    }


def _propriedades_periodo() -> dict[str, Any]:
    """Propriedades `inicio`/`fim` (datas ISO inclusivas) comuns às ferramentas de período."""
    return {
        "inicio": {
            "type": "string",
            "description": "Data inicial do período, inclusive, no formato AAAA-MM-DD.",
        },
        "fim": {
            "type": "string",
            "description": "Data final do período, inclusive, no formato AAAA-MM-DD.",
        },
    }


def _propriedades_filtros() -> dict[str, Any]:
    """Filtros opcionais de categoria e forma de pagamento."""
    return {
        "categoria": {
            "type": "string",
            "description": "Filtra por categoria (opcional), como está na planilha.",
        },
        "metodo_pagamento": {
            "type": "string",
            "description": "Filtra por forma de pagamento (opcional), como está na planilha.",
        },
    }


def _propriedades_dois_periodos() -> dict[str, Any]:
    """Períodos `a` (referência) e `b` (comparado) de `comparar_periodos`."""
    props: dict[str, Any] = {}
    for lado, papel in (("a", "de referência, normalmente o anterior"), ("b", "comparado")):
        props[f"inicio_{lado}"] = {
            "type": "string",
            "description": f"Data inicial do período {lado} ({papel}), AAAA-MM-DD.",
        }
        props[f"fim_{lado}"] = {
            "type": "string",
            "description": f"Data final do período {lado} ({papel}), AAAA-MM-DD.",
        }
    return props


TOOLS: list[dict[str, Any]] = [
    _ferramenta(
        "total_periodo",
        "Soma total gasta em um período, por moeda, com filtros opcionais de categoria(s) e "
        "forma de pagamento. Para 'X e Y juntos', passe as categorias em `categorias`.",
        {
            **_propriedades_periodo(),
            **_propriedades_filtros(),
            "categorias": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Soma de várias categorias juntas (opcional).",
            },
        },
        ["inicio", "fim"],
    ),
    _ferramenta(
        "comparar_periodos",
        "Compara o total de dois períodos (a = referência, b = comparado): diferença e "
        "variação percentual já calculadas. Use para 'a mais', 'a menos', 'comparado a'.",
        {**_propriedades_dois_periodos(), **_propriedades_filtros()},
        ["inicio_a", "fim_a", "inicio_b", "fim_b"],
    ),
    _ferramenta(
        "media_por_periodo",
        "Média de gasto por dia, semana ou mês dentro de um período, por moeda.",
        {
            **_propriedades_periodo(),
            "granularidade": {
                "type": "string",
                "enum": list(GRANULARIDADES),
                "description": "Unidade da média: dia, semana ou mes.",
            },
            **_propriedades_filtros(),
        },
        ["inicio", "fim", "granularidade"],
    ),
    _ferramenta(
        "maiores_gastos",
        "Lista os maiores gastos (mais caros) de um período, do maior para o menor.",
        {
            **_propriedades_periodo(),
            "n": {
                "type": "integer",
                "description": f"Quantos gastos listar ({_N_MIN} a {_N_MAX}; padrão 5).",
            },
            **_propriedades_filtros(),
        },
        ["inicio", "fim"],
    ),
    _ferramenta(
        "contar_gastos",
        "Conta quantos gastos houve no período e o ticket médio (valor médio por gasto).",
        {**_propriedades_periodo(), **_propriedades_filtros()},
        ["inicio", "fim"],
    ),
    _ferramenta(
        "participacao_por_categoria",
        "Quanto cada categoria representa do total do período (valor e percentual).",
        _propriedades_periodo(),
        ["inicio", "fim"],
    ),
    _ferramenta(
        "evolucao_mensal",
        "Total mês a mês no período, com a variação percentual de cada mês sobre o anterior.",
        {**_propriedades_periodo(), **_propriedades_filtros()},
        ["inicio", "fim"],
    ),
    _ferramenta(
        "total_por_categoria",
        "Soma gasta por categoria em um período.",
        _propriedades_periodo(),
        ["inicio", "fim"],
    ),
    _ferramenta(
        "total_por_metodo",
        "Soma gasta por forma de pagamento em um período.",
        _propriedades_periodo(),
        ["inicio", "fim"],
    ),
    _ferramenta(
        "ultimos_gastos",
        "Lista os gastos mais recentes, do mais novo para o mais antigo.",
        {
            "n": {
                "type": "integer",
                "description": f"Quantidade de gastos a listar ({_N_MIN} a {_N_MAX}; padrão 5).",
            }
        },
        [],
    ),
    _ferramenta(
        "parcelas_futuras",
        "Lista as parcelas futuras de compras no crédito parcelado, por mês.",
        {},
        [],
    ),
    _ferramenta(
        "buscar_gastos",
        "Busca gastos cuja descrição ou categoria contenha o texto, sem diferenciar "
        "maiúsculas nem acentos (no máximo 20, os mais recentes primeiro).",
        {
            "texto": {
                "type": "string",
                "description": "Texto procurado na descrição ou na categoria.",
            },
            **_propriedades_periodo(),
        },
        ["texto"],
    ),
]


class ChatError(Exception):
    """Falha ao conversar com o LLM (exceção do cliente ou resposta malformada)."""


class _ChamadaInvalida(Exception):
    """Argumento inválido em uma chamada de ferramenta; vira `{"erro": ...}` para o modelo."""


def _parse_data_arg(valor: Any) -> date:
    """Interpreta um argumento de data no formato `AAAA-MM-DD`."""
    if not isinstance(valor, str):
        raise _ChamadaInvalida(f"data inválida: {valor!r}")
    try:
        return datetime.strptime(valor, "%Y-%m-%d").date()
    except ValueError as exc:
        raise _ChamadaInvalida(f"data inválida: {valor!r}") from exc


def _parse_periodo(argumentos: dict[str, Any]) -> tuple[date, date]:
    """Extrai `(inicio, fim)` validados; se invertidos, devolve em ordem."""
    inicio = _parse_data_arg(argumentos.get("inicio"))
    fim = _parse_data_arg(argumentos.get("fim"))
    return (inicio, fim) if inicio <= fim else (fim, inicio)


def _parse_data_opcional(valor: Any) -> date | None:
    """Data opcional (ausente/`None` → `None`); malformada é `_ChamadaInvalida`."""
    return None if valor is None else _parse_data_arg(valor)


def _parse_n_arg(valor: Any) -> int:
    """Interpreta o argumento opcional `n`; ausente usa o padrão 5."""
    if valor is None:
        return _N_PADRAO
    if isinstance(valor, bool):
        raise _ChamadaInvalida(f"n inválido: {valor!r}")
    if isinstance(valor, int):
        numero = valor
    elif isinstance(valor, float) and valor.is_integer():
        numero = int(valor)
    elif isinstance(valor, str):
        try:
            numero = int(valor.strip())
        except ValueError as exc:
            raise _ChamadaInvalida(f"n inválido: {valor!r}") from exc
    else:
        raise _ChamadaInvalida(f"n inválido: {valor!r}")
    if not _N_MIN <= numero <= _N_MAX:
        raise _ChamadaInvalida(f"n fora da faixa {_N_MIN} a {_N_MAX}: {numero!r}")
    return numero


def _parse_texto_arg(valor: Any) -> str:
    """Valida o argumento obrigatório `texto` de `buscar_gastos`."""
    if not isinstance(valor, str) or not valor.strip():
        raise _ChamadaInvalida(f"texto inválido: {valor!r}")
    return valor.strip()


def _parse_filtro_arg(valor: Any, campo: str) -> str | None:
    """Valida um filtro opcional; ausente/`None` → `None` (sem filtro)."""
    if valor is None:
        return None
    if not isinstance(valor, str) or not valor.strip():
        raise _ChamadaInvalida(f"{campo} inválido: {valor!r}")
    return valor.strip()


def _parse_categorias(argumentos: dict[str, Any]) -> str | list[str] | None:
    """Une `categoria` (texto) e `categorias` (lista) em um único filtro."""
    unica = _parse_filtro_arg(argumentos.get("categoria"), "categoria")
    bruto = argumentos.get("categorias")
    if bruto is None:
        return unica
    if not isinstance(bruto, list) or not all(isinstance(c, str) and c.strip() for c in bruto):
        raise _ChamadaInvalida(f"categorias inválidas: {bruto!r}")
    lista = [c.strip() for c in bruto]
    if unica is not None and unica not in lista:
        lista.append(unica)
    return lista


def _sem_acento(texto: str) -> str:
    """Minúsculas e sem acentos, para busca tolerante."""
    decomposto = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in decomposto if not unicodedata.combining(c)).casefold()


# Regra: nenhum Decimal/float cru vai ao modelo (valores e percentuais saem como strings
# formatadas); inteiros de dado da planilha (ex.: `parcelas`) são permitidos.
def _totais_json(totais: dict[str, Any]) -> dict[str, str]:
    """Totais por moeda com os valores já formatados."""
    return {moeda: format_valor(moeda, valor) for moeda, valor in sorted(totais.items())}


def _registro_json(registro: Registro) -> dict[str, Any]:
    """Um registro no formato enviado ao modelo."""
    return {
        "data": registro.data.isoformat(),
        "descricao": registro.descricao,
        "categoria": registro.categoria,
        "metodo_pagamento": registro.metodo_pagamento,
        "valor": format_valor(registro.moeda, registro.valor_compra),
        "parcelas": registro.quant_parcelas,
    }


def _registros_json(registros: list[Registro]) -> list[dict[str, Any]]:
    """Lista de registros no formato enviado ao modelo."""
    return [_registro_json(registro) for registro in registros]


def _periodo_txt(inicio: date, fim: date) -> str:
    """ "de AAAA-MM-DD a AAAA-MM-DD" para os textos prontos."""
    return f"de {inicio.isoformat()} a {fim.isoformat()}"


def _totais_txt(totais: dict[str, Any]) -> str:
    """Totais por moeda formatados e unidos por " + "."""
    return " + ".join(format_valor(moeda, valor) for moeda, valor in sorted(totais.items()))


def _filtros_txt(categoria: str | list[str] | None, metodo: str | None) -> str:
    """Sufixo descrevendo os filtros aplicados (vazio sem filtros)."""
    partes = []
    if categoria is not None:
        lista = [categoria] if isinstance(categoria, str) else categoria
        partes.append("categoria: " + ", ".join(lista))
    if metodo is not None:
        partes.append(f"pagamento: {metodo}")
    return f" ({'; '.join(partes)})" if partes else ""


def _registro_txt(registro: Registro) -> str:
    """Um gasto em uma linha curta para os textos prontos."""
    extra = f", {registro.quant_parcelas}x" if registro.quant_parcelas > 1 else ""
    descricao = registro.descricao or registro.categoria
    return (
        f"{registro.data.isoformat()} {descricao} "
        f"{format_valor(registro.moeda, registro.valor_compra)} "
        f"({registro.categoria}, {registro.metodo_pagamento}{extra})"
    )


def _cap(texto: str) -> str:
    """Primeira letra maiúscula, sem mexer no resto."""
    return texto[:1].upper() + texto[1:]


def _parse_periodo_sufixo(argumentos: dict[str, Any], lado: str) -> tuple[date, date]:
    """Extrai `(inicio_<lado>, fim_<lado>)` validados; se invertidos, devolve em ordem."""
    inicio = _parse_data_arg(argumentos.get(f"inicio_{lado}"))
    fim = _parse_data_arg(argumentos.get(f"fim_{lado}"))
    return (inicio, fim) if inicio <= fim else (fim, inicio)


def _grupos_txt(rotulo: str, inicio: date, fim: date, grupos: dict[str, dict[str, Any]]) -> str:
    """Texto pronto dos totais agrupados por categoria ou forma de pagamento."""
    if not grupos:
        return f"Não há gastos registrados {_periodo_txt(inicio, fim)}."
    itens = "; ".join(f"{chave}: {_totais_txt(totais)}" for chave, totais in grupos.items())
    return f"Por {rotulo} {_periodo_txt(inicio, fim)}: {itens}."


def _correcao(soltos: list[str]) -> str:
    """Mensagem de sistema pedindo para refazer a resposta só com números das ferramentas."""
    return (
        "Sua resposta tem números que não vieram das ferramentas nem da conversa: "
        + ", ".join(soltos)
        + ". Você NUNCA faz contas. Copie os valores exatamente do campo texto das ferramentas "
        "ou chame a ferramenta certa; se nenhuma entrega o número, diga que ainda não consegue "
        "calcular isso."
    )


class ChatAgent:
    """Conversa com o usuário e consulta a planilha com ferramentas só de leitura."""

    def __init__(
        self,
        api_key: str,
        model: str = _MODELO_PADRAO,
        base_url: str = _BASE_URL_PADRAO,
        timezone: str = "America/Sao_Paulo",
        client: Any | None = None,
        max_steps: int = _MAX_STEPS_PADRAO,
        timeout: float = _LLM_TIMEOUT_SECONDS,
    ) -> None:
        # `client` permite injetar um fake nos testes; em produção, openai.AsyncOpenAI.
        self.model = model
        self.timezone = timezone
        self.max_steps = max(1, max_steps)
        self.timeout = timeout
        self.client: Any = (
            client
            if client is not None
            else AsyncOpenAI(
                api_key=api_key,
                base_url=base_url,
                timeout=timeout,
                max_retries=_MAX_RETRIES,
            )
        )

    async def answer(
        self,
        pergunta: str,
        agora: datetime,
        context: Context,
        registros_loader: RegistrosLoader,
    ) -> str:
        """Responde à pergunta, chamando ferramentas de leitura até chegar a um texto.

        A planilha (`registros_loader`) é lida no máximo uma vez e apenas se alguma ferramenta
        for usada; exceções do loader propagam sem mudança.
        """
        hoje = agora.astimezone(ZoneInfo(self.timezone)).date()
        mensagens: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": CHAT_SYSTEM_PROMPT.format(
                    hoje=hoje.isoformat(),
                    dia_semana=_DIAS_SEMANA[hoje.weekday()],
                ),
            }
        ]
        mensagens.extend(context.as_messages())
        mensagens.append({"role": "user", "content": pergunta})

        # Lê a planilha uma única vez, na primeira ferramenta que precisar dela.
        cache: list[list[Registro]] = []

        async def registros() -> list[Registro]:
            if not cache:
                cache.append(await registros_loader())
            return cache[0]

        fontes = [pergunta, *(str(m.get("content") or "") for m in context.as_messages())]
        textos: list[str] = []  # campos "texto" das ferramentas chamadas no turno
        limite = self.max_steps
        corrigiu = False
        passo = 0
        while passo < limite:
            passo += 1
            mensagem = await self._completar(mensagens)
            chamadas = getattr(mensagem, "tool_calls", None)
            if not chamadas:
                conteudo = getattr(mensagem, "content", None)
                soltos = (
                    numeros_nao_fundamentados(conteudo, fontes) if isinstance(conteudo, str) else []
                )
                if not soltos:
                    return self._resposta_final(conteudo)
                logger.warning("chat.numero_nao_fundamentado quantidade=%d", len(soltos))
                if corrigiu:
                    return self._fallback(textos)
                corrigiu = True
                limite += 1  # passo extra, além de max_steps, para a correção
                mensagens.append({"role": "assistant", "content": conteudo})
                mensagens.append({"role": "system", "content": _correcao(soltos)})
                continue
            mensagens.append(
                {
                    "role": "assistant",
                    "content": getattr(mensagem, "content", None),
                    "tool_calls": [self._serializar_chamada(chamada) for chamada in chamadas],
                }
            )
            for chamada in chamadas:
                resultado = await self._executar(chamada, registros, hoje)
                conteudo_tool = json.dumps(resultado, ensure_ascii=False)
                fontes.append(conteudo_tool)
                if isinstance(resultado.get("texto"), str):
                    textos.append(resultado["texto"])
                mensagens.append(
                    {
                        "role": "tool",
                        "tool_call_id": getattr(chamada, "id", None),
                        "content": conteudo_tool,
                    }
                )

        logger.warning("agente conversacional estourou %d passos", limite)
        return self._fallback(textos) if corrigiu else MSG_CHAT_FALHOU

    @staticmethod
    def _fallback(textos: list[str]) -> str:
        """Junta os textos prontos das ferramentas; sem nenhum, avisa que não calcula."""
        if not textos:
            return MSG_CHAT_SEM_CALCULO
        return html.escape("\n".join(textos), quote=False)

    async def _completar(self, mensagens: list[dict[str, Any]]) -> Any:
        """Chama o LLM com timeout e devolve a mensagem; falhas viram `ChatError`."""
        try:
            resposta = await asyncio.wait_for(
                self.client.chat.completions.create(
                    model=self.model,
                    temperature=_TEMPERATURE,
                    tools=TOOLS,
                    tool_choice="auto",
                    messages=mensagens,
                ),
                timeout=self.timeout,
            )
        except TimeoutError as exc:
            raise ChatError("tempo esgotado ao consultar o LLM") from exc
        except Exception as exc:  # qualquer falha do cliente vira ChatError
            raise ChatError(f"falha ao consultar o LLM: {exc}") from exc
        try:
            escolhas = resposta.choices
            mensagem = escolhas[0].message if escolhas else None
        except (AttributeError, IndexError, KeyError, TypeError) as exc:
            raise ChatError("resposta do LLM malformada") from exc
        if mensagem is None:
            raise ChatError("resposta do LLM malformada")
        return mensagem

    @staticmethod
    def _serializar_chamada(chamada: Any) -> dict[str, Any]:
        """Converte uma tool call do cliente no `dict` simples enviado de volta ao modelo."""
        funcao = getattr(chamada, "function", None)
        return {
            "id": getattr(chamada, "id", None),
            "type": getattr(chamada, "type", None) or "function",
            "function": {
                "name": getattr(funcao, "name", None),
                "arguments": getattr(funcao, "arguments", None) or "{}",
            },
        }

    @staticmethod
    def _resposta_final(conteudo: Any) -> str:
        """Texto do modelo escapado para HTML do Telegram; vazio vira a mensagem padrão."""
        texto = html.escape(conteudo) if isinstance(conteudo, str) else ""
        return texto if texto.strip() else MSG_LEITURA_NAO_SUPORTADA

    async def _executar(
        self,
        chamada: Any,
        registros: Callable[[], Awaitable[list[Registro]]],
        hoje: date,
    ) -> dict[str, Any]:
        """Executa uma chamada; argumentos inválidos viram `{"erro": motivo}`."""
        funcao = getattr(chamada, "function", None)
        nome = getattr(funcao, "name", None)
        bruto = getattr(funcao, "arguments", None)
        try:
            argumentos = json.loads(bruto) if bruto else {}
        except (TypeError, ValueError):
            return {"erro": "argumentos não são JSON válido"}
        if not isinstance(argumentos, dict):
            return {"erro": "argumentos não são um objeto JSON"}
        try:
            return await self._rodar(nome, argumentos, registros, hoje)
        except _ChamadaInvalida as exc:
            # Log sem o valor recebido do modelo (pode conter dados do usuário).
            logger.info("ferramenta %s recusada (%s)", nome, type(exc).__name__)
            return {"erro": str(exc)}

    async def _rodar(
        self,
        nome: Any,
        argumentos: dict[str, Any],
        registros: Callable[[], Awaitable[list[Registro]]],
        hoje: date,
    ) -> dict[str, Any]:
        """Valida os argumentos e executa a ferramenta escolhida (só leitura)."""
        if nome == "total_periodo":
            return await self._total_periodo(argumentos, registros)
        if nome == "total_por_categoria":
            return await self._total_por_categoria(argumentos, registros)
        if nome == "total_por_metodo":
            return await self._total_por_metodo(argumentos, registros)
        if nome == "ultimos_gastos":
            return await self._ultimos_gastos(argumentos, registros)
        if nome == "parcelas_futuras":
            return await self._parcelas_futuras(registros, hoje)
        if nome == "buscar_gastos":
            return await self._buscar_gastos(argumentos, registros)
        if nome == "comparar_periodos":
            return await self._comparar_periodos(argumentos, registros)
        if nome == "media_por_periodo":
            return await self._media_por_periodo(argumentos, registros)
        if nome == "maiores_gastos":
            return await self._maiores_gastos(argumentos, registros)
        if nome == "contar_gastos":
            return await self._contar_gastos(argumentos, registros)
        if nome == "participacao_por_categoria":
            return await self._participacao_por_categoria(argumentos, registros)
        if nome == "evolucao_mensal":
            return await self._evolucao_mensal(argumentos, registros)
        raise _ChamadaInvalida(f"ferramenta desconhecida: {nome!r}")

    async def _total_periodo(
        self,
        argumentos: dict[str, Any],
        registros: Callable[[], Awaitable[list[Registro]]],
    ) -> dict[str, Any]:
        """Total do período, com filtros opcionais de categoria e forma de pagamento."""
        inicio, fim = _parse_periodo(argumentos)
        categoria = _parse_categorias(argumentos)
        metodo = _parse_filtro_arg(argumentos.get("metodo_pagamento"), "metodo_pagamento")
        totais = total_periodo(
            await registros(),
            inicio,
            fim,
            categoria=categoria,
            metodo_pagamento=metodo,
        )
        resultado: dict[str, Any] = {
            "inicio": inicio.isoformat(),
            "fim": fim.isoformat(),
            "total": _totais_json(totais),
        }
        if isinstance(categoria, str):
            resultado["categoria"] = categoria
        elif categoria is not None:
            resultado["categorias"] = categoria
        if metodo is not None:
            resultado["metodo_pagamento"] = metodo
        filtros = _filtros_txt(categoria, metodo)
        base = f"D{_periodo_txt(inicio, fim)[1:]}{filtros}"
        if totais:
            resultado["texto"] = f"{base} você gastou {_totais_txt(totais)}."
        else:
            resultado["texto"] = f"{base} não há gastos registrados."
        return resultado

    async def _total_por_categoria(
        self,
        argumentos: dict[str, Any],
        registros: Callable[[], Awaitable[list[Registro]]],
    ) -> dict[str, Any]:
        """Total do período agrupado por categoria."""
        inicio, fim = _parse_periodo(argumentos)
        grupos = total_por_categoria(await registros(), inicio, fim)
        return {
            "inicio": inicio.isoformat(),
            "fim": fim.isoformat(),
            "por_categoria": {chave: _totais_json(totais) for chave, totais in grupos.items()},
            "texto": _grupos_txt("categoria", inicio, fim, grupos),
        }

    async def _total_por_metodo(
        self,
        argumentos: dict[str, Any],
        registros: Callable[[], Awaitable[list[Registro]]],
    ) -> dict[str, Any]:
        """Total do período agrupado por forma de pagamento."""
        inicio, fim = _parse_periodo(argumentos)
        grupos = total_por_metodo(await registros(), inicio, fim)
        return {
            "inicio": inicio.isoformat(),
            "fim": fim.isoformat(),
            "por_metodo": {chave: _totais_json(totais) for chave, totais in grupos.items()},
            "texto": _grupos_txt("forma de pagamento", inicio, fim, grupos),
        }

    async def _ultimos_gastos(
        self,
        argumentos: dict[str, Any],
        registros: Callable[[], Awaitable[list[Registro]]],
    ) -> dict[str, Any]:
        """Os `n` gastos mais recentes."""
        n = _parse_n_arg(argumentos.get("n"))
        selecionados = ultimos(await registros(), n)
        if selecionados:
            texto = "Últimos gastos: " + "; ".join(_registro_txt(r) for r in selecionados) + "."
        else:
            texto = "Não há gastos registrados."
        return {"gastos": _registros_json(selecionados), "texto": texto}

    async def _parcelas_futuras(
        self,
        registros: Callable[[], Awaitable[list[Registro]]],
        hoje: date,
    ) -> dict[str, Any]:
        """Parcelas futuras por mês, com os valores formatados."""
        meses = parcelas_futuras(await registros(), hoje)
        if meses:
            texto = (
                "Parcelas futuras: "
                + "; ".join(f"{mes} {_totais_txt(totais)}" for mes, totais in meses.items())
                + "."
            )
        else:
            texto = "Não há parcelas futuras."
        return {
            "meses": {chave: _totais_json(totais) for chave, totais in meses.items()},
            "texto": texto,
        }

    async def _buscar_gastos(
        self,
        argumentos: dict[str, Any],
        registros: Callable[[], Awaitable[list[Registro]]],
    ) -> dict[str, Any]:
        """Busca por texto em descrição/categoria (sem caixa nem acentos)."""
        original = _parse_texto_arg(argumentos.get("texto"))
        texto = _sem_acento(original)
        inicio = _parse_data_opcional(argumentos.get("inicio"))
        fim = _parse_data_opcional(argumentos.get("fim"))
        if inicio is not None and fim is not None and inicio > fim:
            inicio, fim = fim, inicio

        encontrados = [
            registro
            for registro in await registros()
            if texto in _sem_acento(registro.descricao) or texto in _sem_acento(registro.categoria)
        ]
        if inicio is not None:
            encontrados = [registro for registro in encontrados if registro.data >= inicio]
        if fim is not None:
            encontrados = [registro for registro in encontrados if registro.data <= fim]
        ordenados = sorted(
            enumerate(encontrados),
            key=lambda par: (par[1].data, par[0]),
            reverse=True,
        )
        selecionados = [registro for _, registro in ordenados[:_MAX_RESULTADOS_BUSCA]]
        if selecionados:
            texto = (
                f"Encontrei {len(selecionados)} gasto(s) para '{original}': "
                + "; ".join(_registro_txt(r) for r in selecionados)
                + "."
            )
        else:
            texto = f"Não encontrei gastos para '{original}'."
        return {
            "busca": original,
            "gastos": _registros_json(selecionados),
            "texto": texto,
        }

    @staticmethod
    def _filtros(argumentos: dict[str, Any]) -> tuple[str | list[str] | None, str | None]:
        """Filtros opcionais comuns às ferramentas de cálculo."""
        return (
            _parse_categorias(argumentos),
            _parse_filtro_arg(argumentos.get("metodo_pagamento"), "metodo_pagamento"),
        )

    async def _comparar_periodos(
        self,
        argumentos: dict[str, Any],
        registros: Callable[[], Awaitable[list[Registro]]],
    ) -> dict[str, Any]:
        """Compara dois períodos: diferença e variação percentual calculadas em Python."""
        periodo_a = _parse_periodo_sufixo(argumentos, "a")
        periodo_b = _parse_periodo_sufixo(argumentos, "b")
        categoria, metodo = self._filtros(argumentos)
        comparacao = comparar_periodos(await registros(), periodo_a, periodo_b, categoria, metodo)
        rotulo_a, rotulo_b = _periodo_txt(*periodo_a), _periodo_txt(*periodo_b)
        por_moeda: dict[str, Any] = {}
        frases: list[str] = []
        for moeda, comp in comparacao.items():
            if comp.diferenca > 0:
                sentido, texto_dif = "a mais", f"{format_valor(moeda, comp.diferenca)} a mais"
            elif comp.diferenca < 0:
                sentido, texto_dif = "a menos", f"{format_valor(moeda, -comp.diferenca)} a menos"
            else:
                sentido, texto_dif = "igual", "sem diferença"
            variacao = format_percentual(comp.variacao_percentual)
            por_moeda[moeda] = {
                "total_a": format_valor(moeda, comp.total_a),
                "total_b": format_valor(moeda, comp.total_b),
                "diferenca": format_valor(moeda, abs(comp.diferenca)),
                "sentido": sentido,
                "variacao_percentual": variacao,
            }
            frases.append(
                f"{_cap(rotulo_a)} você gastou {format_valor(moeda, comp.total_a)}; "
                f"{rotulo_b}, {format_valor(moeda, comp.total_b)} — {texto_dif} ({variacao})."
            )
        texto = (
            " ".join(frases)
            if frases
            else f"Não há gastos {rotulo_a} nem {rotulo_b}{_filtros_txt(categoria, metodo)}."
        )
        resultado: dict[str, Any] = {
            "periodo_a": {"inicio": periodo_a[0].isoformat(), "fim": periodo_a[1].isoformat()},
            "periodo_b": {"inicio": periodo_b[0].isoformat(), "fim": periodo_b[1].isoformat()},
            "por_moeda": por_moeda,
            "texto": texto,
        }
        return resultado

    async def _media_por_periodo(
        self,
        argumentos: dict[str, Any],
        registros: Callable[[], Awaitable[list[Registro]]],
    ) -> dict[str, Any]:
        """Média por dia, semana ou mês."""
        inicio, fim = _parse_periodo(argumentos)
        granularidade = argumentos.get("granularidade")
        if granularidade not in GRANULARIDADES:
            raise _ChamadaInvalida(f"granularidade inválida: {granularidade!r}")
        categoria, metodo = self._filtros(argumentos)
        medias = media_por_periodo(await registros(), inicio, fim, granularidade, categoria, metodo)
        unidade = {"dia": "dia", "semana": "semana", "mes": "mês"}[granularidade]
        base = f"{_periodo_txt(inicio, fim)}{_filtros_txt(categoria, metodo)}"
        if medias:
            texto = f"Média por {unidade} {base}: {_totais_txt(medias)}."
        else:
            texto = f"Não há gastos {base}."
        return {
            "inicio": inicio.isoformat(),
            "fim": fim.isoformat(),
            "granularidade": granularidade,
            "media": _totais_json(medias),
            "texto": texto,
        }

    async def _maiores_gastos(
        self,
        argumentos: dict[str, Any],
        registros: Callable[[], Awaitable[list[Registro]]],
    ) -> dict[str, Any]:
        """Os `n` maiores gastos do período."""
        inicio, fim = _parse_periodo(argumentos)
        n = _parse_n_arg(argumentos.get("n"))
        categoria, metodo = self._filtros(argumentos)
        maiores = maiores_gastos(await registros(), inicio, fim, n, categoria, metodo)
        base = f"{_periodo_txt(inicio, fim)}{_filtros_txt(categoria, metodo)}"
        if maiores:
            texto = f"Maiores gastos {base}: " + "; ".join(_registro_txt(r) for r in maiores) + "."
        else:
            texto = f"Não há gastos {base}."
        return {
            "inicio": inicio.isoformat(),
            "fim": fim.isoformat(),
            "gastos": _registros_json(maiores),
            "texto": texto,
        }

    async def _contar_gastos(
        self,
        argumentos: dict[str, Any],
        registros: Callable[[], Awaitable[list[Registro]]],
    ) -> dict[str, Any]:
        """Quantidade de gastos e ticket médio por moeda."""
        inicio, fim = _parse_periodo(argumentos)
        categoria, metodo = self._filtros(argumentos)
        quantidade, ticket = contar_gastos(await registros(), inicio, fim, categoria, metodo)
        base = f"{_periodo_txt(inicio, fim)}{_filtros_txt(categoria, metodo)}"
        if quantidade:
            texto = f"Foram {quantidade} gasto(s) {base}; ticket médio {_totais_txt(ticket)}."
        else:
            texto = f"Não há gastos {base}."
        return {
            "inicio": inicio.isoformat(),
            "fim": fim.isoformat(),
            "quantidade": str(quantidade),
            "ticket_medio": _totais_json(ticket),
            "texto": texto,
        }

    async def _participacao_por_categoria(
        self,
        argumentos: dict[str, Any],
        registros: Callable[[], Awaitable[list[Registro]]],
    ) -> dict[str, Any]:
        """Valor e percentual de cada categoria no total do período."""
        inicio, fim = _parse_periodo(argumentos)
        partes = participacao_por_categoria(await registros(), inicio, fim)
        por_moeda = {
            moeda: [
                {
                    "categoria": categoria,
                    "total": format_valor(moeda, total),
                    "percentual": format_percentual(percentual, com_sinal=False),
                }
                for categoria, total, percentual in itens
            ]
            for moeda, itens in partes.items()
        }
        rotulo = _periodo_txt(inicio, fim)
        if partes:
            frases = []
            for moeda, itens in por_moeda.items():
                lista = ", ".join(
                    f"{i['categoria']} {i['total']} ({i['percentual']})" for i in itens
                )
                frases.append(f"{lista}" if len(por_moeda) == 1 else f"{moeda}: {lista}")
            texto = f"Participação por categoria {rotulo}: " + "; ".join(frases) + "."
        else:
            texto = f"Não há gastos {rotulo}."
        return {
            "inicio": inicio.isoformat(),
            "fim": fim.isoformat(),
            "por_moeda": por_moeda,
            "texto": texto,
        }

    async def _evolucao_mensal(
        self,
        argumentos: dict[str, Any],
        registros: Callable[[], Awaitable[list[Registro]]],
    ) -> dict[str, Any]:
        """Total mês a mês com a variação sobre o mês anterior."""
        inicio, fim = _parse_periodo(argumentos)
        if (fim.year - inicio.year) * 12 + fim.month - inicio.month + 1 > _MAX_MESES_EVOLUCAO:
            raise _ChamadaInvalida(f"período maior que {_MAX_MESES_EVOLUCAO} meses")
        categoria, metodo = self._filtros(argumentos)
        meses = evolucao_mensal(await registros(), inicio, fim, categoria, metodo)
        base = f"{_periodo_txt(inicio, fim)}{_filtros_txt(categoria, metodo)}"
        moedas = sorted(meses[0]["totais"]) if meses else []
        meses_json = [
            {
                "mes": item["mes"],
                "totais": _totais_json(item["totais"]),
                "variacao_percentual": {
                    moeda: format_percentual(var)
                    for moeda, var in sorted(item["variacao_percentual"].items())
                },
            }
            for item in meses
        ]
        if not moedas:
            texto = f"Não há gastos {base}."
        else:
            frases = []
            for moeda in moedas:
                itens = "; ".join(
                    f"{item['mes']} {format_valor(moeda, item['totais'][moeda])}"
                    + (
                        ""
                        if item["variacao_percentual"][moeda] is None and item is meses[0]
                        else f" ({format_percentual(item['variacao_percentual'][moeda])})"
                    )
                    for item in meses
                )
                frases.append(itens if len(moedas) == 1 else f"{moeda}: {itens}")
            texto = f"Evolução mensal {base}: " + " | ".join(frases) + "."
        return {
            "inicio": inicio.isoformat(),
            "fim": fim.isoformat(),
            "meses": meses_json,
            "texto": texto,
        }
