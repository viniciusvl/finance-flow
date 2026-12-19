"""Orquestração do fluxo do bot (v2): mensagem → (STT) → roteador (Jev) →
escrita/entrada/investimento (extração → confirmação → planilha → resumo) | leitura
(consulta) | outro.

Specs: specs/tasks/T16-bot-flow-v2.md e specs/tasks/T42-entradas-investimentos-saldo.md
"""

import asyncio
import html
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from app import sheet_recovery
from app.annual_sheet import PlanilhaEmCriacao
from app.chat_agent import ChatError
from app.domain import _normalize_key
from app.extractor import ExtractionError
from app.google_credentials import ReconnectRequired
from app.idempotency import CONCLUIDO, EXECUTADO, executar_uma_vez
from app.memory import Context
from app.messages import (
    BOTAO_CONECTAR,
    BOTAO_ESCOLHER,
    BOTAO_PLANILHA,
    LINHA_ENTRADA,
    LINHA_INVESTIMENTO_NOVO,
    LINHA_INVESTIMENTO_SOMA,
    MSG_CALLBACK_CANCELLED,
    MSG_CALLBACK_CONFIRME_ANO,
    MSG_CALLBACK_CRIANDO,
    MSG_CALLBACK_DATA_OUTRO_ANO,
    MSG_CALLBACK_NAO_GRAVADO,
    MSG_CALLBACK_SAVED,
    MSG_CANCELLED,
    MSG_CHAT_FALHOU,
    MSG_CONECTAR,
    MSG_CONFIRME_REGISTRO,
    MSG_CORRECAO_CANCELADA,
    MSG_CORRECAO_FALHOU,
    MSG_CORRECAO_NAO_ENTENDI,
    MSG_CORRECAO_REGISTRO,
    MSG_CRIANDO_PLANILHA,
    MSG_CRIAR_PLANILHA_ANO,
    MSG_CRIAR_PLANILHA_FALHA,
    MSG_DATA_OUTRO_ANO,
    MSG_DESCONECTADO,
    MSG_ENTRADA_REGISTRADA,
    MSG_ENTRADAS_CHEIO,
    MSG_ERRO_INESPERADO,
    MSG_ESCOLHER_PLANILHA,
    MSG_EXPIRED,
    MSG_EXTRACTION_FAILED,
    MSG_HELP,
    MSG_INVESTIMENTO_REGISTRADO,
    MSG_INVESTIMENTOS_CHEIO,
    MSG_JA_CRIANDO,
    MSG_LEITURA_FAILED,
    MSG_NAO_CONECTADO,
    MSG_NAO_E_REGISTRO,
    MSG_NOT_EXPENSE,
    MSG_NOT_OWNER,
    MSG_NOVA_CONVERSA,
    MSG_ONBOARDING,
    MSG_ONBOARDING_SEM_PLANILHA,
    MSG_OUTRO,
    MSG_PARCELAS_OUTRO_ANO,
    MSG_PARCELAS_OUTRO_ANO_GRAVADAS,
    MSG_PLANILHA_ANO_EXISTENTE,
    MSG_PLANILHA_ANO_FALHA,
    MSG_PLANILHA_ANO_JA_EXISTE,
    MSG_PLANILHA_CRIADA,
    MSG_PLANILHA_FORMATO,
    MSG_PLANILHA_PRINCIPAL_ANO,
    MSG_PRECISA_CONECTAR,
    MSG_PRECISA_MODELO,
    MSG_RECONECTAR,
    MSG_REGISTRO_NAO_GRAVADO,
    MSG_REGISTRO_OUTRO_ANO,
    MSG_RESUMO_MES,
    MSG_ROUTER_FAILED,
    MSG_SAVE_FAILED,
    MSG_SAVED_HEADER,
    MSG_SUA_PLANILHA,
    MSG_TRANSCRIPTION,
    MSG_TRANSCRIPTION_FAILED,
    MSG_TROCAR_PLANILHA,
    MSG_UNAUTHORIZED,
    MSG_VALOR_NAO_INSERIDO,
)
from app.movimentos import Entrada, Investimento
from app.payment import MetodoPagamento, Pagamento
from app.queries import ReadError, format_valor
from app.router import Intencao, RouterError
from app.sheet_creator import sheet_url
from app.sheets import SheetsError
from app.telegram_api import confirmation_keyboard, link_keyboard, proximo_ano_keyboard
from app.template_anual import (
    LAYOUT_ANUAL,
    MESES,
    AreaCheia,
    DataOutroAno,
    ParcelasOutroAno,
    RegistroRecusado,
    ResultadoInvestimento,
    ResumoMes,
    dividir_parcelas,
    escolher_local,
)
from app.user_sheets import (
    LayoutNaoSuportado,
    ModeloAnualNecessario,
    SheetMissing,
    SheetNotCreated,
)

logger = logging.getLogger(__name__)

# Comandos aceitos no modo dono (o sufixo ``@NomeDoBot`` é ignorado).
_COMANDOS = frozenset({"/start", "/help"})

# Apelidos aceitos no modo multiusuário (T35/T40): nomes antigos e variantes com hífen.
_APELIDOS = {
    "/conectar-google": "/conectar_google",
    "/google": "/conectar_google",
    "/conectar": "/conectar_google",
    "/criar-planilha": "/criar_planilha",
    "/usar-planilha": "/usar_planilha",
    "/trocar-planilha": "/trocar_planilha",
}

# Respostas curtas aceitas enquanto um gasto espera confirmação (T38).
_CANCELAR = frozenset(
    _normalize_key(t)
    for t in ("cancela", "cancelar", "cancele", "deixa", "deixa pra lá", "desisto", "esquece")
)
_CONFIRMAR = frozenset(
    _normalize_key(t)
    for t in (
        "sim",
        "isso",
        "isso mesmo",
        "certo",
        "correto",
        "perfeito",
        "ok",
        "okay",
        "confirmo",
        "aprovado",
        "aprovo",
        "pode salvar",
        "pode gravar",
        "está certo",
        "tudo certo",
    )
)

# Por quanto tempo um id confirmado é lembrado (evita "expirou" no toque duplo).
CONFIRMADOS_TTL = timedelta(minutes=10)

# Janela da correção por texto (T38): só um pendente criado há até 10 minutos recebe a
# próxima mensagem como correção. Depois disso, a mensagem segue o fluxo normal (gasto novo,
# consulta...) e o pendente antigo continua valendo pelos botões até expirar.
JANELA_CORRECAO = timedelta(minutes=10)

METODO_LABEL: dict[MetodoPagamento, str] = {
    MetodoPagamento.DINHEIRO: "dinheiro",
    MetodoPagamento.DEBITO: "débito",
    MetodoPagamento.CREDITO_A_VISTA: "crédito à vista",
    MetodoPagamento.CREDITO_PARCELADO: "crédito parcelado",
    MetodoPagamento.PIX: "Pix",
    MetodoPagamento.BOLETO: "boleto",
    MetodoPagamento.TRANSFERENCIA: "transferência",
    MetodoPagamento.OUTRO: "outro",
}


def _format_pagamento(pagamento: Pagamento) -> str:
    """Linha de forma de pagamento, detalhando parcelas quando aplicável."""
    label = METODO_LABEL[pagamento.metodo_pagamento]
    n = pagamento.quant_parcelas
    if pagamento.metodo_pagamento is MetodoPagamento.CREDITO_PARCELADO and n >= 2:
        parcela = format_valor(pagamento.moeda, pagamento.valor_parcela)
        primeira = pagamento.valor_primeira_parcela
        if primeira != pagamento.valor_parcela:
            primeira_txt = format_valor(pagamento.moeda, primeira)
            return f"{label} em {n}x (1ª de {primeira_txt} + {n - 1}x de {parcela})"
        return f"{label} em {n}x de {parcela}"
    return label


def _format_data(pagamento: Pagamento) -> str:
    """Data (`dd/mm/aaaa`) com hora (`HH:MM`) quando informada."""
    texto = pagamento.data.strftime("%d/%m/%Y")
    if pagamento.hora is not None:
        texto += pagamento.hora.strftime(" %H:%M")
    return texto


