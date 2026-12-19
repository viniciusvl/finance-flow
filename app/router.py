"""Roteador de intenção (escrita / entrada / investimento / leitura / outro) usando o Jev
(TypeSafe), com fallback no DeepSeek. Specs: specs/tasks/T12-intent-router.md e
specs/tasks/T42-entradas-investimentos-saldo.md
"""

import asyncio
import json
import logging
import math
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

import httpx
from openai import AsyncOpenAI

from app.prompts import ROUTER_CRITERIA, ROUTER_FALLBACK_SYSTEM_PROMPT, ROUTER_INSTRUCTIONS

logger = logging.getLogger(__name__)

JEV_DEFAULT_MODEL = "jev-1.13.0"
JEV_DEFAULT_BASE_URL = "https://api.typesafe.ai"

# Cerca de código markdown: ```json\n...\n``` (a linguagem é opcional).
_CODE_FENCE_RE = re.compile(r"^```[A-Za-z0-9_-]*\s*\n?(.*?)\n?```$", re.DOTALL)


class Intencao(StrEnum):
    ESCRITA = "escrita"  # gasto: dinheiro que saiu
    ENTRADA = "entrada"  # dinheiro que entrou na conta (T42)
    INVESTIMENTO = "investimento"  # valor guardado/investido no mês (T42)
    LEITURA = "leitura"
    OUTRO = "outro"


class RouterError(Exception):
    """O Jev e o fallback falharam."""


@dataclass
class Rota:
    intencao: Intencao
    confianca: float
    origem: str  # "jev" | "fallback" | "vazio"
    probabilidades: dict[str, float] = field(default_factory=dict)
    modelo: str | None = None


class DeepSeekIntentFallback:
    """Classificador JSON no DeepSeek usado quando o Jev falha."""

    def __init__(
        self,
        api_key: str,
        model: str = "deepseek-flash",
        base_url: str = "https://api.deepseek.com",
        client: Any | None = None,
    ) -> None:
        # `client` permite injetar um fake nos testes; em produção, openai.AsyncOpenAI.
        self.model = model
        self.base_url = base_url
        self.client: Any = (
            client if client is not None else AsyncOpenAI(api_key=api_key, base_url=base_url)
        )

    def _build_messages(self, texto: str) -> list[dict[str, str]]:
        """Monta o system (prompt formatado) e o user (texto original)."""
        system = ROUTER_FALLBACK_SYSTEM_PROMPT.format(**ROUTER_CRITERIA)
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": texto},
        ]

    @staticmethod
    def _content_from_response(response: Any) -> Any:
        """Extrai `choices[0].message.content` de forma defensiva ou `None`."""
        try:
            return response.choices[0].message.content
        except (AttributeError, IndexError, KeyError, TypeError):
            return None

    @staticmethod
    def _parse_content(content: Any) -> dict[str, Any] | None:
        """Interpreta o conteúdo bruto do LLM como objeto JSON, ou `None` se inválido.

        Remove cercas de código markdown (```json … ```) antes do parse, como o
        `ExpenseExtractor` — o DeepSeek pode devolvê-las mesmo no modo `json_object`.
        """
        if not isinstance(content, str):
            return None
        text = content.strip()
        match = _CODE_FENCE_RE.match(text)
        if match:
            text = match.group(1).strip()
        if not text:
            return None
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _outro() -> Rota:
        """Rota padrão para respostas inválidas/ambíguas do fallback."""
        return Rota(Intencao.OUTRO, 0.0, origem="fallback")

    async def classify(self, texto: str) -> Rota:
        """Classifica via DeepSeek; formato inválido vira OUTRO e erro da API → `RouterError`."""
        try:
            response = await self.client.chat.completions.create(
                model=self.model,
                temperature=0,
                response_format={"type": "json_object"},
                messages=self._build_messages(texto),
            )
        except Exception as exc:  # noqa: BLE001 - qualquer erro da API vira RouterError
            raise RouterError("Falha ao consultar a API do DeepSeek (fallback)") from exc

        data = self._parse_content(self._content_from_response(response))
        if data is None:
            return self._outro()
        try:
            intencao = Intencao(data["intencao"])
            confianca = min(max(float(data["confianca"]), 0.0), 1.0)
        except (KeyError, ValueError, TypeError):
            return self._outro()
        return Rota(intencao, confianca, origem="fallback", modelo=self.model)


