"""Textos enviados pelo bot (HTML do Telegram). Fonte única de copy."""

MSG_HELP = (
    "👋 <b>Olá! Sou seu assistente de gastos.</b>\n\n"
    "Envie um texto ou um áudio descrevendo o gasto, por exemplo:\n"
    "• <i>gastei 35 reais no almoço, paguei no pix</i>\n"
    "• <i>comprei um tênis de 600 reais em 3x no crédito</i>\n"
    "• <i>recebi 5.000 de salário</i> (entrada)\n"
    "• <i>investi 500 no Tesouro</i> (valor guardado/investido)\n\n"
    "Eu interpreto e peço sua confirmação antes de salvar na planilha. "
    "Também respondo perguntas como <i>quanto gastei esta semana?</i>\n\n"
    "Comandos: /conectar_google para ligar a sua conta Google, /criar_planilha "
    "para criar a planilha, /usar_planilha ou /trocar_planilha para escolher uma que você já "
    "tem, /planilha para ver o link dela, /desconectar para desligar a sua conta e /novo para "
    "começar uma conversa nova.\n\n"
    "Este bot tem dois sistemas: 💰 <b>Finanças</b> (/financas) e 📅 <b>Calendário</b> "
    "(/calendario). Use esses comandos para trocar entre eles."
)
MSG_CALENDARIO_INDISPONIVEL = (
    "📅 O Calendário está indisponível agora. Tente de novo em instantes ou volte para as "
    "finanças com /financas."
)
MSG_UNAUTHORIZED = "⛔ Acesso não autorizado. Seu ID do Telegram: <code>{user_id}</code>"
MSG_NOT_EXPENSE = "🤔 {reason}\n\nTente algo como: <i>gastei 35 reais no almoço</i>"
MSG_TRANSCRIPTION = "🎙️ Transcrição: <i>{text}</i>"
MSG_TRANSCRIPTION_FAILED = (
    "😕 Não consegui entender o áudio. Pode tentar de novo ou mandar por texto?"
)
MSG_EXTRACTION_FAILED = (
    "😕 Não consegui processar sua mensagem agora. Tente novamente em instantes."
)
MSG_SAVED_HEADER = "✅ <b>Gasto registrado!</b>"
MSG_SAVE_FAILED = "⚠️ Falha ao salvar na planilha. Toque em Confirmar novamente para tentar de novo."
MSG_CANCELLED = "❌ Registro cancelado."
MSG_EXPIRED = "⌛ Este registro expirou ou já foi processado. Envie o gasto novamente."
MSG_NOT_OWNER = "⛔ Apenas quem enviou o gasto pode confirmá-lo."
MSG_CALLBACK_SAVED = "Registrado!"
MSG_CALLBACK_CANCELLED = "Cancelado"

# --- v2 -----------------------------------------------------------------------------------------
MSG_PERGUNTA_VALOR = "💬 Qual foi o valor desse gasto?"
MSG_PERGUNTA_PARCELAS = "💬 Em quantas parcelas foi essa compra?"
MSG_ROUTER_FAILED = "😕 Não consegui processar sua mensagem agora. Tente novamente em instantes."
MSG_OUTRO = (
    "🤔 Não entendi se você quer <b>registrar</b> um gasto ou <b>consultar</b> seus gastos.\n\n"
    "• Registrar: <i>paguei 80 reais no mercado com pix</i>\n"
    "• Consultar: <i>quanto gastei esta semana?</i>"
)
MSG_LEITURA_NAO_SUPORTADA = (
    "🤔 Ainda não sei responder isso. Posso informar: total por período, total por categoria, "
    "total por forma de pagamento, últimos gastos e parcelas futuras."
)
MSG_LEITURA_FAILED = "😕 Não consegui consultar a planilha agora. Tente novamente em instantes."
MSG_NENHUM_GASTO = "nenhum gasto registrado"
MSG_NENHUMA_PARCELA = "nenhuma parcela futura"


# --- Login com Google / planilha por usuário (T23) ---
MSG_PLANILHA_CRIADA = (
    "✅ <b>Conta Google conectada!</b>\n\n"
    "Criei a sua planilha <b>Controle de gastos</b> no seu Google Drive:\n{url}\n\n"
    "Já pode me mandar seus gastos por texto ou áudio."
)
MSG_CONTA_RECONECTADA = (
    "🔄 <b>Conta Google reconectada.</b> Sua planilha continua a mesma; "
    "pode seguir mandando seus gastos."
)
MSG_CONEXAO_CANCELADA = (
    "❌ Conexão com o Google cancelada. Quando quiser, envie /conectar_google para tentar de novo."
)

