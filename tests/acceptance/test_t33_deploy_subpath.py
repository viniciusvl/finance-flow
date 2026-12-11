"""Aceite da T33: deploy em /finance-flow. Spec: specs/tasks/T33-deploy-agents-subpath.md"""

import re
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.setup_session import SessionInfo

pytestmark = pytest.mark.task("T33")

ROOT = Path(__file__).resolve().parents[2]
CONF = ROOT / "deploy" / "nginx" / "agents.viniciusvl.com.d" / "finance-flow.conf"
ZONES = ROOT / "deploy" / "nginx" / "finance-flow-zones.conf"


@pytest.mark.parametrize(
    "url,esperado",
    [
        ("https://agents.viniciusvl.com/finance-flow", "/finance-flow"),
        ("https://agents.viniciusvl.com/finance-flow/", "/finance-flow"),
        ("https://bot.example.com", ""),
        ("", ""),
    ],
)
def test_base_path(url, esperado):
    assert Settings(_env_file=None, public_base_url=url).base_path == esperado


def test_form_criar_com_prefixo():
    from app.web_login import LoginDeps, build_login_router

    class Sessions:
        def peek(self, token):
            return SessionInfo(token=token, t_id=1, expires_at=9e9)

    async def notify(t_id, texto):
        return None

    deps = LoginDeps(
        states=None,
        oauth=None,
        users=None,
        sessions=Sessions(),
        creator=None,
        notify=notify,
        base_path="/finance-flow",
    )
    app = FastAPI()
    app.include_router(build_login_router(deps))
    html = TestClient(app).get("/planilha/nova", params={"s": "tok"}).text
    assert 'action="/finance-flow/planilha/criar"' in html


def test_login_deps_sem_prefixo_mantem_padrao():
    from app.web_login import LoginDeps

    assert LoginDeps.__dataclass_fields__["base_path"].default == ""


def test_compose_isolado():
    dados = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert dados["name"] == "finance-flow"
    bot = dados["services"]["bot"]
    assert bot["ports"] == ["127.0.0.1:3030:8000"]
    assert str(bot["mem_limit"]).lower() == "256m"
    assert bot["restart"] == "unless-stopped"
    assert "network_mode" not in bot
    for rede in (dados.get("networks") or {}).values():
        assert not (rede or {}).get("external")
    assert "healthcheck" in bot


def _locations(texto):
    return re.findall(r"location\s+(=\s+)?(\S+)\s*\{", texto)


def test_nginx_conf_incluido():
    texto = CONF.read_text(encoding="utf-8")
    assert not re.search(r"location\s+(~|\^~)", texto), "só prefixo ou exato"
    assert "add_header" not in texto
    assert "3020" not in texto
    alvos = {path for _, path in _locations(texto)}
    assert alvos == {
        "/finance-flow",
        "/finance-flow/health",
        "/finance-flow/telegram/webhook",
        "/finance-flow/conectar",
        "/finance-flow/oauth/callback",
        "/finance-flow/planilha/",
        "/finance-flow/",
    }
    assert re.search(r"location\s+=\s+/finance-flow\s*\{\s*return\s+301\s+/finance-flow/;", texto)
    assert re.search(r"location\s+/finance-flow/\s*\{\s*return\s+404;", texto)
    proxies = re.findall(r"proxy_pass\s+(\S+);", texto)
    assert sorted(proxies) == sorted(
        [
            "http://127.0.0.1:3030/health",
            "http://127.0.0.1:3030/telegram/webhook",
            "http://127.0.0.1:3030/conectar",
            "http://127.0.0.1:3030/oauth/callback",
            "http://127.0.0.1:3030/planilha/",
        ]
    )
    assert texto.count("limit_req zone=finance_flow") == 5
    for header in ("Host", "X-Real-IP", "X-Forwarded-For", "X-Forwarded-Proto"):
        assert texto.count(f"proxy_set_header {header} ") == 5
    webhook = re.search(
        r"location\s+=\s+/finance-flow/telegram/webhook\s*\{(.*?)\n\s*\}", texto, re.S
    )
    assert webhook and "limit_except POST" in webhook.group(1)
    assert "client_max_body_size 1m" in webhook.group(1)


def test_nginx_zona_propria():
    texto = ZONES.read_text(encoding="utf-8")
    assert re.search(
        r"limit_req_zone\s+\$binary_remote_addr\s+zone=finance_flow:10m\s+rate=10r/s;", texto
    )


def test_docs_deploy():
    texto = (ROOT / "docs" / "deploy.md").read_text(encoding="utf-8")
    assert "agents.viniciusvl.com/finance-flow" in texto
    for trecho in (
        "/opt/finance-flow",
        "OAUTH_REDIRECT_URI",
        "TOKEN_ENCRYPTION_KEYS",
        "ALLOWED_USER_IDS",
        "nginx -t",
        "set_webhook",
        "docker compose -p finance-flow down",
    ):
        assert trecho in texto