class IntentRouter:
    def __init__(
        self,
        api_key: str,
        model: str = JEV_DEFAULT_MODEL,
        base_url: str = JEV_DEFAULT_BASE_URL,
        threshold: float = 0.6,
        timeout: float = 3.0,
        http: httpx.AsyncClient | None = None,
        fallback: Any | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.threshold = threshold
        self.timeout = timeout
        self.fallback = fallback
        self.sleep = sleep
        # Só fecha o client que criou; um client injetado pertence ao chamador.
        self._owns_http = http is None
        self.http: httpx.AsyncClient = (
            http if http is not None else httpx.AsyncClient(timeout=timeout)
        )

    def _jev_body(self, texto: str) -> dict[str, Any]:
        """Corpo exato esperado pelo Jev; o texto vai somente no campo `state`."""
        return {
            "model": self.model,
            "state": texto,
            "questions": {
                "intencao": {
                    "type": "choice",
                    "instructions": ROUTER_INSTRUCTIONS,
                    "criteria": ROUTER_CRITERIA,
                }
            },
        }

    @staticmethod
    def _normalize(probabilities: dict[str, Any]) -> dict[str, float]:
        """Converte as probabilidades para float e normaliza para somar 1 (se possível)."""
        probs = {chave: float(valor) for chave, valor in probabilities.items()}
        total = sum(probs.values())
        if total > 0:
            return {chave: valor / total for chave, valor in probs.items()}
        return probs

    def _interpret_jev(self, data: dict[str, Any]) -> Rota:
        """Interpreta uma resposta 200 do Jev (passo 5 da spec)."""
        answer = data["answers"]["intencao"]
        probs = self._normalize(answer["probabilities"])
        try:
            intencao = Intencao(answer.get("choice"))
        except ValueError:
            intencao = Intencao(max(probs, key=probs.__getitem__))
        return Rota(
            intencao=intencao,
            confianca=probs.get(intencao.value, 0.0),
            origem="jev",
            probabilidades=probs,
            modelo=data.get("model"),
        )

    async def _post_jev(self, texto: str) -> httpx.Response:
        """Faz a requisição ao Jev (passo 3 da spec)."""
        return await self.http.post(
            f"{self.base_url}/v1/systemone",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json=self._jev_body(texto),
        )

    @staticmethod
    def _retry_after(response: httpx.Response) -> float:
        """Segundos a esperar após 429/529: `retry-after` limitado a [0, 5].

        Ausente, inválido ou não finito (ex.: `"nan"`/`"inf"`) → 1.0 (default);
        negativo é limitado a 0.0.
        """
        raw = response.headers.get("retry-after")
        try:
            seconds = float(raw)
        except (TypeError, ValueError):
            return 1.0
        if not math.isfinite(seconds):
            return 1.0
        return min(max(seconds, 0.0), 5.0)

    async def _try_jev(self, texto: str) -> Rota | None:
        """Chama o Jev; devolve `None` em qualquer falha para acionar o fallback."""
        try:
            response = await self._post_jev(texto)
            if response.status_code in (429, 529):
                # Uma única nova tentativa após esperar o `retry-after`.
                await self.sleep(self._retry_after(response))
                response = await self._post_jev(texto)
        except httpx.HTTPError:
            return None

        if response.status_code != 200:
            return None
        try:
            return self._interpret_jev(response.json())
        except (ValueError, KeyError, TypeError):
            return None

    async def _fallback(self, texto: str) -> Rota:
        """Classifica pelo fallback; sem fallback ou com erro → `RouterError`."""
        if self.fallback is None:
            raise RouterError("Jev falhou e não há fallback configurado")
        try:
            return await self.fallback.classify(texto)
        except Exception as exc:  # noqa: BLE001 - qualquer erro vira RouterError
            raise RouterError("Jev falhou e o fallback também falhou") from exc

    def _finalize(self, rota: Rota) -> Rota:
        """Aplica o limiar (passo 7) e registra a decisão (passo 8)."""
        if rota.confianca < self.threshold:
            rota.intencao = Intencao.OUTRO
        logger.info(
            "Roteado: intencao=%s confianca=%.3f origem=%s modelo=%s",
            rota.intencao,
            rota.confianca,
            rota.origem,
            rota.modelo,
        )
        return rota

    async def route(self, texto: str) -> Rota:
        if not texto or not texto.strip():
            return Rota(Intencao.OUTRO, 0.0, origem="vazio")

        if self.api_key:
            rota = await self._try_jev(texto)
            if rota is not None:
                return self._finalize(rota)

        return self._finalize(await self._fallback(texto))

    async def aclose(self) -> None:
        if self._owns_http:
            await self.http.aclose()
