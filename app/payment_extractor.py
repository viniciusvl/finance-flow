"""Extração de pagamentos (intenção "escrita", v2) com DeepSeek.

O LLM extrai os campos; data/hora padrão vêm do timestamp da mensagem e o valor das parcelas é
calculado pela aplicação (app/payment.py). Spec: specs/tasks/T13-payment-extractor.md
"""

import json
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

from openai import AsyncOpenAI
from pydantic import ValidationError

from app.domain import CATEGORIAS_MODELO
from app.extractor import (
    MSG_DEFAULT_NOT_EXPENSE,
    MSG_INVALID_RESPONSE,
    ExpenseExtractor,
    ExtractionError,
)
from app.messages import (
    MSG_NAO_E_ENTRADA,
    MSG_NAO_E_INVESTIMENTO,
    MSG_PERGUNTA_PARCELAS,
    MSG_PERGUNTA_VALOR,
    MSG_PERGUNTA_VALOR_ENTRADA,
    MSG_PERGUNTA_VALOR_INVESTIMENTO,
    MSG_VALOR_NAO_INSERIDO,
)
from app.movimentos import Entrada, Investimento
from app.numeros_br import valor_do_modelo
from app.payment import MetodoPagamento, Pagamento, normalizar_metodo
from app.prompts import (
    CORRECTION_SYSTEM_PROMPT,
    ENTRADA_EXTRACTION_SYSTEM_PROMPT,
    INVESTIMENTO_EXTRACTION_SYSTEM_PROMPT,
    PAYMENT_EXTRACTION_SYSTEM_PROMPT,
    VALOR_FORA_DO_PADRAO_PROMPT,
)
from app.sheet_schema import SheetSchema

# Quantas vezes o modelo pode responder antes de desistir de um valor fora do padrão.
TENTATIVAS_VALOR = 2
logger = logging.getLogger(__name__)

# Horário no formato HH:MM (hora com 1 ou 2 dígitos, minutos com 2).
_TIME_RE = re.compile(r"^\d{1,2}:\d{2}$")

__all__ = [
    "MSG_DEFAULT_NOT_EXPENSE",
    "MSG_INVALID_RESPONSE",
    "ExtractionError",
    "PaymentExtractor",
    "ResultadoExtracao",
    "ResultadoMovimento",
]


@dataclass
class ResultadoMovimento:
    """Resultado da extração de uma entrada ou de um investimento (T42)."""

    registro: Entrada | Investimento | None = None
    pergunta: str | None = None  # valor faltando: o bot pergunta ao usuário
    erro: str | None = None  # não é desse tipo, resposta inválida ou valor fora do padrão


@dataclass
class ResultadoExtracao:
    pagamento: Pagamento | None = None
    pergunta: str | None = None  # dado obrigatório faltando: o bot pergunta ao usuário
    erro: str | None = None  # não é pagamento ou resposta inválida


