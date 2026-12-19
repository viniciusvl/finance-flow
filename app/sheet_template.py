"""Modelo de planilha usado ao criar a planilha de cada pessoa (T41).

A planilha nova é uma **cópia fiel** do modelo do dono (abas, fórmulas, formatação,
validações e gráficos): o app baixa o modelo como `.xlsx` pelo link público e o envia ao
Drive da pessoa pedindo a conversão para Google Sheets. Como o arquivo é criado pelo app, o
escopo `drive.file` basta. Depois, as áreas de preenchimento são limpas, porque o modelo
pode ter lançamentos de exemplo ou do próprio dono.

O ID do modelo fica na configuração `SHEET_TEMPLATE_ID` (GitHub Secrets), nunca no código:
o arquivo do modelo não é publicado no repositório.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Callable

import httpx

from app.sheets import SheetsError
from app.template_anual import ABAS

logger = logging.getLogger(__name__)

EXPORT_URL = "https://docs.google.com/spreadsheets/d/{template_id}/export?format=xlsx"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SHEETS_MIME = "application/vnd.google-apps.spreadsheet"

# Nome do arquivo: "2027 - Controle de gastos".
TITULO_FORMATO = "{ano} - Controle de gastos"

# Áreas de preenchimento de cada aba mensal (Jan…Dez) que começam vazias.
AREAS_DE_PREENCHIMENTO: tuple[str, ...] = (
    "G5:I15",  # fontes de renda (entradas)
    "G20:I25",  # quanto vou guardar/investir
    "I30:I35",  # faturas dos cartões: pago?
    "B29:B40",  # metas do mês (caixas de seleção)
    "K6:Q24",  # gastos fixos
    "K31:Q105",  # gastos do dia a dia (variáveis)
)

_CACHE_SEGUNDOS = 3600
_DOWNLOAD_TIMEOUT = 60.0


def titulo_planilha(ano: int) -> str:
    """Nome do arquivo da planilha de um ano ("2027 - Controle de gastos")."""
    return TITULO_FORMATO.format(ano=ano)


def intervalos_para_limpar() -> list[str]:
    """Intervalos A1 (com a aba) das áreas de preenchimento de todos os meses."""
    return [f"'{aba}'!{area}" for aba in ABAS.values() for area in AREAS_DE_PREENCHIMENTO]


def corpo_multipart(nome: str, conteudo: bytes) -> tuple[bytes, str]:
    """Corpo `multipart/related` do upload no Drive, convertendo o `.xlsx` em planilha."""
    boundary = f"modelo-{uuid.uuid4().hex}"
    metadados = json.dumps({"name": nome, "mimeType": SHEETS_MIME}).encode("utf-8")
    corpo = b"".join(
        [
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode(),
            metadados,
            f"\r\n--{boundary}\r\nContent-Type: {XLSX_MIME}\r\n\r\n".encode(),
            conteudo,
            f"\r\n--{boundary}--\r\n".encode(),
        ]
    )
    return corpo, f"multipart/related; boundary={boundary}"


class TemplateSource:
    """Baixa o modelo (`.xlsx`) pelo link público, com cache em memória."""

    def __init__(
        self,
        template_id: str,
        http: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.monotonic,
        cache_segundos: float = _CACHE_SEGUNDOS,
    ) -> None:
        self.template_id = template_id
        self.http = http
        self.clock = clock
        self.cache_segundos = cache_segundos
        self._cache: bytes | None = None
        self._baixado_em = 0.0

    async def xlsx(self) -> bytes:
        """Conteúdo do modelo; `SheetsError` se o Google não entregar um `.xlsx`."""
        agora = self.clock()
        if self._cache is not None and agora - self._baixado_em < self.cache_segundos:
            return self._cache
        url = EXPORT_URL.format(template_id=self.template_id)
        try:
            response = await self._get(url)
        except httpx.TransportError:
            raise SheetsError("Falha de rede ao baixar o modelo da planilha") from None
        tipo = response.headers.get("content-type", "")
        if response.status_code != 200 or not tipo.startswith(XLSX_MIME):
            logger.warning("Modelo da planilha indisponível (status %s)", response.status_code)
            raise SheetsError(
                "Não consegui baixar o modelo da planilha (o link do modelo está público?)"
            )
        self._cache, self._baixado_em = response.content, agora
        return self._cache

    async def _get(self, url: str) -> httpx.Response:
        if self.http is not None:
            return await self.http.get(url, follow_redirects=True)
        async with httpx.AsyncClient(timeout=_DOWNLOAD_TIMEOUT) as client:
            return await client.get(url, follow_redirects=True)