def format_confirmacao(pagamento: Pagamento) -> str:
    """Mensagem (HTML) pedindo confirmação do pagamento. Ver spec T16."""
    linhas = [
        "📝 <b>Confirme o pagamento:</b>",
        f"• Valor: {format_valor(pagamento.moeda, pagamento.valor_compra)}",
        f"• Pagamento: {_format_pagamento(pagamento)}",
        f"• Categoria: {pagamento.categoria.value}",
        f"• Descrição: {html.escape(pagamento.descricao)}",
        f"• Data: {_format_data(pagamento)}",
    ]
    return "\n".join(linhas)


def format_registrado(pagamento: Pagamento) -> str:
    """Mensagem (HTML) após gravar o pagamento. Ver spec T16."""
    linhas = format_confirmacao(pagamento).split("\n")
    return "\n".join([MSG_SAVED_HEADER, *linhas[1:]])


def _brl(valor: Any) -> str:
    return format_valor("BRL", valor)


def _linha_entrada(entrada: Entrada) -> str:
    """ "💰 Entrada: Salário · R$ 5.000,00 · 05/01/2027" (descrição escapada para o HTML)."""
    return LINHA_ENTRADA.format(
        descricao=html.escape(entrada.descricao, quote=False),
        valor=_brl(entrada.valor),
        data=entrada.data.strftime("%d/%m/%Y"),
    )


def _linha_investimento(local: str, valor: Any, anterior: Any) -> str:
    """Linha do investimento: soma no local existente ou local novo (`anterior is None`)."""
    nome = html.escape(local, quote=False)
    if anterior is None:
        return LINHA_INVESTIMENTO_NOVO.format(local=nome, valor=_brl(valor))
    return LINHA_INVESTIMENTO_SOMA.format(
        local=nome, valor=_brl(valor), anterior=_brl(anterior), total=_brl(anterior + valor)
    )


def format_confirmacao_registro(registro: Any) -> str:
    """Prévia (HTML) de qualquer registro pendente: gasto, entrada ou investimento."""
    if isinstance(registro, Entrada):
        return f"{MSG_CONFIRME_REGISTRO}\n{_linha_entrada(registro)}"
    if isinstance(registro, Investimento):
        linha = _linha_investimento(registro.local, registro.valor, registro.valor_anterior)
        return f"{MSG_CONFIRME_REGISTRO}\n{linha}"
    return format_confirmacao(registro)


def format_registro_gravado(registro: Any, resultado: Any = None) -> str:
    """Mensagem (HTML) depois de gravar o registro, sem o resumo.

    Para o investimento, usa o que a gravação devolveu (soma feita com o valor lido da
    planilha naquele momento); sem resultado (já estava gravado), usa a prévia.
    """
    if isinstance(registro, Entrada):
        return f"{MSG_ENTRADA_REGISTRADA}\n{_linha_entrada(registro)}"
    if isinstance(registro, Investimento):
        if isinstance(resultado, ResultadoInvestimento):
            anterior = None if resultado.novo else resultado.anterior
            linha = _linha_investimento(resultado.local, resultado.valor, anterior)
        else:
            linha = _linha_investimento(registro.local, registro.valor, registro.valor_anterior)
        return f"{MSG_INVESTIMENTO_REGISTRADO}\n{linha}"
    return format_registrado(registro)


def format_resumo(resumo: ResumoMes) -> str:
    """Resumo do mês e total investido no ano (valores lidos da planilha)."""
    return MSG_RESUMO_MES.format(
        mes=MESES[resumo.mes],
        entradas=_brl(resumo.entradas),
        saidas=_brl(resumo.saidas),
        investido=_brl(resumo.investido),
        saldo=_brl(resumo.saldo),
        quando=f"em {resumo.ano}" if resumo.ano is not None else "no ano",
        total_ano=_brl(resumo.total_investido_ano),
    )


def mensagem_recusa(exc: Exception) -> str:
    """Texto para um registro que a planilha recusou (nada foi gravado)."""
    if isinstance(exc, AreaCheia):
        mes = MESES.get(exc.mes, str(exc.mes))
        if exc.area == "investimentos":
            locais = ", ".join(html.escape(nome, quote=False) for nome in exc.locais)
            local = html.escape(exc.local or "o local novo", quote=False)
            return MSG_INVESTIMENTOS_CHEIO.format(mes=mes, locais=locais, local=local)
        return MSG_ENTRADAS_CHEIO.format(mes=mes)
    if isinstance(exc, DataOutroAno):
        return MSG_REGISTRO_OUTRO_ANO.format(ano=exc.ano, ano_atual=exc.ano_atual)
    if isinstance(exc, ModeloAnualNecessario):
        return MSG_PRECISA_MODELO
    return MSG_REGISTRO_NAO_GRAVADO


def _is_command(text: str) -> bool:
    """True quando o texto é `/start` ou `/help` (aceitando `@NomeDoBot`)."""
    partes = text.strip().split()
    if not partes:
        return False
    return partes[0].split("@", 1)[0] in _COMANDOS


def _comando(text: str) -> str | None:
    """Comando normalizado (`/nome`, minúsculo, sem `@Bot` nem argumentos).

    Devolve `None` quando o texto não começa com uma barra.
    """
    partes = text.strip().split()
    if not partes or not partes[0].startswith("/"):
        return None
    return partes[0].split("@", 1)[0].lower()


class _ChatLock:
    """Lock de um chat e quantas tarefas o estão usando (para limpar o dict ao esvaziar)."""

    __slots__ = ("lock", "usos")

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.usos = 0