class PaymentExtractor:
    """Extrai um pagamento de um texto livre chamando a API do DeepSeek."""

    def __init__(
        self,
        api_key: str,
        schema: SheetSchema,
        model: str = "deepseek-flash",
        base_url: str = "https://api.deepseek.com",
        default_currency: str = "BRL",
        timezone: str = "America/Sao_Paulo",
        client: Any | None = None,
    ) -> None:
        # `client` permite injetar um fake nos testes; em produção, openai.AsyncOpenAI.
        self.model = model
        self.base_url = base_url
        self.schema = schema
        self.default_currency = default_currency
        self.timezone = timezone
        self.client: Any = (
            client if client is not None else AsyncOpenAI(api_key=api_key, base_url=base_url)
        )

    def _build_messages(self, texto: str, local: datetime) -> list[dict[str, str]]:
        """Monta o system (prompt formatado) e o user (texto original exato)."""
        system = PAYMENT_EXTRACTION_SYSTEM_PROMPT.format(
            agora=local.strftime("%H:%M"),
            hoje=local.date().isoformat(),
            moeda_padrao=self.default_currency,
            schema=self.schema.prompt_context(),
        )
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": texto},
        ]

    async def _call_api(self, messages: list[dict[str, str]]) -> Any:
        """Chama a API do DeepSeek; erros são encadeados em `ExtractionError`."""
        try:
            return await self.client.chat.completions.create(
                model=self.model,
                temperature=0,
                response_format={"type": "json_object"},
                messages=messages,
            )
        except Exception as exc:
            raise ExtractionError("Falha ao consultar a API do DeepSeek") from exc

    @staticmethod
    def _content_from_response(response: Any) -> Any:
        """Extrai `choices[0].message.content` de forma defensiva (reaproveita o extrator v1).

        Respostas sem `choices`, lista vazia, sem `message` ou sem `content` retornam `None`.
        """
        return ExpenseExtractor._content_from_response(response)

    @staticmethod
    def _parse_content(content: Any) -> dict[str, Any] | None:
        """Interpreta o conteúdo do LLM como objeto JSON, ou `None` se inválido.

        Reaproveita a remoção de cercas de código do extrator v1; conteúdo não-string, JSON
        inválido ou que não seja objeto vira `None` (o chamador responde `MSG_INVALID_RESPONSE`).
        """
        if not isinstance(content, str):
            return None
        text = ExpenseExtractor._strip_code_fence(content)
        if not text:
            return None
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            return None
        return data if isinstance(data, dict) else None

    async def extract(self, texto: str, recebido_em: datetime) -> ResultadoExtracao:
        if not texto or not texto.strip():
            return ResultadoExtracao(erro=MSG_DEFAULT_NOT_EXPENSE)

        local = recebido_em.astimezone(ZoneInfo(self.timezone))
        data, erro = await self._consultar(self._build_messages(texto, local))
        if data is None:
            return ResultadoExtracao(erro=erro)

        if not data.get("is_pagamento"):
            return ResultadoExtracao(erro=data.get("motivo") or MSG_DEFAULT_NOT_EXPENSE)

        return self._resultado(data, texto, local)

    async def corrigir(self, texto: str, atual: Any, recebido_em: datetime) -> ResultadoExtracao:
        """Atualiza um gasto pendente a partir de uma correção em texto (T38)."""
        if not texto or not texto.strip():
            return ResultadoExtracao(erro=MSG_DEFAULT_NOT_EXPENSE)

        local = recebido_em.astimezone(ZoneInfo(self.timezone))
        system = CORRECTION_SYSTEM_PROMPT.format(
            agora=local.strftime("%H:%M"),
            hoje=local.date().isoformat(),
            moeda_padrao=self.default_currency,
            atual=json.dumps(atual.model_dump(mode="json"), ensure_ascii=False, indent=2),
            categorias=" | ".join(f'"{c}"' for c in CATEGORIAS_MODELO),
        )
        data, erro = await self._consultar(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": texto},
            ]
        )
        if data is None:
            return ResultadoExtracao(erro=erro)
        if not data.get("is_pagamento"):
            return ResultadoExtracao(erro=data.get("motivo") or MSG_DEFAULT_NOT_EXPENSE)
        return self._resultado(
            self._completar_com_atual(data, atual), atual.texto_original or texto, local
        )

    async def extrair_entrada(self, texto: str, recebido_em: datetime) -> ResultadoMovimento:
        """Extrai uma entrada de dinheiro (T42); a data padrão é a da mensagem."""
        if not texto or not texto.strip():
            return ResultadoMovimento(erro=MSG_NAO_E_ENTRADA)
        local = recebido_em.astimezone(ZoneInfo(self.timezone))
        system = ENTRADA_EXTRACTION_SYSTEM_PROMPT.format(
            agora=local.strftime("%H:%M"), hoje=local.date().isoformat()
        )
        data, erro = await self._consultar(
            [{"role": "system", "content": system}, {"role": "user", "content": texto}],
            flag="is_entrada",
            campo="valor",
        )
        if data is None:
            return ResultadoMovimento(erro=erro)
        if not data.get("is_entrada"):
            return ResultadoMovimento(erro=data.get("motivo") or MSG_NAO_E_ENTRADA)
        if data.get("valor") is None:
            return ResultadoMovimento(pergunta=MSG_PERGUNTA_VALOR_ENTRADA)
        try:
            entrada = Entrada(
                valor=data["valor"],
                descricao=self._resolve_descricao(data.get("descricao"), texto)[:60],
                data=self._parse_data(data.get("data")) or local.date(),
                texto_original=texto,
            )
        except ValidationError:
            return ResultadoMovimento(erro=MSG_INVALID_RESPONSE)
        return ResultadoMovimento(registro=entrada)

    async def extrair_investimento(
        self, texto: str, recebido_em: datetime, locais: list[str]
    ) -> ResultadoMovimento:
        """Extrai um valor guardado/investido (T42).

        `locais` são os locais já usados no mês (o modelo escolhe um deles ou sugere um
        novo); quem decide se é o mesmo local é o código (`escolher_local`), não a IA.
        """
        if not texto or not texto.strip():
            return ResultadoMovimento(erro=MSG_NAO_E_INVESTIMENTO)
        local = recebido_em.astimezone(ZoneInfo(self.timezone))
        lista = "\n".join(f"- {json.dumps(nome, ensure_ascii=False)}" for nome in locais)
        system = INVESTIMENTO_EXTRACTION_SYSTEM_PROMPT.format(locais=lista or "(nenhum ainda)")
        data, erro = await self._consultar(
            [{"role": "system", "content": system}, {"role": "user", "content": texto}],
            flag="is_investimento",
            campo="valor",
        )
        if data is None:
            return ResultadoMovimento(erro=erro)
        if not data.get("is_investimento"):
            return ResultadoMovimento(erro=data.get("motivo") or MSG_NAO_E_INVESTIMENTO)
        if data.get("valor") is None:
            return ResultadoMovimento(pergunta=MSG_PERGUNTA_VALOR_INVESTIMENTO)
        nome = data.get("local")
        if not isinstance(nome, str) or not nome.strip():
            nome = "Investimentos"
        try:
            investimento = Investimento(
                valor=data["valor"], local=nome, data=local.date(), texto_original=texto
            )
        except ValidationError:
            return ResultadoMovimento(erro=MSG_INVALID_RESPONSE)
        return ResultadoMovimento(registro=investimento)

    def _resultado(self, data: dict[str, Any], texto: str, local: datetime) -> ResultadoExtracao:
        """Valida o JSON do LLM e monta o `Pagamento` (mesmas regras da extração)."""
        # Passo 7: valor ausente → o bot pergunta ao usuário.
        if data.get("valor_compra") is None:
            return ResultadoExtracao(pergunta=MSG_PERGUNTA_VALOR)

        # Passo 8: compra parcelada sem o número de parcelas → o bot pergunta ao usuário.
        metodo = normalizar_metodo(data.get("metodo_pagamento"))
        quant_parcelas = data.get("quant_parcelas")
        if self._precisa_perguntar_parcelas(metodo, quant_parcelas):
            return ResultadoExtracao(pergunta=MSG_PERGUNTA_PARCELAS)

        data_pagamento, hora_pagamento = self._resolve_data_hora(data, local)

        try:
            pagamento = Pagamento(
                metodo_pagamento=metodo,
                data=data_pagamento,
                hora=hora_pagamento,
                quant_parcelas=quant_parcelas,
                valor_compra=data.get("valor_compra"),
                moeda=self._resolve_moeda(data.get("moeda")),
                categoria=data.get("categoria"),
                descricao=self._resolve_descricao(data.get("descricao"), texto),
                texto_original=texto,
            )
        except ValidationError:
            return ResultadoExtracao(erro=MSG_INVALID_RESPONSE)

        return ResultadoExtracao(pagamento=pagamento)

    async def _consultar(
        self,
        messages: list[dict[str, str]],
        flag: str = "is_pagamento",
        campo: str = "valor_compra",
    ) -> tuple[dict[str, Any] | None, str | None]:
        """Pede o JSON ao modelo e valida o valor sem IA, com uma segunda chance.

        `flag` é a chave booleana do tipo ("is_pagamento", "is_entrada", "is_investimento") e
        `campo`, a do valor. Se o valor vier fora do padrão brasileiro, devolve ao modelo a
        resposta dele com o erro e pede de novo (até `TENTATIVAS_VALOR` vezes no total). Se
        ainda vier errado, devolve `(None, MSG_VALOR_NAO_INSERIDO)`: nada é gravado.
        Retorno: `(dados, None)` com o valor já em `Decimal`, ou `(None, mensagem de erro)`.
        """
        for tentativa in range(1, TENTATIVAS_VALOR + 1):
            content = self._content_from_response(await self._call_api(messages))
            logger.debug("Resposta bruta do DeepSeek (tentativa %d): %r", tentativa, content)
            data = self._parse_content(content)
            if data is None:
                return None, MSG_INVALID_RESPONSE
            if not data.get(flag):
                return data, None
            bruto = data.get(campo)
            if self._validar_valor(data, campo):
                return data, None
            logger.warning(
                "Valor fora do padrão brasileiro (tentativa %d de %d)", tentativa, TENTATIVAS_VALOR
            )
            messages = [
                *messages,
                {"role": "assistant", "content": content or ""},
                {
                    "role": "user",
                    "content": VALOR_FORA_DO_PADRAO_PROMPT.format(
                        campo=campo, valor=json.dumps(bruto, ensure_ascii=False, default=str)
                    ),
                },
            ]
        return None, MSG_VALOR_NAO_INSERIDO

    @staticmethod
    def _validar_valor(data: dict[str, Any], campo: str = "valor_compra") -> bool:
        """Troca o valor (`campo`) do modelo pelo `Decimal` lido no padrão brasileiro.

        Validação sem IA (Babel): `False` se o modelo fugiu do padrão ("1.5", 1500).
        """
        try:
            data[campo] = valor_do_modelo(data.get(campo))
        except ValueError:
            return False
        return True

    @staticmethod
    def _completar_com_atual(data: dict[str, Any], atual: Any) -> dict[str, Any]:
        """Mantém os valores atuais nos campos que a correção não devolveu."""
        completo = dict(data)

        def atual_ou(chave: str, valor: Any) -> Any:
            novo = completo.get(chave)
            return valor if novo is None or novo == "" else novo

        completo["valor_compra"] = atual_ou("valor_compra", atual.valor_compra)
        completo["moeda"] = atual_ou("moeda", atual.moeda)
        completo["metodo_pagamento"] = atual_ou("metodo_pagamento", atual.metodo_pagamento)
        if completo.get("quant_parcelas") is None:
            completo["quant_parcelas"] = atual.quant_parcelas
        completo["categoria"] = atual_ou("categoria", atual.categoria)
        completo["descricao"] = atual_ou("descricao", atual.descricao)
        completo["data"] = atual_ou("data", atual.data.isoformat())
        if completo.get("hora") is None and atual.hora is not None:
            completo["hora"] = atual.hora.strftime("%H:%M")
        return completo

    @staticmethod
    def _precisa_perguntar_parcelas(metodo: MetodoPagamento, quant_parcelas: Any) -> bool:
        """True quando a compra é parcelada mas a quantidade de parcelas não foi informada.

        Crédito "à vista" com parcelas informadas é convertido em parcelado pelo próprio
        `Pagamento` (T10), então aqui só falta perguntar quando o número está ausente.
        """
        return quant_parcelas is None and metodo is MetodoPagamento.CREDITO_PARCELADO

    @staticmethod
    def _parse_data(value: Any) -> date | None:
        """Data ISO devolvida pelo LLM, ou `None` se ausente/inválida."""
        if isinstance(value, str):
            try:
                return date.fromisoformat(value.strip())
            except ValueError:
                return None
        return None

    @staticmethod
    def _parse_hora(value: Any) -> time | None:
        """Hora `HH:MM` devolvida pelo LLM, ou `None` se ausente/inválida."""
        if not isinstance(value, str):
            return None
        text = value.strip()
        if not _TIME_RE.match(text):
            return None
        horas, minutos = text.split(":")
        try:
            return time(int(horas), int(minutos))
        except ValueError:
            return None

    def _resolve_data_hora(self, data: dict[str, Any], local: datetime) -> tuple[date, time | None]:
        """Resolve data/hora determinísticas a partir do que o LLM devolveu (passo 9)."""
        data_llm = self._parse_data(data.get("data"))
        data_final = data_llm if data_llm is not None else local.date()

        hora = self._parse_hora(data.get("hora"))
        if hora is not None:
            hora_final: time | None = hora
        elif data_llm is not None and data_llm != local.date():
            # O LLM indicou uma data (passada) sem hora: não inventamos a hora de agora.
            hora_final = None
        else:
            hora_final = local.time().replace(second=0, microsecond=0)
        return data_final, hora_final

    @staticmethod
    def _resolve_descricao(value: Any, texto: str) -> str:
        """Descrição do LLM ou, se ausente/vazia, o próprio texto (limitado a 80 chars)."""
        if isinstance(value, str) and value.strip():
            return value
        return texto.strip()[:80]

    def _resolve_moeda(self, value: Any) -> Any:
        """Usa a moeda devolvida pelo LLM ou a padrão quando ausente (passo 11)."""
        return self.default_currency if value is None else value
