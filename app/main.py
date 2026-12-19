"""Aplicação FastAPI que recebe o webhook do Telegram.

Rodar: uvicorn --factory app.main:create_app --host 0.0.0.0 --port 8000
Specs: specs/tasks/T08-webhook-app.md e specs/tasks/T26-multiusuario-bot.md
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from app.crypto import TokenCipher
    from app.google_credentials import CredentialProvider
    from app.google_oauth import GoogleOAuthClient
    from app.idempotency import IdempotencyStore
    from app.oauth_state import OAuthStateStore
    from app.setup_session import SetupSessionStore
    from app.sheet_creator import SheetCreator
    from app.sheet_picker import SheetPickerService
    from app.sheet_schema import SheetSchema
    from app.telegram_api import TelegramClient
    from app.user_sheets import UserSheets
    from app.users import UserRepository
    from app.web_login import LoginDeps

WEBHOOK_PATH = "/telegram/webhook"
SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"
MAX_SEEN_UPDATE_IDS = 1000


class UpdateHandler(Protocol):
    async def handle_update(self, update: dict[str, Any]) -> None: ...


@dataclass(frozen=True)
class _Multiusuario:
    """Peças compartilhadas entre o bot e as rotas de login no modo multiusuário."""

    schema: SheetSchema
    cipher: TokenCipher
    states: OAuthStateStore
    users: UserRepository
    sessions: SetupSessionStore
    oauth: GoogleOAuthClient
    credentials: CredentialProvider
    creator: SheetCreator
    user_sheets: UserSheets
    picker: SheetPickerService
    # Chaves de idempotência das ações que criam planilhas (None em fakes antigos).
    idempotency: IdempotencyStore | None = None


def build_service(settings: Settings, multiusuario: _Multiusuario | None = None) -> UpdateHandler:
    """Monta o BotService real: modo multiusuário se ativo, senão modo dono (T08/T26)."""
    if settings.multiusuario_ativo:
        partes = multiusuario if multiusuario is not None else _build_multiusuario(settings)
        return _build_service_multiusuario(settings, partes)
    return _build_service_dono(settings)


def _build_chat_parts(settings: Settings) -> tuple[Any, Any]:
    """Memória da conversa e agente conversacional (T32), se `chat_enabled`."""
    if not settings.chat_enabled:
        return None, None

    from app.chat_agent import ChatAgent
    from app.conversation import ConversationStore
    from app.memory import ConversationMemory, DeepSeekSummarizer

    store = ConversationStore(settings.db_path, ttl_seconds=settings.memory_ttl_seconds)
    store.init()
    summarizer = DeepSeekSummarizer(
        api_key=settings.deepseek_api_key,
        model=settings.deepseek_model,
        base_url=settings.deepseek_base_url,
    )
    memory = ConversationMemory(
        store,
        summarizer,
        keep_recent=settings.memory_keep_recent,
        compact_after=settings.memory_compact_after,
        max_context_chars=settings.memory_max_context_chars,
    )
    chat_agent = ChatAgent(
        api_key=settings.deepseek_api_key,
        model=settings.deepseek_model,
        base_url=settings.deepseek_base_url,
        timezone=settings.timezone,
    )
    return memory, chat_agent


def _build_service_dono(settings: Settings) -> UpdateHandler:
    """Monta o BotService na planilha única de service account. Ver spec T08."""
    from app.bot import BotService
    from app.movimentos import RegistroPendente
    from app.pending_store import PendingStore
    from app.queries import GastosRepository
    from app.read_agent import ReadAgent
    from app.sheet_schema import SheetSchema
    from app.sheets import PagamentoSheetWriter
    from app.telegram_api import TelegramClient

    schema = SheetSchema.load(settings.sheet_schema_path)
    telegram = TelegramClient(settings.telegram_bot_token, prefixo=settings.mensagem_prefixo)
    transcriber, router, extractor = _build_llm_parts(settings, schema)
    writer = PagamentoSheetWriter.from_service_account(
        settings.google_service_account_file, settings.google_sheet_id, schema
    )
    read_agent = ReadAgent(
        api_key=settings.deepseek_api_key,
        repo=GastosRepository(writer.worksheet, schema),
        model=settings.deepseek_model,
        base_url=settings.deepseek_base_url,
        timezone=settings.timezone,
    )
    store = PendingStore(settings.db_path, settings.pending_ttl_seconds, model=RegistroPendente)
    store.init()
    memory, chat_agent = _build_chat_parts(settings)
    return BotService(
        telegram,
        transcriber,
        router,
        extractor,
        read_agent,
        store,
        writer,
        allowed_user_ids=set(settings.allowed_user_ids),
        timezone=settings.timezone,
        memory=memory,
        chat_agent=chat_agent,
    )


def _build_service_multiusuario(settings: Settings, partes: _Multiusuario) -> UpdateHandler:
    """Monta o BotService com uma planilha por pessoa (T26), sem service account."""
    from app.annual_sheet import AnnualSheetCloner
    from app.bot import BotService
    from app.connect import ConnectService
    from app.movimentos import RegistroPendente
    from app.pending_store import PendingStore
    from app.read_agent import ReadAgent
    from app.sheet_recovery import SheetRecovery
    from app.telegram_api import TelegramClient

    telegram = TelegramClient(settings.telegram_bot_token, prefixo=settings.mensagem_prefixo)
    transcriber, router, extractor = _build_llm_parts(settings, partes.schema)
    # Os registros da leitura vêm sempre por parâmetro (`UserSheets.registros`).
    read_agent = ReadAgent(
        api_key=settings.deepseek_api_key,
        repo=None,
        model=settings.deepseek_model,
        base_url=settings.deepseek_base_url,
        timezone=settings.timezone,
    )
    store = PendingStore(settings.db_path, settings.pending_ttl_seconds, model=RegistroPendente)
    store.init()
    idempotency = getattr(partes, "idempotency", None)
    recovery = SheetRecovery(telegram, partes.creator, partes.user_sheets, idempotency)
    connect = ConnectService(
        partes.states, partes.users, partes.user_sheets, settings.public_base_url
    )
    cloner = AnnualSheetCloner(partes.credentials, partes.users, idempotency=idempotency)
    memory, chat_agent = _build_chat_parts(settings)
    return BotService(
        telegram,
        transcriber,
        router,
        extractor,
        read_agent,
        store,
        None,
        allowed_user_ids=set(settings.allowed_user_ids),
        timezone=settings.timezone,
        sheets=partes.user_sheets,
        recovery=recovery,
        connect=connect,
        memory=memory,
        chat_agent=chat_agent,
        users=partes.users,
        creator=partes.creator,
        picker=partes.picker,
        cloner=cloner,
        expiraveis=tuple(
            store for store in (partes.states, partes.sessions, idempotency) if store is not None
        ),
        idempotency=idempotency,
    )


def _build_llm_parts(settings: Settings, schema: SheetSchema) -> tuple[Any, Any, Any]:
    """Transcritor (STT), roteador de intenção (Jev) e extrator, comuns aos dois modos."""
    from app.payment_extractor import PaymentExtractor
    from app.router import DeepSeekIntentFallback, IntentRouter
    from app.stt import WhisperTranscriber

    transcriber = WhisperTranscriber(
        api_key=settings.whisper_api_key,
        model=settings.whisper_model,
        language=settings.whisper_language,
        base_url=settings.whisper_base_url,
    )
    fallback = DeepSeekIntentFallback(
        api_key=settings.deepseek_api_key,
        model=settings.deepseek_model,
        base_url=settings.deepseek_base_url,
    )
    router = IntentRouter(
        api_key=settings.typesafe_api_key,
        model=settings.jev_model,
        base_url=settings.jev_base_url,
        threshold=settings.router_confidence_threshold,
        fallback=fallback,
    )
    extractor = PaymentExtractor(
        api_key=settings.deepseek_api_key,
        schema=schema,
        model=settings.deepseek_model,
        base_url=settings.deepseek_base_url,
        default_currency=settings.default_currency,
        timezone=settings.timezone,
    )
    return transcriber, router, extractor


def _build_multiusuario(settings: Settings) -> _Multiusuario:
    """Monta repositórios, stores e clientes do modo multiusuário no mesmo banco."""
    from app.crypto import TokenCipher
    from app.drive_check import DriveChecker
    from app.google_credentials import CredentialProvider
    from app.google_oauth import GoogleOAuthClient
    from app.idempotency import IdempotencyStore
    from app.oauth_state import OAuthStateStore
    from app.setup_session import SetupSessionStore
    from app.sheet_creator import SheetCreator
    from app.sheet_picker import SheetPickerService
    from app.sheet_schema import SheetSchema
    from app.sheet_template import TemplateSource
    from app.user_sheets import UserSheets
    from app.users import UserRepository

    cipher = TokenCipher(_token_keys(settings.token_encryption_keys))
    schema = SheetSchema.load(settings.sheet_schema_path)
    states = OAuthStateStore(settings.db_path, cipher)
    users = UserRepository(settings.db_path, cipher)
    sessions = SetupSessionStore(settings.db_path)
    idempotency = IdempotencyStore(settings.db_path)
    for store in (states, users, sessions, idempotency):
        store.init()
    oauth = GoogleOAuthClient(
        settings.google_oauth_client_id,
        settings.google_oauth_client_secret,
        settings.oauth_redirect_uri,
    )
    credentials = CredentialProvider(users, oauth)
    user_sheets = UserSheets(credentials, users, schema, drive=DriveChecker())
    picker = SheetPickerService(
        credentials, users, user_sheets, sessions, schema, settings.public_base_url
    )
    return _Multiusuario(
        schema=schema,
        cipher=cipher,
        states=states,
        users=users,
        sessions=sessions,
        oauth=oauth,
        credentials=credentials,
        creator=SheetCreator(
            credentials,
            users,
            schema,
            settings.timezone,
            template=TemplateSource(settings.sheet_template_id)
            if settings.sheet_template_id
            else None,
        ),
        user_sheets=user_sheets,
        picker=picker,
        idempotency=idempotency,
    )


def _token_keys(valor: str) -> list[str]:
    """Chaves Fernet separadas por vírgula, sem espaços nem entradas vazias."""
    return [chave.strip() for chave in valor.split(",") if chave.strip()]


def _build_login_deps(
    partes: _Multiusuario,
    telegram: TelegramClient,
    base_path: str = "",
    settings: Settings | None = None,
) -> LoginDeps:
    """Dependências do router de login com as mesmas instâncias usadas pelo bot."""
    from app.web_login import LoginDeps

    async def notify(t_id: int, texto: str) -> None:
        await telegram.send_message(t_id, texto)

    async def notify_botao(t_id: int, texto: str, teclado: dict | None) -> None:
        await telegram.send_message(t_id, texto, reply_markup=teclado)

    return LoginDeps(
        states=partes.states,
        oauth=partes.oauth,
        users=partes.users,
        sessions=partes.sessions,
        creator=partes.creator,
        notify=notify,
        notify_botao=notify_botao,
        base_path=base_path,
        picker=getattr(partes, "picker", None),
        google_client_id=settings.google_oauth_client_id if settings else "",
        google_api_key=settings.google_api_key if settings else "",
        google_project_number=settings.google_project_number if settings else "",
        idempotency=getattr(partes, "idempotency", None),
    )


def create_app(
    settings: Settings | None = None,
    service: UpdateHandler | None = None,
    login_deps: LoginDeps | None = None,
) -> FastAPI:
    """Cria a aplicação FastAPI do webhook do Telegram. Ver specs T08 e T26."""
    from app.telegram_api import TelegramClient
    from app.web_login import build_login_router

    settings = settings or get_settings()
    if not settings.telegram_webhook_secret:
        raise ValueError("telegram_webhook_secret não configurado")
    logging.basicConfig(level=settings.log_level)
    # httpx/httpcore logam a URL de cada request em INFO, e a URL da API do Telegram
    # contém o token do bot: só avisos e erros dessas libs vão para o log.
    for nome in ("httpx", "httpcore"):
        logging.getLogger(nome).setLevel(logging.WARNING)

    # No modo dono as rotas de login não existem (404).
    multiusuario = _build_multiusuario(settings) if settings.multiusuario_ativo else None
    login_telegram: TelegramClient | None = None
    if multiusuario is not None and login_deps is None:
        login_telegram = TelegramClient(
            settings.telegram_bot_token, prefixo=settings.mensagem_prefixo
        )
        login_deps = _build_login_deps(multiusuario, login_telegram, settings.base_path, settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        handler = service if service is not None else build_service(settings, multiusuario)
        if service is None:
            handler = _com_hub(handler, settings)
        app.state.service = handler
        await _registrar_comandos(handler, settings.multiusuario_ativo)
        lembrete = _iniciar_lembrete(settings, multiusuario, handler)
        try:
            yield
        finally:
            if lembrete is not None:
                lembrete.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await lembrete
            if service is None:
                await _close_handler(handler)
            if login_telegram is not None:
                await login_telegram.aclose()

    app = FastAPI(title="ai-agent-financas", lifespan=lifespan)

    if multiusuario is not None and login_deps is not None:
        app.include_router(build_login_router(login_deps))

    seen_update_ids: set[int] = set()
    recent_update_ids: deque[int] = deque(maxlen=MAX_SEEN_UPDATE_IDS)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post(WEBHOOK_PATH)
    async def telegram_webhook(
        request: Request, background_tasks: BackgroundTasks
    ) -> dict[str, bool]:
        provided = request.headers.get(SECRET_HEADER, "")
        # Comparar bytes: ``compare_digest`` com ``str`` exige ASCII e levantaria
        # ``TypeError`` (500) para um header com caractere não-ASCII controlado
        # pelo chamador. Ver revisão da T08.
        if not secrets.compare_digest(
            provided.encode("utf-8"), settings.telegram_webhook_secret.encode("utf-8")
        ):
            raise HTTPException(status_code=403, detail="forbidden")
        try:
            update = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="invalid json") from exc
        if not isinstance(update, dict):
            raise HTTPException(status_code=400, detail="invalid update")
        update_id = update.get("update_id")
        if isinstance(update_id, int):
            if update_id in seen_update_ids:
                return {"ok": True}
            if len(recent_update_ids) == recent_update_ids.maxlen:
                seen_update_ids.discard(recent_update_ids[0])
            recent_update_ids.append(update_id)
            seen_update_ids.add(update_id)
        background_tasks.add_task(app.state.service.handle_update, update)
        return {"ok": True}

    return app


def _iniciar_lembrete(
    settings: Settings, multiusuario: _Multiusuario | None, handler: Any
) -> asyncio.Task[None] | None:
    """Agendador do lembrete do dia 1 (T42), só no modo multiusuário com idempotência."""
    telegram = getattr(handler, "telegram", None)
    idempotency = getattr(multiusuario, "idempotency", None)
    users = getattr(multiusuario, "users", None)
    if telegram is None or idempotency is None or users is None:
        return None
    from app.lembrete import LembreteEntradas

    lembrete = LembreteEntradas(
        telegram,
        users,
        idempotency,
        timezone=settings.timezone,
        permitidos=settings.allowed_user_ids,
    )
    return asyncio.create_task(lembrete.rodar(), name="lembrete-dia-1")


def _com_hub(handler: Any, settings: Settings) -> Any:
    """Envolve Finanças no hub que encaminha o modo Calendário ao calendar-flow."""
    from app.hub import HubRouter, ModoStore

    modos = ModoStore(settings.db_path)
    modos.init()
    return HubRouter(
        handler,
        modos,
        settings.calendar_hub_url,
        settings.hub_shared_secret,
        permitidos=settings.allowed_user_ids,
    )


async def _registrar_comandos(handler: Any, multiusuario: bool) -> None:
    """Registra o menu ``/`` do Telegram (T35); falha só gera aviso, não derruba o app."""
    telegram = getattr(handler, "telegram", None)
    setter = getattr(telegram, "set_my_commands", None)
    if setter is None:
        return
    from app.onboarding import comandos_do_bot

    try:
        await setter(comandos_do_bot(multiusuario))
    except Exception:  # noqa: BLE001 - o menu é acessório; o bot continua funcionando
        logger.warning("Falha ao registrar os comandos no Telegram")


async def _close_handler(handler: Any) -> None:
    """Fecha as dependências com ``aclose`` (TelegramClient e IntentRouter)."""
    for dependencia in (getattr(handler, "telegram", None), getattr(handler, "router", None)):
        aclose = getattr(dependencia, "aclose", None)
        if aclose is not None:
            await aclose()
    aclose = getattr(handler, "aclose", None)
    if aclose is not None:
        await aclose()
