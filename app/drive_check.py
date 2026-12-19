"""Confere no Google Drive se a planilha do usuário ainda existe e não está na lixeira.

O Sheets API continua abrindo (e gravando em) uma planilha que está na lixeira do Drive,
que a pessoa não vê mais. O Drive API (`files.get` com `fields=id,trashed`) diz se ela foi
apagada (404) ou está na lixeira; o escopo `drive.file` cobre arquivos criados pelo app e
os escolhidos no Picker.
"""

from __future__ import annotations

import logging

import httpx

logger = logging.getLogger(__name__)

DRIVE_FILES_API = "https://www.googleapis.com/drive/v3/files"
_TIMEOUT = 10.0

OK = "ok"
APAGADA = "apagada"
LIXEIRA = "lixeira"


class DriveChecker:
    """Consulta o estado do arquivo no Drive com o access token da pessoa."""

    def __init__(self, http: httpx.AsyncClient | None = None, timeout: float = _TIMEOUT) -> None:
        self.http = http
        self.timeout = timeout

    async def estado(self, token: str, sheet_id: str) -> str | None:
        """``"ok"``, ``"apagada"`` (404), ``"lixeira"`` ou ``None`` (não deu para saber).

        Falhas de rede, 5xx, 403 (ex.: limite de uso) e respostas estranhas viram ``None``:
        na dúvida, o bot segue usando a planilha. Logs nunca incluem o token.
        """
        try:
            response = await self._get(token, sheet_id)
        except httpx.HTTPError:
            logger.warning("Falha de rede ao conferir a planilha no Drive")
            return None
        if response.status_code == 404:
            return APAGADA
        if response.status_code != 200:
            logger.warning("Drive respondeu %s ao conferir a planilha", response.status_code)
            return None
        try:
            dados = response.json()
        except ValueError:
            return None
        if not isinstance(dados, dict):
            return None
        return LIXEIRA if dados.get("trashed") is True else OK

    async def _get(self, token: str, sheet_id: str) -> httpx.Response:
        kwargs = {
            "params": {"fields": "id,trashed", "supportsAllDrives": "true"},
            "headers": {"Authorization": f"Bearer {token}"},
        }
        url = f"{DRIVE_FILES_API}/{sheet_id}"
        if self.http is not None:
            return await self.http.get(url, timeout=self.timeout, **kwargs)
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            return await client.get(url, **kwargs)
