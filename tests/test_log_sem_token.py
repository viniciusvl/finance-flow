"""Regressão: httpx loga a URL de cada request em INFO, e a URL da API do
Telegram contém o token do bot. Depois de `create_app`, essas libs só logam
avisos e erros."""

import logging

from app.config import Settings
from app.main import create_app


class _Servico:
    async def handle_update(self, update):  # pragma: no cover - não é chamado
        return None


def test_httpx_nao_loga_urls_em_info():
    for nome in ("httpx", "httpcore"):
        logging.getLogger(nome).setLevel(logging.NOTSET)
    create_app(Settings(_env_file=None, telegram_webhook_secret="s"), service=_Servico())
    for nome in ("httpx", "httpcore"):
        assert not logging.getLogger(nome).isEnabledFor(logging.INFO)
