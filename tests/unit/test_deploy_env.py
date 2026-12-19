"""O deploy gera o .env a partir dos GitHub Secrets: a lista do workflow acompanha o Settings."""

import re
from pathlib import Path

from app.config import Settings

WORKFLOW = Path(".github/workflows/deploy.yml").read_text(encoding="utf-8")


def _campos() -> set[str]:
    return {nome.upper() for nome in Settings.model_fields}


def test_lista_do_workflow_e_igual_aos_campos_do_settings():
    m = re.search(r'APP_ENV_KEYS: "([^"]*)"', WORKFLOW)
    assert m, "APP_ENV_KEYS não encontrado no deploy.yml"
    assert set(m.group(1).split()) == _campos()


def test_cada_variavel_le_o_proprio_secret():
    faltando = [n for n in sorted(_campos()) if f"{n}: ${{{{ secrets.{n} }}}}" not in WORKFLOW]
    assert faltando == []


def test_workflow_nao_usa_tojson_secrets():
    # O GitHub segura o run com `action_required` quando o workflow faz toJSON(secrets).
    assert "toJSON(secrets)" not in WORKFLOW
