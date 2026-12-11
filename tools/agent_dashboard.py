"""Painel local para acompanhar os agentes executores (opencode + DeepSeek) em tempo real.

Uso (na raiz do repositório):
    python agent_dashboard.py [--root .] [--port 8765] [--runner-logs DIR ...] [--no-browser]

Layout esperado (todos configuráveis por flag):
    specs/tasks/Txx-*.md   spec com front matter (id, title, branch, depends_on) e `## Subtarefas`
    specs/done/Txx         marcador de task concluída
    specs/issues.json      {"Txx": <número da issue>}
    .agent/state/Txx.md    estado do executor (`## Subtarefas`, `## Revisões`, `## Próximo passo`)
    .agent/logs/Txx/session-N.jsonl   eventos do `opencode run --format json`
    .agent/logs/runner-Txx*.log       saída do runner (loop-manager)
Também lista as issues do GitHub via `gh issue list` (se o `gh` estiver instalado e logado).

Abre http://127.0.0.1:8765 com: progresso geral, uma ficha por task (subtarefas, etapa atual,
plano, revisões, última sessão), a atividade ao vivo do agente (arquivos lidos/editados,
comandos, testes, mensagens, tokens) e o log do runner. A página se atualiza sozinha.

Só LÊ arquivos do repositório; a única chamada externa é `gh issue list` (somente leitura,
com cache). Escuta apenas em 127.0.0.1.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HTML = Path(__file__).with_name("agent_dashboard.html")
# Definidos em configurar() a partir das flags.
ROOT = Path.cwd()
SPECS = DONE = STATE = LOGS = ISSUES = ROOT
GH_CACHE_SEGUNDOS = 60
_gh_cache: dict[str, Any] = {"ts": 0.0, "dados": None}


def configurar(args: argparse.Namespace) -> None:
    global ROOT, SPECS, DONE, STATE, LOGS, ISSUES
    ROOT = Path(args.root).resolve()
    SPECS = ROOT / args.specs
    DONE = ROOT / args.done
    STATE = ROOT / args.state
    LOGS = ROOT / args.logs
    ISSUES = ROOT / args.issues


ATIVO_SEGUNDOS = 180  # sessão com atividade nos últimos 3 min = agente trabalhando
MAX_EVENTOS = 60
MAX_LINHAS_RUNNER = 80


# ---------------------------------------------------------------- leitura dos arquivos


def _ler(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _front_matter(texto: str) -> tuple[dict[str, str], str]:
    """Front matter simples (`chave: valor`) e o corpo da spec."""
    if not texto.startswith("---"):
        return {}, texto
    partes = texto.split("---", 2)
    if len(partes) < 3:
        return {}, texto
    meta: dict[str, str] = {}
    for linha in partes[1].splitlines():
        if ":" in linha and not linha.startswith(" "):
            chave, _, valor = linha.partition(":")
            meta[chave.strip()] = valor.strip()
    return meta, partes[2]


def _secao(texto: str, titulo: str) -> str:
    """Conteúdo de uma seção `## <titulo...>` até a próxima `## `."""
    m = re.search(rf"^## {re.escape(titulo)}.*?$(.*?)(?=^## |\Z)", texto, re.M | re.S)
    return m.group(1).strip() if m else ""


def _titulo_secao(texto: str, prefixo: str) -> str:
    m = re.search(rf"^## ({re.escape(prefixo)}.*)$", texto, re.M)
    return m.group(1).strip() if m else ""


def _itens_numerados(secao: str) -> list[str]:
    return [m.group(1).strip() for m in re.finditer(r"^\s*\d+\.\s+(.+)$", secao, re.M)]


def _checklist(secao: str) -> list[dict[str, Any]]:
    itens = []
    for m in re.finditer(r"^- \[( |x|X)\]\s+(?:\d+\.\s+)?(.+)$", secao, re.M):
        itens.append({"texto": m.group(2).strip(), "feito": m.group(1).lower() == "x"})
    return itens


def _issues() -> dict[str, int]:
    try:
        return json.loads(_ler(ISSUES) or "{}")
    except json.JSONDecodeError:
        return {}


def _repo_url() -> str:
    try:
        url = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.search(r"github\.com[:/](.+?)(?:\.git)?$", url)
    return f"https://github.com/{m.group(1)}" if m else ""


def _git(*args: str) -> str:
    try:
        return subprocess.run(
            ["git", *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _gh_issues() -> dict[str, Any]:
    """Issues do GitHub (abertas + fechadas recentes), com cache para não gastar a API."""
    agora = time.time()
    if _gh_cache["dados"] is not None and agora - _gh_cache["ts"] < GH_CACHE_SEGUNDOS:
        return _gh_cache["dados"]
    try:
        r = subprocess.run(
            [
                "gh",
                "issue",
                "list",
                "--state",
                "all",
                "--limit",
                "100",
                "--json",
                "number,title,state,labels,url,updatedAt,assignees",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=20,
            encoding="utf-8",
        )
        if r.returncode != 0:
            dados = {"ok": False, "erro": (r.stderr or "gh falhou").strip()[:300], "itens": []}
        else:
            itens = [
                {
                    "numero": i["number"],
                    "titulo": i["title"],
                    "estado": i["state"].lower(),
                    "url": i["url"],
                    "atualizada": i.get("updatedAt", ""),
                    "labels": [lb["name"] for lb in i.get("labels") or []],
                    "responsaveis": [a["login"] for a in i.get("assignees") or []],
                }
                for i in json.loads(r.stdout or "[]")
            ]
            dados = {"ok": True, "erro": "", "itens": itens}
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        dados = {"ok": False, "erro": f"gh indisponível: {exc}"[:300], "itens": []}
    _gh_cache.update(ts=agora, dados=dados)
    return dados


_issue_cache: dict[int, tuple[float, dict[str, Any]]] = {}


def _gh_issue(numero: int) -> dict[str, Any]:
    """Issue completa (corpo em markdown + comentários), com cache de 60 s."""
    agora = time.time()
    if numero in _issue_cache and agora - _issue_cache[numero][0] < GH_CACHE_SEGUNDOS:
        return _issue_cache[numero][1]
    campos = "number,title,state,body,labels,author,createdAt,updatedAt,closedAt,url,comments"
    try:
        r = subprocess.run(
            ["gh", "issue", "view", str(numero), "--json", campos],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=20,
            encoding="utf-8",
        )
        if r.returncode != 0:
            return {"ok": False, "erro": (r.stderr or "gh falhou").strip()[:300]}
        i = json.loads(r.stdout)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        return {"ok": False, "erro": f"gh indisponível: {exc}"[:300]}
    dados = {
        "ok": True,
        "numero": i["number"],
        "titulo": i["title"],
        "estado": i["state"].lower(),
        "url": i["url"],
        "corpo": i.get("body") or "",
        "autor": (i.get("author") or {}).get("login", ""),
        "criada": i.get("createdAt", ""),
        "atualizada": i.get("updatedAt", ""),
        "fechada": i.get("closedAt") or "",
        "labels": [lb["name"] for lb in i.get("labels") or []],
        "comentarios": [
            {
                "autor": (c.get("author") or {}).get("login", ""),
                "data": c.get("createdAt", ""),
                "corpo": c.get("body") or "",
            }
            for c in i.get("comments") or []
        ],
    }
    _issue_cache[numero] = (agora, dados)
    return dados


# ---------------------------------------------------------------- eventos do opencode


def _resumo_ferramenta(tool: str, entrada: dict[str, Any]) -> str:
    caminho = entrada.get("filePath") or entrada.get("path") or ""
    if caminho:
        try:
            caminho = str(Path(caminho).resolve().relative_to(ROOT)).replace("\\", "/")
        except (ValueError, OSError):
            caminho = Path(caminho).name
    if tool in {"shell", "bash", "execute"}:
        return str(entrada.get("command") or entrada.get("cmd") or "")[:200]
    if tool in {"glob", "grep"}:
        alvo = entrada.get("pattern") or entrada.get("query") or ""
        return f"{alvo}  {caminho}".strip()
    return caminho or json.dumps(entrada, ensure_ascii=False)[:160]


ROTULOS = {
    "read": ("📖", "Lendo"),
    "edit": ("✏️", "Editando"),
    "write": ("📝", "Escrevendo"),
    "shell": ("⚙️", "Executando"),
    "bash": ("⚙️", "Executando"),
    "execute": ("⚙️", "Executando"),
    "glob": ("🔎", "Procurando arquivos"),
    "grep": ("🔎", "Buscando no código"),
}


def _classificar_comando(cmd: str) -> str:
    if "pytest" in cmd:
        return "Rodando testes"
    if "ruff" in cmd:
        return "Rodando lint"
    if cmd.startswith("git commit"):
        return "Commit"
    if cmd.startswith("git push"):
        return "Enviando para o GitHub"
    if cmd.startswith("gh issue comment"):
        return "Comentando na issue"
    return "Executando"


def _resultado_testes(saida: str) -> str:
    m = re.findall(r"(\d+ (?:passed|failed|error|errors)[^\n=]*)", saida)
    return m[-1].strip() if m else ""


def _ler_sessao(path: Path) -> dict[str, Any]:
    eventos: list[dict[str, Any]] = []
    tokens: dict[str, float] = {"entrada": 0, "saida": 0, "cache": 0, "custo": 0.0}
    inicio = fim = None
    for linha in _ler(path).splitlines():
        try:
            e = json.loads(linha)
        except json.JSONDecodeError:
            continue
        ts = e.get("timestamp")
        if isinstance(ts, (int, float)):
            inicio = ts if inicio is None else min(inicio, ts)
            fim = ts if fim is None else max(fim, ts)
        parte = e.get("part") or {}
        tipo = e.get("type")
        if tipo == "tool_use":
            tool = parte.get("tool", "?")
            estado = parte.get("state") or {}
            entrada = estado.get("input") or {}
            icone, rotulo = ROTULOS.get(tool, ("🛠️", tool))
            detalhe = _resumo_ferramenta(tool, entrada)
            extra = ""
            if tool in {"shell", "bash", "execute"}:
                rotulo = _classificar_comando(detalhe)
                if "pytest" in detalhe:
                    extra = _resultado_testes(str(estado.get("output") or ""))
            eventos.append(
                {
                    "ts": ts,
                    "tipo": "ferramenta",
                    "icone": icone,
                    "rotulo": rotulo,
                    "detalhe": detalhe,
                    "status": estado.get("status", ""),
                    "extra": extra,
                }
            )
        elif tipo == "text":
            texto = (parte.get("text") or "").strip()
            if texto:
                eventos.append({"ts": ts, "tipo": "texto", "icone": "💬", "detalhe": texto[:600]})
        elif tipo == "step_finish":
            t = parte.get("tokens") or {}
            tokens["entrada"] += int(t.get("input") or 0)
            tokens["saida"] += int(t.get("output") or 0) + int(t.get("reasoning") or 0)
            tokens["cache"] += int((t.get("cache") or {}).get("read") or 0)
            tokens["custo"] += float(parte.get("cost") or 0)
    return {
        "arquivo": path.name,
        "numero": int(re.search(r"session-(\d+)", path.name).group(1)),
        "inicio": inicio,
        "fim": fim,
        "modificado": path.stat().st_mtime,
        "eventos": eventos,
        "tokens": tokens,
    }


def _sessoes(task_id: str) -> list[Path]:
    pasta = LOGS / task_id
    arquivos = list(pasta.glob("session-*.jsonl")) if pasta.is_dir() else []
    return sorted(arquivos, key=lambda p: p.stat().st_mtime)


# ---------------------------------------------------------------- log do runner


def _logs_runner(task_id: str, extras: list[Path]) -> Path | None:
    candidatos: list[Path] = []
    for pasta in [LOGS, *extras]:
        if pasta.is_dir():
            candidatos += list(pasta.glob(f"runner-{task_id}*.log"))
    return max(candidatos, key=lambda p: p.stat().st_mtime) if candidatos else None


def _ler_log(path: Path | None) -> list[str]:
    if path is None:
        return []
    linhas = _ler(path).splitlines()
    return linhas[-MAX_LINHAS_RUNNER:]


# ---------------------------------------------------------------- montagem do status


def _status_task(
    spec: Path, issues: dict[str, int], repo: str, extras: list[Path], agora: float
) -> dict[str, Any]:
    meta, corpo = _front_matter(_ler(spec))
    task_id = meta.get("id") or spec.name.split("-")[0]
    plano = _itens_numerados(_secao(corpo, "Subtarefas"))
    estado_txt = _ler(STATE / f"{task_id}.md")
    subtarefas = _checklist(_secao(estado_txt, "Subtarefas")) if estado_txt else []
    if not subtarefas:
        subtarefas = [{"texto": t, "feito": False} for t in plano]
    revisoes = _checklist(_secao(estado_txt, "Revisões"))
    concluida = (DONE / task_id).exists()
    if concluida:
        for s in subtarefas:
            s["feito"] = True

    sessoes_paths = _sessoes(task_id)
    ultima = _ler_sessao(sessoes_paths[-1]) if sessoes_paths else None
    tokens_total: dict[str, float] = {"entrada": 0, "saida": 0, "cache": 0, "custo": 0.0}
    for p in sessoes_paths:
        for k, v in _ler_sessao(p)["tokens"].items():
            tokens_total[k] += v

    log_path = _logs_runner(task_id, extras)
    runner = _ler_log(log_path)
    runner_ativo = bool(
        log_path
        and agora - log_path.stat().st_mtime < 30 * 60
        and runner
        and not re.search(r"aceita|Traceback|desist|esgot|falhou", runner[-1])
    )
    trabalhando = bool(ultima and agora - ultima["modificado"] < ATIVO_SEGUNDOS)

    if concluida and not runner_ativo:
        status = "concluida"
    elif trabalhando or runner_ativo:
        status = "executando"
    elif any(not r["feito"] for r in revisoes):
        status = "correcao"
    elif sessoes_paths:
        status = "parada"
    else:
        status = "pendente"

    feitas = sum(s["feito"] for s in subtarefas)
    pendentes_rev = [r for r in revisoes if not r["feito"]]
    atual = next((s["texto"] for s in subtarefas if not s["feito"]), None)
    if status in {"executando", "correcao"} and pendentes_rev:
        atual = "Correção da revisão: " + pendentes_rev[0]["texto"]
    total = max(len(subtarefas), 1)
    progresso = 100 if concluida else round(100 * feitas / total)

    numero_issue = issues.get(task_id)
    return {
        "id": task_id,
        "titulo": meta.get("title", spec.stem),
        "branch": meta.get("branch", ""),
        "depende": meta.get("depends_on", ""),
        "issue": numero_issue,
        "issue_url": f"{repo}/issues/{numero_issue}" if repo and numero_issue else "",
        "status": status,
        "progresso": progresso,
        "subtarefas": subtarefas,
        "atual": atual,
        "plano": plano,
        "revisoes": revisoes,
        "ultima_sessao_titulo": _titulo_secao(estado_txt, "Última sessão"),
        "ultima_sessao": _secao(estado_txt, "Última sessão"),
        "proximo_passo": _secao(estado_txt, "Próximo passo"),
        "sessoes": len(sessoes_paths),
        "tokens": tokens_total,
        "atividade": (ultima["eventos"][-MAX_EVENTOS:] if ultima else []),
        "sessao_atual": (
            {
                "numero": ultima["numero"],
                "inicio": ultima["inicio"],
                "fim": ultima["fim"],
                "tokens": ultima["tokens"],
            }
            if ultima
            else None
        ),
        "runner_log": runner,
        "ordem": spec.name,
    }


def coletar(extras: list[Path]) -> dict[str, Any]:
    agora = time.time()
    issues = _issues()
    repo = _repo_url()
    tasks = [_status_task(p, issues, repo, extras, agora) for p in sorted(SPECS.glob("*.md"))]
    gh = _gh_issues()
    estado_issue = {i["numero"]: i["estado"] for i in gh["itens"]}
    for t in tasks:
        t["issue_estado"] = estado_issue.get(t["issue"], "")
    tasks.sort(key=lambda t: int(re.sub(r"\D", "", t["id"]) or 0))
    contagem: dict[str, int] = {}
    for t in tasks:
        contagem[t["status"]] = contagem.get(t["status"], 0) + 1
    return {
        "agora": agora,
        "repo": repo,
        "branch": _git("branch", "--show-current"),
        "ultimo_commit": _git("log", "-1", "--format=%h %s (%cr)"),
        "contagem": contagem,
        "total": len(tasks),
        "concluidas": contagem.get("concluida", 0),
        "tasks": tasks,
        "issues": gh,
        "custo_total": sum(t["tokens"]["custo"] for t in tasks),
    }


# ---------------------------------------------------------------- servidor


def _handler(extras: list[Path]) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 (API do http.server)
            if self.path.startswith("/api/status"):
                corpo = json.dumps(coletar(extras), ensure_ascii=False).encode("utf-8")
                tipo = "application/json; charset=utf-8"
            elif self.path.startswith("/api/issue"):
                m = re.search(r"[?&]n=(\d+)", self.path)
                if not m:
                    self.send_error(400)
                    return
                dados = _gh_issue(int(m.group(1)))
                corpo = json.dumps(dados, ensure_ascii=False).encode("utf-8")
                tipo = "application/json; charset=utf-8"
            elif self.path in {"/", "/index.html"}:
                corpo = HTML.read_bytes()
                tipo = "text/html; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", tipo)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def log_message(self, *_args: Any) -> None:
            return

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description="Painel dos agentes executores")
    parser.add_argument("--root", default=".", help="raiz do repositório (padrão: pasta atual)")
    parser.add_argument("--specs", default="specs/tasks", help="pasta das specs das tasks")
    parser.add_argument("--done", default="specs/done", help="pasta dos marcadores de concluída")
    parser.add_argument("--state", default=".agent/state", help="pasta do estado dos executores")
    parser.add_argument("--logs", default=".agent/logs", help="pasta dos logs (sessões e runner)")
    parser.add_argument("--issues", default="specs/issues.json", help="mapa task → issue")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--runner-logs",
        action="append",
        default=[],
        help="pasta extra com arquivos runner-Txx*.log (além de .agent/logs)",
    )
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    configurar(args)
    extras = [Path(p) for p in args.runner_logs]
    server = ThreadingHTTPServer(("127.0.0.1", args.port), _handler(extras))
    url = f"http://127.0.0.1:{args.port}"
    print(f"Painel dos agentes em {url} (Ctrl+C para sair)")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
