"""Gera um token aleatório seguro (módulo `secrets`).

Uso: python -m tools.gen_token [bytes]   (padrão: 32 bytes ≈ 43 caracteres)
Serve para TELEGRAM_WEBHOOK_SECRET, `state` do OAuth etc.
"""

import secrets
import sys


def gerar_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def main() -> None:
    nbytes = int(sys.argv[1]) if len(sys.argv) > 1 else 32
    print(gerar_token(nbytes))


if __name__ == "__main__":
    main()
