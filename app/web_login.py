"""Rotas web do login com Google e da criação da planilha (T23).

Spec: specs/tasks/T23-rotas-login.md
"""

from __future__ import annotations

import html
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated, Protocol

from fastapi import APIRouter, Form, Query, Response
from fastapi.responses import HTMLResponse, RedirectResponse

from app.google_credentials import ReconnectRequired
from app.google_oauth import (
    OAuthError,
    OAuthTemporaryError,
    ScopeMissing,
    TokenResult,
    code_challenge,
)
from app.idempotency import CONCLUIDO, IdempotencyStore, Reserva
from app.messages import (
    BOTAO_PLANILHA,
    MSG_CONEXAO_CANCELADA,
    MSG_CONTA_RECONECTADA,
    MSG_CRIANDO_PLANILHA,
    MSG_JA_CRIANDO,
    MSG_PLANILHA_CONECTADA,
    MSG_PLANILHA_CRIADA,
    MSG_PLANILHA_FALHA_CRIAR,
)
from app.oauth_state import OAuthStateStore
from app.setup_session import SetupSessionStore
from app.sheet_creator import sheet_url
from app.sheet_picker import SheetInvalida, extrair_sheet_id
from app.telegram_api import link_keyboard
from app.users import UserRepository

logger = logging.getLogger(__name__)

# O `code` do Google fica na URL do callback: nada de cache nem de Referer.
_SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
}


class OAuthGateway(Protocol):
    """O que as rotas precisam do cliente OAuth (T22)."""

    def authorization_url(self, state: str, code_challenge: str) -> str: ...

    async def exchange_code(self, code: str, code_verifier: str) -> TokenResult: ...


class SheetCreatorGateway(Protocol):
    """O que as rotas precisam do criador de planilha (T24)."""

    async def ensure_sheet(self, t_id: int) -> tuple[str, bool]: ...


class SheetPickerGateway(Protocol):
    """O que as rotas precisam do Picker (T37)."""

    async def selecionar(self, t_id: int, sheet_id: str) -> str: ...


@dataclass
class LoginDeps:
    """Dependências injetadas nas rotas (fakes nos testes)."""

    states: OAuthStateStore
    oauth: OAuthGateway
    users: UserRepository
    sessions: SetupSessionStore
    creator: SheetCreatorGateway
    notify: Callable[[int, str], Awaitable[None]]
    base_path: str = ""
    # Google Picker (T37): sem picker ou sem API key, a tela avisa que não está configurada.
    picker: SheetPickerGateway | None = None
    google_client_id: str = ""
    google_api_key: str = ""
    google_project_number: str = ""
    # Aviso com botão de link (texto, teclado). Sem ele, o aviso vai só com o texto.
    notify_botao: Callable[[int, str, dict | None], Awaitable[None]] | None = None
    # Chaves de idempotência: o clique repetido em "Criar planilha" não cria outra.
    idempotency: IdempotencyStore | None = None


def _page(titulo: str, corpo: str, status_code: int) -> HTMLResponse:
    """Página HTML simples em pt-BR, com os cabeçalhos de segurança."""
    pagina = f"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(titulo)}</title>