class BotService:
    def __init__(
        self,
        telegram: Any,
        transcriber: Any,
        router: Any,
        extractor: Any,
        read_agent: Any,
        store: Any,
        writer: Any,
        allowed_user_ids: set[int],
        timezone: str = "America/Sao_Paulo",
        clock: Callable[[], datetime] | None = None,
        *,
        sheets: Any = None,
        recovery: Any = None,
        connect: Any = None,
        memory: Any = None,
        chat_agent: Any = None,
        users: Any = None,
        creator: Any = None,
        picker: Any = None,
        cloner: Any = None,
        expiraveis: Sequence[Any] = (),
        idempotency: Any = None,
    ) -> None:
        self.telegram = telegram
        self.transcriber = transcriber
        self.router = router
        self.extractor = extractor
        self.read_agent = read_agent
        self.store = store
        self.writer = writer
        self.allowed_user_ids = set(allowed_user_ids)
        self.timezone = timezone
        self.clock = clock if clock is not None else (lambda: datetime.now(ZoneInfo(timezone)))
        # Modo multiusuário (T26): planilha por usuário, recuperação e conexão Google.
        # Com `sheets is None`, o comportamento é o do modo dono (planilha única).
        self.sheets = sheets
        self.recovery = recovery
        self.connect = connect
        # Onboarding (T35): conta Google e planilha de cada pessoa. Sem os dois, o gate
        # de "usuário sem conta/planilha" fica desligado (modo dono e fakes antigos).
        self.users = users
        self.creator = creator
        self.picker = picker
        self.cloner = cloner
        # Agente conversacional (T32): sem `memory`/`chat_agent`, comportamento da T26.
        self.memory = memory
        self.chat_agent = chat_agent
        # Stores com `purge_expired()` (states de OAuth, sessões de setup...): limpos junto
        # com as conversas, no máximo 1x por hora.
        self.expiraveis = tuple(expiraveis)
        # Chaves de idempotência das ações que criam planilhas (toque/comando repetido).
        self.idempotency = idempotency
        # Ids confirmados com sucesso e o instante da confirmação (toque duplo).
        self._confirmados: dict[str, datetime] = {}
        # Instante da última limpeza das conversas expiradas (no máximo 1x por hora).
        self._ultimo_purge: datetime | None = None
        # Um lock por chat: dois updates do mesmo chat não intercalam memória e respostas.
        self._chat_locks: dict[int, _ChatLock] = {}

    async def handle_update(self, update: dict[str, Any]) -> None:
        """Processa um Update do Telegram. Nunca propaga exceções."""
        try:
            self._purgar_memoria()
            await self._dispatch(update)
        except Exception:  # noqa: BLE001 - qualquer falha vira log; o bot nunca derruba
            logger.exception("Erro ao processar update")
            await self._avisar_erro(update)

    async def _avisar_erro(self, update: dict[str, Any]) -> None:
        """Falha inesperada: a pessoa sempre recebe uma resposta (T41), nunca silêncio."""
        callback = update.get("callback_query") or {}
        message = update.get("message") or callback.get("message") or {}
        chat_id = (message.get("chat") or {}).get("id")
        if chat_id is None:
            return
        if callback.get("id"):
            # Tentativas separadas: o callback pode já ter sido respondido (ou expirado) e,
            # mesmo assim, a mensagem de erro precisa chegar.
            try:
                await self.telegram.answer_callback_query(callback["id"], MSG_ERRO_INESPERADO)
            except Exception:  # noqa: BLE001 - segue para a mensagem no chat
                logger.warning("Falha ao responder o callback com o aviso de erro")
        try:
            await self.telegram.send_message(chat_id, MSG_ERRO_INESPERADO)
        except Exception:  # noqa: BLE001 - se nem o aviso sair, fica só o log
            logger.exception("Falha ao avisar o erro no Telegram")

    async def _dispatch(self, update: dict[str, Any]) -> None:
        """Roteia o update: callbacks ou mensagens (texto/voz) autorizadas."""
        callback = update.get("callback_query")
        if callback:
            await self._handle_callback(callback)
            return
        message = update.get("message")
        if not message:
            return
        user_id = (message.get("from") or {}).get("id")
        chat_id = (message.get("chat") or {}).get("id")
        if user_id not in self.allowed_user_ids:
            await self.telegram.send_message(chat_id, MSG_UNAUTHORIZED.format(user_id=user_id))
            return

        async with self._serializar_chat(chat_id):
            await self._processar_mensagem(chat_id, user_id, message)

    @asynccontextmanager
    async def _serializar_chat(self, chat_id: int) -> AsyncIterator[None]:
        """Serializa o processamento de mensagens do mesmo chat (texto e voz)."""
        entrada = self._chat_locks.get(chat_id)
        if entrada is None:
            entrada = self._chat_locks[chat_id] = _ChatLock()
        entrada.usos += 1
        try:
            async with entrada.lock:
                yield
        finally:
            entrada.usos -= 1
            if entrada.usos <= 0 and self._chat_locks.get(chat_id) is entrada:
                del self._chat_locks[chat_id]

    async def _processar_mensagem(
        self, chat_id: int, user_id: int, message: dict[str, Any]
    ) -> None:
        """Trata comandos, barra quem não tem conta/planilha e roteia o texto."""
        text = message.get("text")
        if text is not None:
            comando = _comando(text)
            if comando == "/novo" and self.memory is not None:
                await self._handle_novo(chat_id)
                return
            if self.sheets is not None and comando is not None:
                await self._handle_command(chat_id, user_id, comando)
                return
        # Antes de transcrever ou rotear: sem conta Google/planilha, explica o onboarding
        # e não gasta LLM à toa (T35).
        aviso = await self._aviso_onboarding(user_id)
        if aviso is not None:
            await self.telegram.send_message(chat_id, aviso)
            return
        text = await self._resolve_text(chat_id, message)
        if text is None:
            return
        if self.sheets is None and _is_command(text):
            await self.telegram.send_message(chat_id, MSG_HELP)
            return
        rota = None
        if not _is_command(text):
            pendente = self._pendente_do_chat(chat_id, user_id, recente=True)
            if pendente is not None:
                rota = await self._rota_com_pendente(text)
                if self._e_correcao(pendente, rota):
                    await self._tratar_correcao(
                        chat_id, user_id, text, pendente, self._recebido_em(message), message
                    )
                    return
        await self._process_text(chat_id, user_id, text, self._recebido_em(message), rota)

    @staticmethod
    def _e_correcao(pendente: Any, rota: Any) -> bool:
        """A mensagem mexe no pendente (confirma/cancela/corrige) ou segue o fluxo normal?

        Sem rota ("sim", "cancela" ou falha do roteador): mexe no pendente. Com um gasto
        pendente, uma pergunta, uma entrada ou um investimento seguem o fluxo normal (T38/T42);
        o resto é correção. Com uma entrada/investimento pendente, só "outro" fica com o
        pendente (a correção por texto é só do gasto).
        """
        if rota is None:
            return True
        if isinstance(pendente.expense, (Entrada, Investimento)):
            return rota.intencao is Intencao.OUTRO
        return rota.intencao not in (Intencao.LEITURA, Intencao.ENTRADA, Intencao.INVESTIMENTO)

    async def _rota_com_pendente(self, text: str) -> Any:
        """Rota da mensagem enquanto há um pendente recente; `None` = tratar como correção.

        "sim"/"cancela" nem passam pelo roteador. Uma pergunta (leitura) segue o fluxo normal
        sem mexer no pendente; o resto (inclusive falha do roteador) é correção (T38).
        """
        chave = _normalize_key(text)
        if chave in _CANCELAR or chave in _CONFIRMAR:
            return None
        try:
            return await self.router.route(text)
        except RouterError:
            logger.warning("Falha ao rotear a mensagem com gasto pendente; tratando como correção")
            return None

    async def _aviso_onboarding(self, user_id: int) -> str | None:
        """Mensagem de onboarding (T35), ou `None` quando a pessoa já pode usar o bot.

        Sem usuários/planilhas (modo dono ou fakes antigos), o gate fica desligado.
        """
        if self.sheets is None or self.users is None:
            return None
        tokens = await asyncio.to_thread(self.users.get_tokens, user_id)
        if tokens is None:
            return MSG_ONBOARDING
        sheet_id = await asyncio.to_thread(self.users.get_sheet, user_id)
        if sheet_id is None:
            return MSG_ONBOARDING_SEM_PLANILHA
        return None

    async def _handle_novo(self, chat_id: int) -> None:
        """`/novo`: esquece a conversa e descarta um gasto pendente (se houver)."""
        try:
            self.memory.reset(chat_id)
        except Exception:  # noqa: BLE001 - a memória é best effort
            logger.warning("Falha ao apagar a conversa do chat %s", chat_id)
        pendente = self._pendente_do_chat(chat_id, None)
        if pendente is not None:
            self.store.delete(pendente.id)
        await self.telegram.send_message(chat_id, MSG_NOVA_CONVERSA)

    def _pendente_do_chat(self, chat_id: int, user_id: int | None, recente: bool = False) -> Any:
        """Pendente mais recente do chat (do mesmo usuário, quando informado).

        Com `recente=True`, só vale o pendente criado dentro de `JANELA_CORRECAO` (stores sem
        `recent_for_chat` caem no `latest_for_chat`).
        """
        if self.store is None:
            return None
        buscar = getattr(self.store, "latest_for_chat", None)
        buscar_recente = getattr(self.store, "recent_for_chat", None) if recente else None
        if buscar_recente is not None:
            janela = JANELA_CORRECAO.total_seconds()

            def buscar(chat: int) -> Any:
                return buscar_recente(chat, janela)

        if buscar is None:
            return None
        try:
            pendente = buscar(chat_id)
        except Exception:  # noqa: BLE001 - o store não pode derrubar o atendimento
            logger.warning("Falha ao buscar o gasto pendente do chat %s", chat_id)
            return None
        if pendente is None:
            return None
        if user_id is not None and pendente.user_id != user_id:
            return None
        return pendente

    async def _tratar_correcao(
        self,
        chat_id: int,
        user_id: int,
        text: str,
        pendente: Any,
        recebido_em: datetime,
        message: dict[str, Any],
    ) -> None:
        """Corrige (ou confirma/cancela) o gasto pendente por texto/áudio (T38)."""
        chave = _normalize_key(text)
        if chave in _CANCELAR:
            self.store.delete(pendente.id)
            await self._responder(chat_id, MSG_CORRECAO_CANCELADA)
            return
        if chave in _CONFIRMAR:
            await self._confirmar_texto(chat_id, pendente, message.get("from") or {})
            return
        if not isinstance(pendente.expense, Pagamento):
            await self._responder(chat_id, MSG_CORRECAO_REGISTRO)
            return
        resultado = await self._corrigir_com_llm(chat_id, text, pendente, recebido_em)
        if resultado is None:
            return
        if resultado.pagamento is None:
            # O `erro` pode ser o motivo escrito pelo LLM: escapa para o HTML do Telegram.
            erro = html.escape(str(resultado.erro), quote=False) if resultado.erro else None
            await self._responder(chat_id, resultado.pergunta or erro or MSG_CORRECAO_NAO_ENTENDI)
            return
        self.store.delete(pendente.id)
        novo_id = self.store.save(chat_id, user_id, resultado.pagamento)
        await self._responder(
            chat_id,
            format_confirmacao(resultado.pagamento),
            reply_markup=confirmation_keyboard(novo_id),
        )

    async def _corrigir_com_llm(
        self, chat_id: int, text: str, pendente: Any, recebido_em: datetime
    ) -> Any:
        """Chama o extrator para aplicar a correção; falha vira mensagem e `None`."""
        corrigir = getattr(self.extractor, "corrigir", None)
        if corrigir is None:
            await self._responder(chat_id, MSG_CORRECAO_FALHOU)
            return None
        try:
            return await corrigir(text, pendente.expense, recebido_em)
        except Exception:  # noqa: BLE001 - falha do LLM não pode derrubar o update
            logger.exception("Falha ao corrigir o gasto pendente")
            await self._responder(chat_id, MSG_CORRECAO_FALHOU)
            return None

    async def _confirmar_texto(self, chat_id: int, pendente: Any, sender: dict[str, Any]) -> None:
        """Confirma o pendente quando a pessoa responde "sim"/"pode salvar" (T38)."""
        try:
            resultado = await self._gravar(pendente, sender, pendente.id)
        except ParcelasOutroAno as exc:
            await self._pedir_aprovacao_ano(chat_id, None, pendente.id, exc)
            return
        except (RegistroRecusado, ModeloAnualNecessario) as exc:
            logger.info("Registro pendente recusado pela planilha: %s", exc)
            self.store.delete(pendente.id)
            await self._responder(chat_id, mensagem_recusa(exc))
            return
        except LayoutNaoSuportado:
            logger.exception("Planilha do usuário em formato não suportado")
            await self._responder(chat_id, MSG_PLANILHA_FORMATO)
            return
        except SheetMissing:
            logger.exception("Planilha do usuário não existe mais")
            await self.recovery.avisar(chat_id)
            return
        except (SheetNotCreated, ReconnectRequired):
            logger.exception("Usuário sem planilha ou sem acesso ao Google")
            await self._responder(chat_id, MSG_PRECISA_CONECTAR)
            return
        except SheetsError:
            logger.exception("Falha ao gravar na planilha")
            await self._responder(chat_id, MSG_SAVE_FAILED)
            return
        self.store.delete(pendente.id)
        self._marcar_confirmado(pendente.id)
        await self._responder(
            chat_id, await self._mensagem_gravado(pendente.user_id, pendente.expense, resultado)
        )

    async def _handle_command(self, chat_id: int, user_id: int, comando: str) -> None:
        """Responde aos comandos do modo multiusuário; desconhecido mostra a ajuda."""
        comando = _APELIDOS.get(comando, comando)
        if comando == "/conectar_google":
            url = await self.connect.link(user_id)
            await self._enviar_link(chat_id, MSG_CONECTAR.format(url=url), url, BOTAO_CONECTAR)
        elif comando == "/criar_planilha":
            await self._criar_planilha(chat_id, user_id)
        elif comando == "/usar_planilha":
            await self._usar_planilha(chat_id, user_id)
        elif comando == "/trocar_planilha":
            await self._usar_planilha(chat_id, user_id, trocar=True)
        elif comando == "/desconectar":
            if self.connect.disconnect(user_id):
                await self.telegram.send_message(chat_id, MSG_DESCONECTADO)
            else:
                await self.telegram.send_message(chat_id, MSG_NAO_CONECTADO)
        elif comando == "/planilha":
            await self._mostrar_planilha(chat_id, user_id)
        else:
            aviso = await self._aviso_onboarding(user_id)
            await self.telegram.send_message(chat_id, aviso or MSG_HELP)

    async def _mostrar_planilha(self, chat_id: int, user_id: int) -> None:
        """`/planilha`: link da planilha ou o que falta para ter uma."""
        aviso = await self._aviso_onboarding(user_id)
        if aviso is not None:
            await self.telegram.send_message(chat_id, aviso)
            return
        if await self._planilha_sumiu(chat_id, user_id):
            return
        link = self.connect.sheet_link(user_id)
        if link is None:
            await self.telegram.send_message(chat_id, MSG_PRECISA_CONECTAR)
            return
        await self._enviar_link(chat_id, MSG_SUA_PLANILHA.format(url=link), link, BOTAO_PLANILHA)

    async def _criar_planilha(self, chat_id: int, user_id: int) -> None:
        """`/criar_planilha`: cria a planilha (ou a do ano seguinte, no modelo anual)."""
        aviso = await self._aviso_onboarding(user_id)
        if aviso is not None and aviso != MSG_ONBOARDING_SEM_PLANILHA:
            await self.telegram.send_message(chat_id, aviso)
            return
        # Planilha guardada que foi apagada/está na lixeira: oferece a recuperação (T29) em
        # vez de devolver o link morto.
        if aviso is None and await self._planilha_sumiu(chat_id, user_id):
            return
        if await self._criar_planilha_do_ano(chat_id, user_id):
            return
        if self.creator is None:
            await self.telegram.send_message(chat_id, MSG_CRIAR_PLANILHA_FALHA)
            return
        criada = False

        async def criar() -> str:
            nonlocal criada
            if self.users is not None and self.users.get_sheet(user_id) is None:
                await self.telegram.send_message(chat_id, MSG_CRIANDO_PLANILHA)
            sheet_id, criada = await self.creator.ensure_sheet(user_id)
            return sheet_id

        chave = f"cmd:{user_id}:criar:{self.clock().year}"
        try:
            execucao = await executar_uma_vez(
                self.idempotency,
                chave,
                user_id,
                criar,
                ainda_valido=lambda resultado: (
                    self.users is None or self.users.get_sheet(user_id) == resultado
                ),
            )
        except ReconnectRequired:
            logger.exception("Usuário sem acesso ao Google ao criar a planilha")
            await self.telegram.send_message(chat_id, MSG_RECONECTAR)
            return
        except Exception:  # noqa: BLE001 - toda falha vira resposta para a pessoa (T41)
            logger.exception("Falha ao criar a planilha")
            await self.telegram.send_message(chat_id, MSG_CRIAR_PLANILHA_FALHA)
            return
        if execucao.em_andamento:
            await self.telegram.send_message(chat_id, MSG_JA_CRIANDO)
            return
        link = sheet_url(execucao.resultado or "")
        texto = MSG_PLANILHA_CRIADA if criada else MSG_SUA_PLANILHA
        await self._enviar_link(chat_id, texto.format(url=link), link, BOTAO_PLANILHA)

    async def _planilha_sumiu(self, chat_id: int, user_id: int) -> bool:
        """True (e avisa com a recuperação da T29) se a planilha foi apagada/está na lixeira.

        Outras falhas na checagem não bloqueiam: o fluxo segue como antes.
        """
        verificar = getattr(self.sheets, "verificar", None)
        if verificar is None or self.recovery is None:
            return False
        try:
            await verificar(user_id)
        except SheetMissing:
            logger.warning("Planilha do usuário %s não existe mais", user_id)
            await self.recovery.avisar(chat_id)
            return True
        except Exception:  # noqa: BLE001 - checagem é best effort
            logger.warning("Falha ao conferir a planilha do usuário %s", user_id)
        return False

    async def _criar_planilha_do_ano(self, chat_id: int, user_id: int) -> bool:
        """No modelo anual, `/criar_planilha` cria a cópia do ano seguinte (T39)."""
        if self.sheets is None or self.cloner is None:
            return False
        try:
            ano = await self.sheets.ano(user_id)
        except SheetMissing:
            if self.recovery is None:
                return False
            logger.warning("Planilha do usuário %s não existe mais", user_id)
            await self.recovery.avisar(chat_id)
            return True
        except (SheetNotCreated, LayoutNaoSuportado, ReconnectRequired):
            return False
        except Exception:  # noqa: BLE001 - segue o fluxo antigo
            logger.exception("Falha ao identificar o ano da planilha")
            return False
        if ano is None:
            return False
        try:
            sheet_id, url = await self.cloner.garantir_para_ano(user_id, ano + 1)
        except PlanilhaEmCriacao:
            await self.telegram.send_message(chat_id, MSG_JA_CRIANDO)
            return True
        except Exception:  # noqa: BLE001 - falha do Google vira aviso
            logger.exception("Falha ao criar a planilha do ano seguinte")
            await self.telegram.send_message(chat_id, MSG_PLANILHA_ANO_FALHA.format(ano=ano + 1))
            return True
        texto = MSG_CRIAR_PLANILHA_ANO if url else MSG_PLANILHA_ANO_JA_EXISTE
        link = url or sheet_url(sheet_id)
        texto = texto.format(ano=ano + 1, url=link)
        if await self._promover_ano_corrente(user_id, ano + 1, sheet_id):
            texto += "\n\n" + MSG_PLANILHA_PRINCIPAL_ANO.format(ano=ano + 1)
        await self._enviar_link(chat_id, texto, link, BOTAO_PLANILHA)
        return True

    async def _usar_planilha(self, chat_id: int, user_id: int, trocar: bool = False) -> None:
        """`/usar_planilha` e `/trocar_planilha`: link do Picker para escolher a planilha."""
        if self.picker is None:
            await self.telegram.send_message(chat_id, MSG_HELP)
            return
        if self.users is not None:
            tokens = await asyncio.to_thread(self.users.get_tokens, user_id)
            if tokens is None:
                await self.telegram.send_message(chat_id, MSG_ONBOARDING)
                return
        url = self.picker.link(user_id)
        mensagem = MSG_TROCAR_PLANILHA if trocar else MSG_ESCOLHER_PLANILHA
        await self._enviar_link(chat_id, mensagem.format(url=url), url, BOTAO_ESCOLHER)

    async def _enviar_link(self, chat_id: int, texto: str, url: str, rotulo: str) -> None:
        """Manda a mensagem com um botão que abre o link (o link segue no texto também)."""
        await self.telegram.send_message(chat_id, texto, reply_markup=link_keyboard(rotulo, url))

    async def _resolve_text(self, chat_id: int, message: dict[str, Any]) -> str | None:
        """Devolve o texto da mensagem, transcrevendo voz/áudio quando necessário."""
        if "text" in message:
            return message["text"]
        if "voice" in message:
            media, filename = message["voice"], "voice.ogg"
        elif "audio" in message:
            media = message["audio"]
            filename = media.get("file_name") or "audio.ogg"
        else:
            return None
        try:
            audio = await self.telegram.download_file(media["file_id"])
            transcribed = await self.transcriber.transcribe(audio, filename)
        except Exception:  # noqa: BLE001 - download/transcrição podem falhar de várias formas
            logger.exception("Falha ao baixar/transcrever áudio")
            await self.telegram.send_message(chat_id, MSG_TRANSCRIPTION_FAILED)
            return None
        await self.telegram.send_message(
            chat_id, MSG_TRANSCRIPTION.format(text=html.escape(transcribed))
        )
        return transcribed

    def _recebido_em(self, message: dict[str, Any]) -> datetime:
        """Horário da mensagem (UTC); sem `date`, usa o relógio do serviço."""
        timestamp = message.get("date")
        if timestamp is None:
            return self.clock()
        return datetime.fromtimestamp(timestamp, tz=UTC)

    async def _process_text(
        self, chat_id: int, user_id: int, text: str, recebido_em: datetime, rota: Any = None
    ) -> None:
        """Roteia o texto entre escrita, conversa/leitura e outro (com memória, se houver).

        `rota` já calculada (mensagem com pendente) evita chamar o roteador de novo.
        """
        ctx = self._contexto(chat_id)
        await self._lembrar(chat_id, "user", text)
        if rota is None:
            try:
                rota = await self.router.route(text)
            except RouterError:
                logger.exception("Falha ao rotear a mensagem")
                await self._responder(chat_id, MSG_ROUTER_FAILED)
                return
        logger.info(
            "Mensagem roteada: intencao=%s origem=%s confianca=%.3f",
            rota.intencao,
            rota.origem,
            rota.confianca,
        )
        if rota.intencao is Intencao.ESCRITA:
            await self._handle_escrita(chat_id, user_id, text, recebido_em)
        elif rota.intencao is Intencao.ENTRADA:
            await self._handle_entrada(chat_id, user_id, text, recebido_em)
        elif rota.intencao is Intencao.INVESTIMENTO:
            await self._handle_investimento(chat_id, user_id, text, recebido_em)
        elif self.chat_agent is not None:
            await self._handle_chat(chat_id, user_id, text, recebido_em, ctx)
        elif rota.intencao is Intencao.LEITURA:
            await self._handle_leitura(chat_id, user_id, text, recebido_em)
        else:
            await self._responder(chat_id, MSG_OUTRO)

    async def _responder(self, chat_id: int, texto: str, **kwargs: Any) -> None:
        """Envia uma resposta de texto e, com memória, a grava como turno do assistente.

        A resposta do agente já chega escapada para o HTML do Telegram; na memória entra o
        texto cru (antes do `html.escape`). As mensagens fixas não têm entidades e ficam como
        estão. A memória é best effort: falhas não impedem a resposta.
        """
        await self.telegram.send_message(chat_id, texto, **kwargs)
        if texto.strip():
            await self._lembrar(chat_id, "assistant", html.unescape(texto))

    async def _lembrar(self, chat_id: int, role: str, texto: str) -> None:
        """Grava um turno da conversa; qualquer falha da memória só gera aviso."""
        if self.memory is None:
            return
        try:
            await self.memory.record(chat_id, role, texto)
        except Exception:  # noqa: BLE001 - a memória não pode derrubar o atendimento
            logger.warning("Falha ao gravar turno da conversa do chat %s", chat_id)

    def _contexto(self, chat_id: int) -> Context:
        """Contexto da conversa antes da mensagem atual (vazio sem memória ou em falha)."""
        if self.memory is None:
            return Context(summary=None, recent=())
        try:
            return self.memory.context(chat_id)
        except Exception:  # noqa: BLE001 - a memória não pode derrubar o atendimento
            logger.warning("Falha ao ler a conversa do chat %s", chat_id)
            return Context(summary=None, recent=())

    def _purgar_memoria(self) -> None:
        """Limpa os registros expirados, no máximo uma vez por hora (pelo `clock`).

        Conversas (memória), gastos pendentes e os stores de `expiraveis` (states de OAuth,
        sessões de setup...). Falhas só geram aviso.
        """
        stores: list[Any] = []
        if self.memory is not None:
            stores.append(self.memory.store)
        if hasattr(self.store, "purge_expired"):
            stores.append(self.store)
        stores.extend(self.expiraveis)
        if not stores:
            return
        agora = self.clock()
        if self._ultimo_purge is not None and agora - self._ultimo_purge < timedelta(hours=1):
            return
        for store in stores:
            try:
                store.purge_expired()
            except Exception:  # noqa: BLE001 - limpeza não pode derrubar o atendimento
                logger.warning("Falha ao limpar registros expirados (%s)", type(store).__name__)
        self._ultimo_purge = agora

    async def _handle_escrita(
        self, chat_id: int, user_id: int, text: str, recebido_em: datetime
    ) -> None:
        """Extrai o pagamento, pergunta o que faltar e pede confirmação."""
        try:
            resultado = await self.extractor.extract(text, recebido_em)
        except ExtractionError:
            logger.exception("Falha ao extrair o pagamento")
            await self._responder(chat_id, MSG_EXTRACTION_FAILED)
            return
        if resultado.erro == MSG_VALOR_NAO_INSERIDO:
            # Mensagem fixa (com HTML): vai como está, sem escapar.
            await self._responder(chat_id, MSG_VALOR_NAO_INSERIDO)
            return
        if resultado.erro:
            await self._responder(
                chat_id,
                MSG_NOT_EXPENSE.format(reason=html.escape(str(resultado.erro), quote=False)),
            )
            return
        if resultado.pergunta:
            await self._responder(chat_id, resultado.pergunta)
            return
        pagamento = resultado.pagamento
        pending_id = self.store.save(chat_id, user_id, pagamento)
        await self._responder(
            chat_id,
            format_confirmacao(pagamento),
            reply_markup=confirmation_keyboard(pending_id),
        )

    async def _handle_entrada(
        self, chat_id: int, user_id: int, text: str, recebido_em: datetime
    ) -> None:
        """Entrada de dinheiro (T42): exige o modelo anual; extrai e pede confirmação."""
        if not await self._usa_modelo_anual(chat_id, user_id):
            return
        resultado = await self._extrair_movimento(
            chat_id, self.extractor.extrair_entrada, text, recebido_em
        )
        if resultado is None:
            return
        await self._pedir_confirmacao(chat_id, user_id, resultado.registro)

    async def _handle_investimento(
        self, chat_id: int, user_id: int, text: str, recebido_em: datetime
    ) -> None:
        """Valor guardado/investido (T42): o local é decidido em código, não pela IA."""
        if not await self._usa_modelo_anual(chat_id, user_id):
            return
        hoje = recebido_em.astimezone(ZoneInfo(self.timezone)).date()
        try:
            area = await self.sheets.investimentos(user_id, hoje.month)
        except Exception as exc:  # noqa: BLE001 - falhas conhecidas viram mensagem
            if not await self._avisar_falha_planilha(chat_id, exc):
                raise
            return
        nomes = area.nomes()
        resultado = await self._extrair_movimento(
            chat_id, self.extractor.extrair_investimento, text, recebido_em, nomes
        )
        if resultado is None:
            return
        investimento = resultado.registro
        existente = escolher_local(investimento.local, nomes)
        if existente is not None:
            local = area.do_local(existente)
            investimento = investimento.model_copy(
                update={
                    "local": existente,
                    "valor_anterior": local.valor if local is not None else None,
                }
            )
        elif area.linha_livre is None:
            locais = ", ".join(html.escape(nome, quote=False) for nome in nomes)
            await self._responder(
                chat_id,
                MSG_INVESTIMENTOS_CHEIO.format(
                    mes=MESES[hoje.month],
                    locais=locais,
                    local=html.escape(investimento.local, quote=False),
                ),
            )
            return
        await self._pedir_confirmacao(chat_id, user_id, investimento)

    async def _extrair_movimento(
        self, chat_id: int, extrair: Callable[..., Awaitable[Any]], *args: Any
    ) -> Any:
        """Chama o extrator de entrada/investimento; erro ou pergunta viram resposta e `None`."""
        try:
            resultado = await extrair(*args)
        except ExtractionError:
            logger.exception("Falha ao extrair a entrada/investimento")
            await self._responder(chat_id, MSG_EXTRACTION_FAILED)
            return None
        if resultado.erro == MSG_VALOR_NAO_INSERIDO:
            await self._responder(chat_id, MSG_VALOR_NAO_INSERIDO)
            return None
        if resultado.erro:
            motivo = html.escape(str(resultado.erro), quote=False)
            await self._responder(chat_id, MSG_NAO_E_REGISTRO.format(reason=motivo))
            return None
        if resultado.pergunta or resultado.registro is None:
            await self._responder(chat_id, resultado.pergunta or MSG_EXTRACTION_FAILED)
            return None
        return resultado

    async def _pedir_confirmacao(self, chat_id: int, user_id: int, registro: Any) -> None:
        """Guarda o registro como pendente e mostra a prévia com ✅ Confirmar / ❌ Cancelar."""
        pending_id = self.store.save(chat_id, user_id, registro)
        await self._responder(
            chat_id,
            format_confirmacao_registro(registro),
            reply_markup=confirmation_keyboard(pending_id),
        )

    async def _usa_modelo_anual(self, chat_id: int, user_id: int) -> bool:
        """True se a planilha é o modelo anual; senão responde o que falta (T42)."""
        if self.sheets is None:
            await self._responder(chat_id, MSG_PRECISA_MODELO)
            return False
        try:
            layout = await self.sheets.layout(user_id)
        except Exception as exc:  # noqa: BLE001 - falhas conhecidas viram mensagem
            if not await self._avisar_falha_planilha(chat_id, exc):
                raise
            return False
        if layout != LAYOUT_ANUAL:
            await self._responder(chat_id, MSG_PRECISA_MODELO)
            return False
        return True

    async def _avisar_falha_planilha(self, chat_id: int, exc: Exception) -> bool:
        """Responde as falhas conhecidas da planilha; `False` se `exc` não é uma delas."""
        if isinstance(exc, LayoutNaoSuportado):
            logger.warning("Planilha do usuário em formato não suportado")
            await self._responder(chat_id, MSG_PLANILHA_FORMATO)
        elif isinstance(exc, SheetMissing):
            logger.warning("Planilha do usuário não existe mais")
            await self.recovery.avisar(chat_id)
        elif isinstance(exc, (SheetNotCreated, ReconnectRequired)):
            logger.warning("Usuário sem planilha ou sem acesso ao Google")
            await self._responder(chat_id, MSG_PRECISA_CONECTAR)
        elif isinstance(exc, ModeloAnualNecessario):
            await self._responder(chat_id, MSG_PRECISA_MODELO)
        elif isinstance(exc, (SheetsError, ReadError)):
            logger.exception("Falha ao ler a planilha")
            await self._responder(chat_id, MSG_LEITURA_FAILED)
        else:
            return False
        return True

    async def _mensagem_gravado(self, user_id: int, registro: Any, resultado: Any = None) -> str:
        """Mensagem de sucesso com o resumo do mês (só no modelo anual, T42)."""
        texto = format_registro_gravado(registro, resultado)
        resumo = await self._resumo(user_id, registro.data.month)
        return f"{texto}\n\n{resumo}" if resumo else texto

    async def _resumo(self, user_id: int, mes: int) -> str | None:
        """Resumo do mês lido logo após a gravação; falha só gera aviso (sem resumo)."""
        ler = getattr(self.sheets, "resumo", None) if self.sheets is not None else None
        if ler is None:
            return None
        try:
            resumo = await ler(user_id, mes)
            return None if resumo is None else format_resumo(resumo)
        except Exception:  # noqa: BLE001 - o resumo é acessório: confirma sem ele
            logger.warning("Falha ao ler o resumo do mês %s do usuário %s", mes, user_id)
            return None

    async def _handle_chat(
        self,
        chat_id: int,
        user_id: int,
        text: str,
        recebido_em: datetime,
        ctx: Context,
    ) -> None:
        """Responde uma conversa/consulta com o agente conversacional (T32)."""
        try:
            resposta = await self.chat_agent.answer(
                text, recebido_em, ctx, self._registros_loader(user_id)
            )
        except LayoutNaoSuportado:
            logger.exception("Planilha do usuário em formato não suportado")
            await self._responder(chat_id, MSG_PLANILHA_FORMATO)
            return
        except SheetMissing:
            logger.exception("Planilha do usuário não existe mais")
            await self.recovery.avisar(chat_id)
            return
        except (SheetNotCreated, ReconnectRequired):
            logger.exception("Usuário sem planilha ou sem acesso ao Google")
            await self._responder(chat_id, MSG_PRECISA_CONECTAR)
            return
        except ReadError:
            logger.exception("Falha ao consultar a planilha")
            await self._responder(chat_id, MSG_LEITURA_FAILED)
            return
        except ChatError:
            logger.exception("Falha no agente conversacional")
            await self._responder(chat_id, MSG_CHAT_FALHOU)
            return
        await self._responder(chat_id, resposta)

    def _registros_loader(self, user_id: int) -> Callable[[], Awaitable[list[Any]]]:
        """Carregador dos registros para as ferramentas do agente (lido no máximo 1x)."""
        if self.sheets is not None:
            return lambda: self.sheets.registros(user_id)
        return self._registros_dono

    async def _registros_dono(self) -> list[Any]:
        """Lê a planilha única (modo dono) fora do event loop.

        Qualquer falha do repositório vira `ReadError`, para o chat responder com a
        mensagem de consulta indisponível em vez de derrubar o update.
        """
        repo = getattr(self.read_agent, "repo", None)
        if repo is None:
            raise ReadError("repositório da planilha não configurado")
        try:
            return await asyncio.to_thread(repo.registros)
        except (ReadError, SheetMissing, SheetNotCreated, ReconnectRequired):
            raise
        except Exception as exc:  # noqa: BLE001 - falha do repositório vira ReadError
            raise ReadError("falha ao ler a planilha") from exc

    async def _handle_leitura(
        self, chat_id: int, user_id: int, text: str, recebido_em: datetime
    ) -> None:
        """Responde a uma consulta usando o agente de leitura."""
        try:
            resposta = await self._consultar(user_id, text, recebido_em)
        except LayoutNaoSuportado:
            logger.exception("Planilha do usuário em formato não suportado")
            await self._responder(chat_id, MSG_PLANILHA_FORMATO)
            return
        except SheetMissing:
            logger.exception("Planilha do usuário não existe mais")
            await self.recovery.avisar(chat_id)
            return
        except (SheetNotCreated, ReconnectRequired):
            logger.exception("Usuário sem planilha ou sem acesso ao Google")
            await self._responder(chat_id, MSG_PRECISA_CONECTAR)
            return
        except ReadError:
            logger.exception("Falha ao consultar a planilha")
            await self._responder(chat_id, MSG_LEITURA_FAILED)
            return
        await self._responder(chat_id, resposta)

    async def _consultar(self, user_id: int, text: str, recebido_em: datetime) -> str:
        """Resposta do agente de leitura; no modo multiusuário, com os registros do usuário."""
        if self.sheets is None:
            return await self.read_agent.answer(text, recebido_em)
        registros = await self.sheets.registros(user_id)
        return await self.read_agent.answer(text, recebido_em, registros=registros)

    async def _handle_callback(self, callback: dict[str, Any]) -> None:
        """Trata `confirm:<id>` / `cancel:<id>` de um callback_query autorizado."""
        callback_id = callback["id"]
        user_id = (callback.get("from") or {}).get("id")
        if user_id not in self.allowed_user_ids:
            await self.telegram.answer_callback_query(
                callback_id, MSG_UNAUTHORIZED.format(user_id=user_id)
            )
            return
        data = callback.get("data") or ""
        if self.recovery is not None and sheet_recovery.handles(data):
            message = callback.get("message") or {}
            chat_id = (message.get("chat") or {}).get("id")
            message_id = message.get("message_id")
            await self.recovery.handle_callback(callback_id, user_id, chat_id, message_id, data)
            return
        acao, _, pending_id = data.partition(":")
        if acao not in {"confirm", "cancel", "prox"}:
            await self.telegram.answer_callback_query(callback_id)
            return
        message = callback.get("message") or {}
        chat_id = (message.get("chat") or {}).get("id")
        message_id = message.get("message_id")
        pendente = self.store.get(pending_id)
        if pendente is None:
            if acao == "confirm" and self._ja_confirmado(pending_id):
                await self.telegram.answer_callback_query(callback_id, MSG_CALLBACK_SAVED)
                return
            await self.telegram.answer_callback_query(callback_id, MSG_EXPIRED)
            await self.telegram.edit_message_text(chat_id, message_id, MSG_EXPIRED)
            return
        if pendente.user_id != user_id:
            await self.telegram.answer_callback_query(callback_id, MSG_NOT_OWNER)
            return
        if acao == "prox":
            await self._aprovar_ano(callback_id, chat_id, message_id, pending_id, pendente)
            return
        if acao == "cancel":
            self.store.delete(pending_id)
            await self.telegram.edit_message_text(chat_id, message_id, MSG_CANCELLED)
            await self.telegram.answer_callback_query(callback_id, MSG_CALLBACK_CANCELLED)
            return
        await self._confirmar(
            callback_id, chat_id, message_id, pending_id, pendente, callback.get("from") or {}
        )

    async def _confirmar(
        self,
        callback_id: str,
        chat_id: int,
        message_id: Any,
        pending_id: str,
        pendente: Any,
        sender: dict[str, Any],
    ) -> None:
        """Grava o pendente confirmado; em falha da planilha, mantém para nova tentativa."""
        registro = pendente.expense
        try:
            resultado = await self._gravar(pendente, sender, pending_id)
        except ParcelasOutroAno as exc:
            resposta = await self._pedir_aprovacao_ano(chat_id, message_id, pending_id, exc)
            await self.telegram.answer_callback_query(callback_id, resposta)
            return
        except (RegistroRecusado, ModeloAnualNecessario) as exc:
            logger.info("Registro pendente recusado pela planilha: %s", exc)
            self.store.delete(pending_id)
            texto = mensagem_recusa(exc)
            await self.telegram.edit_message_text(chat_id, message_id, texto)
            await self._lembrar(chat_id, "assistant", texto)
            await self.telegram.answer_callback_query(callback_id, MSG_CALLBACK_NAO_GRAVADO)
            return
        except SheetMissing:
            logger.exception("Planilha do usuário não existe mais")
            await self.recovery.avisar(chat_id)
            await self.telegram.answer_callback_query(callback_id, MSG_SAVE_FAILED)
            return
        except (SheetNotCreated, ReconnectRequired):
            logger.exception("Usuário sem planilha ou sem acesso ao Google")
            await self.telegram.send_message(chat_id, MSG_PRECISA_CONECTAR)
            await self.telegram.answer_callback_query(callback_id, MSG_SAVE_FAILED)
            return
        except SheetsError:
            logger.exception("Falha ao gravar na planilha")
            await self.telegram.answer_callback_query(callback_id, MSG_SAVE_FAILED)
            return
        self.store.delete(pending_id)
        self._marcar_confirmado(pending_id)
        registrado = await self._mensagem_gravado(pendente.user_id, registro, resultado)
        await self.telegram.edit_message_text(chat_id, message_id, registrado)
        await self._lembrar(chat_id, "assistant", registrado)
        await self.telegram.answer_callback_query(callback_id, MSG_CALLBACK_SAVED)

    async def _pedir_aprovacao_ano(
        self, chat_id: int, message_id: Any, pending_id: str, exc: ParcelasOutroAno
    ) -> str:
        """Explica a virada de ano e pede aprovação para criar a planilha seguinte (T39).

        Data de um ano **anterior** ao da planilha não tem planilha para criar: explica e
        mantém o pendente para a pessoa corrigir a data (ou trocar de planilha). Devolve o
        texto curto para responder o callback.
        """
        if exc.anos_anteriores or exc.ano_futuro is None:
            await self._avisar_data_outro_ano(chat_id, exc)
            return MSG_CALLBACK_DATA_OUTRO_ANO
        texto = MSG_PARCELAS_OUTRO_ANO.format(ano=exc.ano_futuro, ano_atual=exc.ano_atual)
        teclado = proximo_ano_keyboard(pending_id, exc.ano_futuro)
        if message_id is not None:
            await self.telegram.edit_message_text(chat_id, message_id, texto, reply_markup=teclado)
        else:
            await self.telegram.send_message(chat_id, texto, reply_markup=teclado)
        return MSG_CALLBACK_CONFIRME_ANO.format(ano=exc.ano_futuro)

    async def _avisar_data_outro_ano(self, chat_id: int, exc: ParcelasOutroAno) -> None:
        """Gasto com data num ano anterior ao da planilha: pede para corrigir a data."""
        ano = exc.anos_anteriores[0] if exc.anos_anteriores else min(exc.parcelas_por_ano)
        await self._responder(chat_id, MSG_DATA_OUTRO_ANO.format(ano=ano, ano_atual=exc.ano_atual))

    async def _promover_ano_corrente(self, t_id: int, ano: int, sheet_id: str) -> bool:
        """Planilha de `ano` vira a principal quando `ano` já é o ano corrente (virada).

        Antes da virada (ex.: dezembro criando a do ano seguinte), nada muda.
        """
        if self.users is None or self.sheets is None:
            return False
        agora = self.clock()
        if agora.tzinfo is not None:
            agora = agora.astimezone(ZoneInfo(self.timezone))
        if ano != agora.year:
            return False
        if await asyncio.to_thread(self.users.get_sheet, t_id) == sheet_id:
            return False
        await asyncio.to_thread(self.users.set_sheet, t_id, sheet_id)
        self.sheets.forget(t_id)
        logger.info("Planilha de %s virou a principal do usuário %s", ano, t_id)
        return True

    async def _aprovar_ano(
        self, callback_id: str, chat_id: int, message_id: Any, pending_id: str, pendente: Any
    ) -> None:
        """Cria/usa a planilha do ano seguinte e grava as parcelas em cada arquivo."""
        pagamento = pendente.expense
        por_ano = dividir_parcelas(pagamento)
        if self.sheets is None or self.cloner is None or self.users is None:
            await self.telegram.answer_callback_query(callback_id, MSG_SAVE_FAILED)
            return
        try:
            ano_atual = await self.sheets.ano(pendente.user_id)
        except Exception:  # noqa: BLE001 - planilha indisponível
            logger.exception("Falha ao identificar o ano da planilha")
            await self.telegram.answer_callback_query(callback_id, MSG_SAVE_FAILED)
            return
        if ano_atual is None:
            await self.telegram.answer_callback_query(callback_id, MSG_SAVE_FAILED)
            return

        anteriores = sorted(ano for ano in por_ano if ano < ano_atual)
        if anteriores:
            # Mesma regra de `ParcelasOutroAno.anos_futuros`: só se cria planilha de ano à frente.
            await self.telegram.answer_callback_query(callback_id, MSG_CALLBACK_DATA_OUTRO_ANO)
            await self._avisar_data_outro_ano(chat_id, ParcelasOutroAno(ano_atual, por_ano))
            return
        futuros = {ano: parcelas for ano, parcelas in por_ano.items() if ano > ano_atual}
        ano_futuro = min(futuros) if futuros else ano_atual
        atual_id = self.users.get_sheet(pendente.user_id)
        principal: int | None = None
        criadas: dict[int, str] = {}
        existentes: dict[int, str] = {}

        async def gravar_nos_anos() -> str:
            nonlocal principal
            await self.telegram.answer_callback_query(
                callback_id, MSG_CALLBACK_CRIANDO.format(ano=ano_futuro)
            )
            atuais = por_ano.get(ano_atual, [])
            if atuais:
                await self.sheets.append_parcelas(
                    pendente.user_id, pagamento, atuais, pagamento.quant_parcelas
                )
            for ano in sorted(futuros):
                sheet_id, url_nova = await self.cloner.garantir_para_ano(pendente.user_id, ano)
                await self.cloner.gravar_parcelas(
                    pendente.user_id,
                    sheet_id,
                    ano,
                    pagamento,
                    futuros[ano],
                    pagamento.quant_parcelas,
                )
                if url_nova is not None:
                    criadas[ano] = url_nova
                else:
                    existentes[ano] = sheet_url(sheet_id)
                if await self._promover_ano_corrente(pendente.user_id, ano, sheet_id):
                    principal = ano
            return atual_id or ""

        # Toques repetidos no mesmo botão "Criar planilha de {ano}" usam a mesma chave.
        chave = f"cb:{pendente.user_id}:{message_id}:prox:{pending_id}"
        try:
            execucao = await executar_uma_vez(
                self.idempotency, chave, pendente.user_id, gravar_nos_anos
            )
        except PlanilhaEmCriacao:
            await self.telegram.send_message(chat_id, MSG_JA_CRIANDO)
            return
        except Exception:  # noqa: BLE001 - mantém o pendente para nova tentativa
            logger.exception("Falha ao gravar as parcelas de outro ano")
            texto = MSG_PLANILHA_ANO_FALHA.format(ano=ano_futuro)
            await self.telegram.send_message(chat_id, texto)
            return
        if execucao.estado != EXECUTADO:
            resposta = MSG_CALLBACK_SAVED if execucao.estado == CONCLUIDO else MSG_JA_CRIANDO
            await self.telegram.answer_callback_query(callback_id, resposta)
            return

        self.store.delete(pending_id)
        self._marcar_confirmado(pending_id)
        texto = format_registrado(pagamento)
        if criadas:
            ano = min(criadas)
            texto += "\n\n" + MSG_PARCELAS_OUTRO_ANO_GRAVADAS.format(
                ano_atual=ano_atual,
                url_atual=sheet_url(atual_id) if atual_id else "",
                ano=ano,
                url_ano=criadas[ano],
            )
        elif existentes:
            ano = min(existentes)
            texto += "\n\n" + MSG_PLANILHA_ANO_EXISTENTE.format(
                ano=ano, url=existentes[ano], ano_atual=ano_atual
            )
        if principal is not None:
            texto += "\n\n" + MSG_PLANILHA_PRINCIPAL_ANO.format(ano=principal)
        elif pagamento.data.year == ano_atual:
            # Resumo da planilha principal (ainda a de `ano_atual`), como nos outros registros.
            resumo = await self._resumo(pendente.user_id, pagamento.data.month)
            if resumo:
                texto += "\n\n" + resumo
        await self.telegram.edit_message_text(chat_id, message_id, texto)
        await self._lembrar(chat_id, "assistant", texto)

    async def _gravar(self, pendente: Any, sender: dict[str, Any], pending_id: str) -> Any:
        """Grava o pendente: na planilha do usuário (T26) ou no writer único (modo dono).

        Os writers são idempotentes por `pending_id`: ``False``/``None`` quer dizer que este
        mesmo pendente já estava gravado (toque repetido), então o registro segue confirmado.
        Entrada e investimento (T42) só existem no modelo anual. Devolve o que o writer
        devolveu (no investimento, como ficou o local).
        """
        registro = pendente.expense
        if isinstance(registro, (Entrada, Investimento)):
            if self.sheets is None:
                raise ModeloAnualNecessario("modo dono usa a planilha simples")
            if isinstance(registro, Entrada):
                return await self.sheets.append_entrada(pendente.user_id, registro, pending_id)
            return await self.sheets.somar_investimento(pendente.user_id, registro, pending_id)
        if self.sheets is not None:
            gravou = await self.sheets.append_pagamento(
                pendente.user_id,
                pendente.expense,
                self._user_name(sender),
                self.clock(),
                pending_id,
            )
        else:
            gravou = await asyncio.to_thread(
                self.writer.append_pagamento,
                pendente.expense,
                self._user_name(sender),
                self.clock(),
                pending_id,
            )
        if gravou is False:
            logger.info("Pendente %s já estava gravado na planilha; nada a gravar", pending_id)
        return gravou

    def _purgar_confirmados(self, agora: datetime) -> None:
        """Descarta os ids confirmados há mais de ``CONFIRMADOS_TTL``."""
        vencidos = [
            pending_id
            for pending_id, quando in self._confirmados.items()
            if agora - quando > CONFIRMADOS_TTL
        ]
        for pending_id in vencidos:
            del self._confirmados[pending_id]

    def _marcar_confirmado(self, pending_id: str) -> None:
        """Lembra um id gravado com sucesso, com o instante da confirmação."""
        agora = self.clock()
        self._purgar_confirmados(agora)
        self._confirmados[pending_id] = agora

    def _ja_confirmado(self, pending_id: str) -> bool:
        """True quando o id foi confirmado há no máximo ``CONFIRMADOS_TTL``."""
        agora = self.clock()
        self._purgar_confirmados(agora)
        return pending_id in self._confirmados

    @staticmethod
    def _user_name(sender: dict[str, Any]) -> str:
        """Nome do usuário para a planilha: nome completo, senão username, senão id."""
        nome = " ".join(p for p in (sender.get("first_name"), sender.get("last_name")) if p)
        if nome:
            return nome
        return sender.get("username") or str(sender.get("id"))