# --- Planilha excluída (T29) ---
MSG_PLANILHA_EXCLUIDA = (
    "⚠️ <b>Não consegui acessar a sua planilha.</b>\n\n"
    "Parece que ela foi apagada ou está na lixeira do Google Drive. Se foi sem querer, "
    "restaure pela lixeira do Drive e me mande a mensagem de novo.\n\n"
    "Ou toque no botão para eu criar uma planilha nova."
)
MSG_PLANILHA_RECRIADA = (
    "✅ <b>Planilha nova criada!</b>\n{url}\n\n"
    "Se você tinha um gasto esperando, toque em <b>Confirmar</b> nele de novo para gravá-lo."
)
MSG_PLANILHA_NAO_RECRIADA = (
    "Tudo bem, não criei uma planilha nova. Quando você me mandar um gasto, eu pergunto de novo."
)
MSG_RECONECTAR = (
    "🔑 Seu acesso ao Google expirou ou foi removido. Envie /conectar_google para entrar de novo."
)
MSG_CALLBACK_PLANILHA_CRIADA = "Planilha criada!"
MSG_PLANILHA_FALHA_CRIAR = "⚠️ Não consegui criar a planilha agora. Tente de novo em instantes."

# --- Comandos do modo multiusuário (T26) ---
MSG_CONECTAR = (
    "🔑 <b>Vamos conectar a sua conta Google.</b>\n\n"
    "Toque no botão abaixo e autorize o acesso. Eu crio a sua planilha de gastos lá.\n\nSe preferir, abra o link: {url}\n\n"
    "⏳ O link vale por 10 minutos e só o mais recente funciona: se pedir outro, use o novo."
)
MSG_DESCONECTADO = (
    "✅ <b>Conta desconectada.</b>\n\n"
    "Apaguei os acessos guardados aqui. A sua planilha no Google <b>não</b> foi apagada. "
    "Quando quiser, envie /conectar_google para ligar de novo."
)
MSG_NAO_CONECTADO = (
    "🤔 Você ainda não tem uma conta conectada. Envie /conectar_google para ligar a sua planilha."
)
MSG_SUA_PLANILHA = "📄 Esta é a sua planilha de gastos:\n{url}"
MSG_PRECISA_CONECTAR = (
    "🔑 Você precisa conectar a sua conta Google para eu gravar e consultar seus gastos. "
    "Envie /conectar_google para começar."
)

# --- Agente conversacional (T32) ---
MSG_CHAT_FALHOU = "🛠️ Atualmente, o sistema está em manutenção! Volte daqui a pouco."
MSG_NOVA_CONVERSA = (
    "🆕 <b>Conversa nova!</b>\n\n"
    "Esqueci o que estávamos falando. Pode mandar sua próxima pergunta ou o gasto que eu "
    "registro para você."
)
MSG_CHAT_SEM_CALCULO = (
    "🤔 Ainda não consigo calcular isso com segurança. Posso consultar totais, médias, "
    "comparações e listas de gastos — tente perguntar de outro jeito."
)

# --- Onboarding antes de processar a mensagem (T35) ---
MSG_ONBOARDING = (
    "Olá! Para continuar, você precisa conectar sua conta Google para eu acessar ou criar "
    "sua planilha de gastos.\n\n"
    "Para isso, digite o comando /conectar_google.\n"
    "Depois que logar com o Google, digite /criar_planilha e então conseguirei fazer "
    "modificações por lá!"
)
MSG_ONBOARDING_SEM_PLANILHA = (
    "Olá! Sua conta Google já está conectada, mas você ainda não tem uma planilha de gastos.\n\n"
    "Digite /criar_planilha para eu criar a sua planilha e então conseguirei fazer "
    "modificações por lá!"
)
MSG_CRIAR_PLANILHA_FALHA = (
    "⚠️ Não consegui criar a planilha agora. Tente de novo em instantes com /criar_planilha."
)
MSG_PLANILHA_FORMATO = (
    "⚠️ Conectei a sua planilha, mas não reconheci o formato dela.\n\n"
    "Ela precisa ser o modelo anual (abas Jan…Dez) ou o modelo antigo (aba Gastos). "
    "Envie /usar_planilha para escolher outra."
)

