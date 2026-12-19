"""Auditoria #12: build que falha no deploy também faz rollback."""

import re
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "remote_deploy.sh"


def test_build_da_versao_nova_falhando_chama_o_rollback():
    texto = SCRIPT.read_text(encoding="utf-8")
    trecho = texto.split('log "rebuild do container"', 1)[1]
    # O primeiro `docker compose up` (versão nova) fica num `if ! ...; then rollback`.
    primeiro_up = re.search(r"^.*docker compose up -d --build.*$", trecho, re.MULTILINE)
    assert primeiro_up is not None
    assert primeiro_up.group(0).strip().startswith("if ! sudo docker compose up -d --build")
    bloco = trecho[primeiro_up.end() :].split("fi", 1)[0]
    assert "rollback" in bloco


def test_rollback_e_uma_funcao_reaproveitada():
    texto = SCRIPT.read_text(encoding="utf-8")
    assert re.search(r"^rollback\(\) \{", texto, re.MULTILINE)
    assert texto.count("ROLLBACK para a versão anterior") == 1