</head>
<body>
<main>
<h1>{html.escape(titulo)}</h1>
{corpo}
</main>
</body>
</html>"""
    return HTMLResponse(pagina, status_code=status_code, headers=_SECURITY_HEADERS)


def _redirect(url: str, status_code: int) -> RedirectResponse:
    """Redirecionamento com os mesmos cabeçalhos de segurança."""
    return RedirectResponse(url, status_code=status_code, headers=_SECURITY_HEADERS)


def _link_expirado() -> HTMLResponse:
    return _page(
        "Link expirado",
        "<p>Este link venceu, já foi usado ou foi substituído por um link mais novo "
        "(só o último link que você pediu funciona).</p>"
        "<p>Envie <code>/conectar_google</code> no Telegram para gerar um novo.</p>",
        400,
    )


def _form_criar(token: str, rotulo: str, base_path: str = "") -> str:
    """Formulário que consome a sessão `token` e cria a planilha."""
    return (
        f'<form method="post" action="{base_path}/planilha/criar">'
        f'<input type="hidden" name="s" value="{html.escape(token)}">'
        f'<button type="submit">{html.escape(rotulo)}</button>'
        "</form>"
    )


def _picker_page(deps: LoginDeps, token: str, erro: str | None = None) -> HTMLResponse:
    """Página com Google Picker para escolher uma planilha existente (T37)."""
    base = deps.base_path
    config = {
        "clientId": deps.google_client_id,
        "apiKey": deps.google_api_key,
        "appId": deps.google_project_number,
        "action": f"{base}/planilha/selecionar",
    }
    aviso = f'<p class="erro">{html.escape(erro)}</p>' if erro else ""
    pagina = f"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Escolher planilha</title>
</head>
<body>
<main>
<h1>Escolha a sua planilha</h1>
<p>Selecione no Google Drive a planilha de gastos que você já usa.</p>
{aviso}
<p><button id="escolher" type="button">Escolher planilha no Google Drive</button></p>
<p id="mensagem"></p>
<form id="form-selecionar" method="post" action="{config["action"]}">
<input type="hidden" name="s" value="{html.escape(token)}">
<input type="hidden" name="sheet_id" value="">
</form>
<p><a href="{base}/planilha/nova?s={html.escape(token)}">Prefiro criar uma planilha nova</a></p>
</main>
<script src="https://apis.google.com/js/api.js"></script>
<script src="https://accounts.google.com/gsi/client"></script>
<script>
const CONFIG = {json.dumps(config)};
function iniciarPicker() {{
  gapi.load('picker', {{callback: function () {{
    document.getElementById('escolher').addEventListener('click', pedirToken);
  }}}});
}}
function pedirToken() {{
  document.getElementById('mensagem').textContent = 'Abrindo o Google…';
  const cliente = google.accounts.oauth2.initTokenClient({{
    client_id: CONFIG.clientId,
    scope: 'https://www.googleapis.com/auth/drive.file',
    callback: function (resposta) {{
      if (!resposta || !resposta.access_token) {{
        document.getElementById('mensagem').textContent = 'Não consegui autorizar o Google.';
        return;
      }}
      abrirPicker(resposta.access_token);
    }}
  }});
  cliente.requestAccessToken();
}}
function abrirPicker(token) {{
  document.getElementById('mensagem').textContent = '';
  const view = new google.picker.DocsView(google.picker.ViewId.SPREADSHEETS);
  const builder = new google.picker.PickerBuilder()
    .addView(view)
    .setOAuthToken(token)
    .setDeveloperKey(CONFIG.apiKey)
    .setCallback(escolhida);
  if (CONFIG.appId) builder.setAppId(CONFIG.appId);
  builder.build().setVisible(true);
}}
function escolhida(dados) {{
  if (!dados || dados.action !== google.picker.Action.PICKED) return;
  const doc = dados.docs[0];
  const form = document.getElementById('form-selecionar');
  form.sheet_id.value = doc.id;
  form.submit();
}}
iniciarPicker();
</script>
</body>
</html>"""
    return HTMLResponse(pagina, status_code=200, headers=_SECURITY_HEADERS)