# --- Conectar uma planilha existente (T37) ---
MSG_ESCOLHER_PLANILHA = (
    "📄 <b>Vamos usar uma planilha que você já tem.</b>\n\n"
    "Toque no botão abaixo e escolha a planilha no seu Google Drive.\n\nSe preferir, abra o link: {url}"
)
MSG_TROCAR_PLANILHA = (
    "🔄 <b>Vamos trocar a sua planilha.</b>\n\n"
    "Toque no botão abaixo e escolha a nova planilha (outro arquivo ou a do ano novo).\n\nSe preferir, abra o link: {url}"
)
MSG_PLANILHA_CONECTADA = (
    "✅ <b>Planilha conectada!</b>\n{url}\n\n"
    "Agora já pode me mandar seus gastos por texto ou áudio."
)
MSG_PLANILHA_INVALIDA = (
    "⚠️ Não consegui usar essa planilha. Ela precisa ser o modelo anual (abas Jan…Dez) "
    "ou o modelo antigo (aba Gastos). Tente escolher outra."
)

# --- Correção do gasto pendente (T38) ---
MSG_CORRECAO_CANCELADA = "❌ Tudo bem, cancelei este gasto. Quando quiser, mande o gasto de novo."
MSG_CORRECAO_FALHOU = (
    "😕 Não consegui entender a correção. Pode dizer o que mudar? "
    "Ex.: <i>o valor era 300, não 30</i> ou <i>foram 6x no cartão</i>."
)
MSG_CORRECAO_NAO_ENTENDI = (
    "🤔 Não entendi o que corrigir. Diga o campo e o novo valor "
    "(valor, categoria, parcelas, data ou descrição), ou toque em Confirmar/Cancelar."
)

# --- Virada de ano (T39) ---
MSG_PARCELAS_OUTRO_ANO = (
    "🗓️ Essa compra tem parcelas em <b>{ano}</b>, mas a planilha conectada é de "
    "<b>{ano_atual}</b>.\n\n"
    "As parcelas de {ano_atual} ficam na planilha atual. Quer que eu crie a planilha de "
    "{ano} no seu Google Drive (uma cópia do seu modelo) e grave as parcelas de lá?"
)
MSG_PARCELAS_OUTRO_ANO_GRAVADAS = (
    "✅ <b>Parcelas de {ano_atual} gravadas.</b>\n{url_atual}\n\n"
    "Também criei a planilha de <b>{ano}</b> e gravei as parcelas de lá:\n{url_ano}"
)
MSG_PLANILHA_ANO_EXISTENTE = (
    "🗓️ Usei a planilha de <b>{ano}</b> que já estava salva:\n{url}\n\n"
    "As parcelas de {ano_atual} ficaram na planilha atual."
)
MSG_PLANILHA_ANO_FALHA = (
    "⚠️ Não consegui criar/gravar na planilha de {ano} agora. "
    "Tente de novo tocando em Confirmar ou envie /criar_planilha."
)
MSG_CRIAR_PLANILHA_ANO = (
    "✅ <b>Planilha de {ano} criada!</b>\n{url}\n\n"
    "Ela é uma cópia do seu modelo, com as tabelas de gastos vazias."
)
MSG_PLANILHA_ANO_JA_EXISTE = "📄 A planilha de {ano} já existe:\n{url}"
MSG_CALLBACK_CRIANDO = "Criando a planilha de {ano}…"
MSG_CALLBACK_CONFIRME_ANO = "Confirme a planilha de {ano}"
MSG_PLANILHA_PRINCIPAL_ANO = (
    "📌 Como já estamos em {ano}, a planilha de {ano} passou a ser a sua planilha principal."
)
MSG_DATA_OUTRO_ANO = (
    "🗓️ A data desse gasto é de <b>{ano}</b>, mas a planilha conectada é de "
    "<b>{ano_atual}</b>, então não gravei nada.\n\n"
    "Se a data estiver errada, me diga a certa (ex.: <i>a data era 15/01</i>). "
    "Se o gasto é mesmo de {ano}, envie /trocar_planilha para usar a planilha de {ano} "
    "e depois confirme de novo."
)
MSG_CALLBACK_DATA_OUTRO_ANO = "A data é de outro ano: veja a mensagem"

# --- Feedback sempre (T41) ---
MSG_CRIANDO_PLANILHA = (
    "⏳ Criando a sua planilha no seu Google Drive a partir do modelo. "
    "Isso leva alguns segundos; eu aviso aqui quando terminar."
)
MSG_JA_CRIANDO = "⏳ Já estou criando a sua planilha, aguarde um instante."
MSG_ERRO_INESPERADO = (
    "⚠️ Algo deu errado do meu lado e não consegui concluir o que você pediu. "
    "Já registrei o erro. Tente de novo em instantes."
)