def build_login_router(deps: LoginDeps) -> APIRouter:
    """Monta o router com as rotas de login e criação da planilha."""
    router = APIRouter()

    async def _avisar(t_id: int, texto: str, link: str | None = None) -> None:
        """Avisa no Telegram (com botão para `link`); falha no envio não derruba a página."""
        try:
            if link is not None and deps.notify_botao is not None:
                await deps.notify_botao(t_id, texto, link_keyboard(BOTAO_PLANILHA, link))
            else:
                await deps.notify(t_id, texto)
        except Exception:
            # Sem o texto da mensagem nem a URL do Telegram no log.
            logger.warning("Falha ao avisar no Telegram")

    @router.get("/conectar")
    def conectar(t: Annotated[str | None, Query()] = None) -> Response:
        """Leva a pessoa ao consentimento do Google."""
        info = deps.states.peek(t) if t else None
        if info is None:
            return _link_expirado()
        url = deps.oauth.authorization_url(info.state, code_challenge(info.code_verifier))
        return _redirect(url, 302)

    @router.get("/oauth/callback")
    async def oauth_callback(
        state: Annotated[str | None, Query()] = None,
        code: Annotated[str | None, Query()] = None,
        error: Annotated[str | None, Query()] = None,
    ) -> Response:
        """Volta do Google: troca o código, grava os tokens e segue para a planilha."""
        info = deps.states.consume(state) if state else None

        if error is not None:
            if info is not None:
                await _avisar(info.t_id, MSG_CONEXAO_CANCELADA)
            return _page(
                "Conexão cancelada",
                "<p>Você cancelou a conexão com o Google.</p>"
                "<p>Envie <code>/conectar_google</code> no Telegram quando quiser tentar "
                "de novo.</p>",
                200,
            )

        if info is None or not code:
            return _link_expirado()

        try:
            resultado = await deps.oauth.exchange_code(code, info.code_verifier)
        except ScopeMissing:
            logger.warning("Login sem a permissão de arquivos do Drive")
            return _page(
                "Permissão necessária",
                "<p>Para criar a planilha, é preciso dar permissão de acesso aos arquivos "
                "do seu Google Drive.</p>"
                "<p>Envie <code>/conectar_google</code> e aceite essa permissão.</p>",
                400,
            )
        except OAuthTemporaryError:
            logger.warning("Google indisponível durante o login")
            return _page(
                "Tente novamente",
                "<p>O Google está indisponível agora.</p>"
                "<p>Tente novamente em instantes enviando <code>/conectar_google</code>.</p>",
                503,
            )
        except OAuthError:
            logger.warning("Falha ao concluir o login com o Google")
            return _page(
                "Não foi possível concluir o login",
                "<p>Não foi possível concluir o login com o Google.</p>"
                "<p>Envie <code>/conectar_google</code> para tentar de novo.</p>",
                400,
            )

        if resultado.refresh_token is None:
            logger.warning("Google não devolveu refresh token")
            return _page(
                "Não foi possível concluir o login",
                "<p>Não foi possível concluir o login com o Google.</p>"
                "<p>Envie <code>/conectar_google</code> para tentar de novo.</p>",
                400,
            )

        deps.users.upsert_user(info.t_id, email=resultado.email)
        deps.users.save_tokens(
            info.t_id,
            resultado.refresh_token,
            access_token=resultado.access_token,
            expires_at=resultado.expires_at,
        )

        if deps.users.get_sheet(info.t_id) is None:
            token = deps.sessions.create(info.t_id)
            return _redirect(f"{deps.base_path}/planilha/nova?s={token}", 303)

        await _avisar(info.t_id, MSG_CONTA_RECONECTADA)
        return _page(
            "Conta reconectada",
            "<p>Sua conta Google foi reconectada.</p>"
            "<p>Sua planilha continua a mesma; pode seguir mandando seus gastos.</p>",
            200,
        )

    @router.get("/planilha/nova")
    def planilha_nova(s: Annotated[str | None, Query()] = None) -> Response:
        """Tela que oferece criar a planilha no Drive da pessoa."""
        info = deps.sessions.peek(s) if s else None
        if info is None:
            return _link_expirado()
        return _page(
            "Criar sua planilha",
            "<p>Vamos criar a planilha <b>Controle de gastos</b> no seu Google Drive.</p>"
            + _form_criar(info.token, "Criar planilha", deps.base_path)
            + "<p>Já tem uma planilha? "
            f'<a href="{deps.base_path}/planilha/escolher?s={html.escape(info.token)}">'
            "Usar uma planilha existente</a></p>",
            200,
        )

    @router.get("/planilha/escolher")
    def planilha_escolher(s: Annotated[str | None, Query()] = None) -> Response:
        """Tela do Google Picker para escolher uma planilha existente (T37)."""
        info = deps.sessions.peek(s) if s else None
        if info is None:
            return _link_expirado()
        if deps.picker is None or not deps.google_client_id or not deps.google_api_key:
            return _page(
                "Picker indisponível",
                "<p>O bot ainda não está configurado para escolher planilhas existentes.</p>"
                "<p>Envie <code>/criar_planilha</code> no Telegram para criar uma nova.</p>",
                503,
            )
        return _picker_page(deps, info.token)

    @router.post("/planilha/selecionar")
    async def planilha_selecionar(
        s: Annotated[str | None, Form()] = None,
        sheet_id: Annotated[str | None, Form()] = None,
    ) -> Response:
        """Valida a planilha escolhida no Picker e grava o vínculo da pessoa."""
        info = deps.sessions.consume(s) if s else None
        if info is None:
            return _link_expirado()
        if deps.picker is None:
            return _page("Picker indisponível", "<p>Tente novamente mais tarde.</p>", 503)
        try:
            await deps.picker.selecionar(info.t_id, sheet_id)
        except SheetInvalida:
            logger.warning("Planilha escolhida no Picker não é suportada")
            novo = deps.sessions.create(info.t_id)
            return _page(
                "Planilha não suportada",
                "<p>Não consegui usar a planilha escolhida.</p>"
                "<p>Ela precisa ser o modelo anual (abas Jan…Dez) ou o modelo antigo "
                "(aba Gastos).</p>"
                f'<p><a href="{deps.base_path}/planilha/escolher?s={novo}">'
                "Escolher outra planilha</a></p>",
                400,
            )
        except ReconnectRequired:
            logger.warning("Sem acesso ao Google ao conectar a planilha escolhida")
            return _page(
                "Precisa conectar de novo",
                "<p>O Google não autorizou mais o acesso.</p>"
                "<p>Envie <code>/conectar_google</code> no Telegram para conectar a conta "
                "de novo e depois escolha a planilha outra vez.</p>",
                400,
            )
        except OAuthError:
            # Falha temporária ao renovar o token: nova sessão para tentar de novo.
            logger.warning("Google indisponível ao conectar a planilha escolhida")
            novo = deps.sessions.create(info.t_id)
            return _page(
                "Tente de novo",
                "<p>O Google está indisponível agora e não consegui conectar a planilha.</p>"
                f'<p><a href="{deps.base_path}/planilha/escolher?s={novo}">'
                "Tentar de novo</a></p>",
                503,
            )
        identificador = extrair_sheet_id(sheet_id) or ""
        link = sheet_url(identificador)
        await _avisar(info.t_id, MSG_PLANILHA_CONECTADA.format(url=link), link)
        return _page(
            "Planilha conectada",
            "<p>Sua planilha foi conectada.</p>"
            "<p>Agora você já pode mandar seus gastos no Telegram.</p>",
            200,
        )

    @router.post("/planilha/criar")
    async def planilha_criar(s: Annotated[str | None, Form()] = None) -> Response:
        """Consome a sessão, cria a planilha e avisa a pessoa no Telegram.

        Com chave de idempotência (`web:{token}`), o segundo clique no mesmo formulário não
        cria outra planilha: vê "já estou criando" ou a página de pronto com o link.
        """
        chave = f"web:{s}" if s else None
        if deps.idempotency is not None and chave is not None:
            # Tudo síncrono até reservar: outro clique não passa no meio.
            previa = deps.sessions.peek(s)
            if previa is None:
                anterior = deps.idempotency.consultar(chave)
                return _link_expirado() if anterior is None else _repetido(anterior)
            reserva = deps.idempotency.reservar(chave, previa.t_id)
            if not reserva.dono:
                return _repetido(reserva)
        info = deps.sessions.consume(s) if s else None
        if info is None:
            if deps.idempotency is not None and chave is not None:
                deps.idempotency.liberar(chave)
            return _link_expirado()
        try:
            sheet_id = await _criar(info.t_id)
        except BaseException:
            if deps.idempotency is not None and chave is not None:
                deps.idempotency.liberar(chave)
            raise
        if isinstance(sheet_id, Response):
            if deps.idempotency is not None and chave is not None:
                deps.idempotency.liberar(chave)
            return sheet_id
        if deps.idempotency is not None and chave is not None:
            deps.idempotency.concluir(chave, sheet_id)
        url = sheet_url(sheet_id)
        await _avisar(info.t_id, MSG_PLANILHA_CRIADA.format(url=url), url)
        return _pronto(url)

    def _repetido(reserva: Reserva) -> Response:
        """Resposta ao clique repetido: ainda criando, ou pronto (com o link)."""
        if reserva.estado == CONCLUIDO and reserva.resultado:
            return _pronto(sheet_url(reserva.resultado))
        return _page(
            "Criando a sua planilha",
            f"<p>{html.escape(MSG_JA_CRIANDO)}</p>"
            "<p>Aguarde a mensagem no Telegram com o link da planilha.</p>",
            202,
        )

    def _pronto(url: str) -> Response:
        return _page(
            "Pronto!",
            "<p>Sua planilha foi criada no seu Google Drive.</p>"
            f'<p><a href="{html.escape(url)}">{html.escape(url)}</a></p>'
            "<p>Agora já pode mandar seus gastos aqui no Telegram.</p>",
            200,
        )

    async def _criar(t_id: int) -> str | Response:
        """Cria a planilha; falhas viram a página de erro (devolvida no lugar do id)."""
        if deps.users.get_sheet(t_id) is None:
            await _avisar(t_id, MSG_CRIANDO_PLANILHA)
        try:
            sheet_id, _criada = await deps.creator.ensure_sheet(t_id)
        except ReconnectRequired:
            return _page(
                "Precisa conectar de novo",
                "<p>O Google não autorizou mais o acesso.</p>"
                "<p>Envie <code>/conectar_google</code> no Telegram para conectar a conta "
                "de novo e depois abra o link que eu enviar.</p>",
                400,
            )
        except Exception:  # noqa: BLE001 - toda falha avisa a pessoa e oferece nova tentativa
            logger.exception("Falha ao criar a planilha")
            await _avisar(t_id, MSG_PLANILHA_FALHA_CRIAR)
            novo = deps.sessions.create(t_id)
            return _page(
                "Tente de novo",
                "<p>Não consegui criar a planilha agora.</p>"
                "<p>Tente novamente em instantes:</p>"
                + _form_criar(novo, "Tentar de novo", deps.base_path),
                503,
            )
        return sheet_id

    return router