# --- Botões de link (abrem o endereço ao tocar) ---
BOTAO_CONECTAR = "🔑 Conectar conta Google"
BOTAO_ESCOLHER = "📂 Escolher planilha"
BOTAO_PLANILHA = "📄 Abrir planilha"

# --- Valor fora do padrão brasileiro mesmo depois da segunda tentativa da IA ---
MSG_VALOR_NAO_INSERIDO = (
    "Não foi possível inserir este registro na sua planilha: não consegui entender o valor. "
    "Mande de novo escrevendo o valor no padrão brasileiro, como <b>1.500,00</b> ou <b>32,90</b>."
)

# --- Entradas, investimentos, saldo e lembrete do dia 1 (T42) ---
MSG_NAO_E_ENTRADA = "Não entendi isso como um dinheiro que entrou na sua conta."
MSG_NAO_E_INVESTIMENTO = "Não entendi isso como um valor guardado ou investido."
MSG_PERGUNTA_VALOR_ENTRADA = (
    "💬 Qual foi o valor que entrou? Ex.: <i>recebi 5.000,00 de salário</i>"
)
MSG_PERGUNTA_VALOR_INVESTIMENTO = (
    "💬 Qual foi o valor guardado/investido? Ex.: <i>investi 500,00 no Tesouro</i>"
)
MSG_NAO_E_REGISTRO = "🤔 {reason}"
MSG_CONFIRME_REGISTRO = "📝 <b>Confirme o registro:</b>"
LINHA_ENTRADA = "💰 Entrada: {descricao} · {valor} · {data}"
LINHA_INVESTIMENTO_SOMA = (
    "📈 Investimento: {local} · {valor} (somando aos {anterior} que já estão lá → {total})"
)
LINHA_INVESTIMENTO_NOVO = "📈 Investimento: {local} · {valor} (local novo)"
MSG_ENTRADA_REGISTRADA = "✅ <b>Entrada registrada!</b>"
MSG_INVESTIMENTO_REGISTRADO = "✅ <b>Investimento registrado!</b>"
MSG_RESUMO_MES = (
    "📊 Resumo de {mes}\n"
    "• Entradas: {entradas}\n"
    "• Saídas: {saidas}\n"
    "• Investido: {investido}\n"
    "• Saldo atual: {saldo}\n"
    "📈 Total investido {quando}: {total_ano}"
)
MSG_PRECISA_MODELO = (
    "📄 Para registrar entradas e valores guardados/investidos, preciso da planilha do modelo "
    "(abas Jan…Dez). Envie /criar_planilha para criar a sua a partir do modelo ou "
    "/trocar_planilha para escolher uma que já siga o modelo. Nada foi gravado."
)
MSG_INVESTIMENTOS_CHEIO = (
    "⚠️ A área <b>Quanto vou guardar/investir?</b> de {mes} já está cheia, com estes locais: "
    "{locais}. Não sobrou linha para <b>{local}</b>, então não gravei nada.\n\n"
    "Se o valor for para um desses locais, me mande de novo usando o mesmo nome."
)
MSG_ENTRADAS_CHEIO = (
    "⚠️ A área <b>Fontes de renda (entradas)</b> de {mes} já está cheia, então não gravei "
    "nada. Libere uma linha na planilha e me mande de novo."
)
MSG_REGISTRO_OUTRO_ANO = (
    "🗓️ A data desse registro é de <b>{ano}</b>, mas a planilha conectada é de "
    "<b>{ano_atual}</b>, então não gravei nada. Envie /trocar_planilha para usar a planilha "
    "de {ano}."
)
MSG_LEMBRETE_ENTRADAS = (
    "📥 Começou {mes}! Você tem alguma entrada para registrar este mês? É só me mandar, por "
    "exemplo: <i>recebi 5.000,00 de salário</i>."
)
MSG_CORRECAO_REGISTRO = (
    "🤔 Para mudar este registro, toque em ❌ Cancelar e me mande de novo com os dados certos. "
    "Se estiver tudo certo, toque em ✅ Confirmar."
)
MSG_REGISTRO_NAO_GRAVADO = "⚠️ Não consegui gravar este registro na planilha. Nada foi gravado."
MSG_CALLBACK_NAO_GRAVADO = "Não gravado: veja a mensagem"
