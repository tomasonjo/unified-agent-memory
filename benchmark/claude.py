"""Starts Claude Code: the sessions of a repetition, and single questions to a model."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

METER = Path(__file__).parent / "meter"
MEMORY_SERVER = "plugin_unified-agent-memory_memory"   # the installed plugin's name for it
SESSION_SECONDS = 900
HOOK_RESULTS = ("hook_success", "hook_system_message", "hook_blocking_error")     # what a hook that works leaves
# Not passed on: the reader's own memory settings, and what tells a `claude` that another
# one started it.
PRIVATE = re.compile(r"UAM_|NEO4J_|SALES_|BENCHMARK_|CLAUDECODE$|CLAUDE_(PID|EFFORT|PROJECT_DIR|JOB_DIR)$"
                     r"|CLAUDE_CODE_(SESSION|CHILD|HOST|MESSAGING|TERMINAL)")
# The sales data, read only, as plugins/renewal-analysis/mcp.json connects it. Claude Code
# fills in ${...} from its environment, so no password is in a file or on a command line.
SALES_SERVER = {
    "type": "stdio", "command": "uv",
    "args": ["run", "--no-project", "--with", "neo4j-mcp-server>=1.6,<2", "python", "-m", "neo4j_mcp_server"],
    "env": {"NEO4J_MCP_URI": "${SALES_URI}", "NEO4J_MCP_USERNAME": "${SALES_USERNAME}",
            "NEO4J_MCP_PASSWORD": "${SALES_PASSWORD}", "NEO4J_MCP_DATABASE": "${SALES_DATABASE}",
            "NEO4J_MCP_READ_ONLY": "true", "NEO4J_MCP_TELEMETRY": "false"}}


class Unusable(Exception):
    """A session failed for a reason outside the experiment. The repetition is run again."""


def program() -> str | None:
    path = os.pathsep.join(p for p in os.environ["PATH"].split(os.pathsep) if Path(p) != METER)
    return shutil.which("claude", path=path)


def version() -> str:
    return subprocess.run([program(), "--version"], capture_output=True, text=True).stdout.split(" ")[0].strip()


def environment(calls: Path | str = os.devnull, **more) -> dict:
    env = {k: v for k, v in os.environ.items() if not PRIVATE.match(k)}
    env.update(PATH=f"{METER}{os.pathsep}{env['PATH']}", BENCHMARK_CLAUDE=program(), BENCHMARK_CALLS=str(calls),
               CLAUDE_CODE_DISABLE_AUTO_MEMORY="1")    # Claude Code's own memory is off in every setup
    return {**env, **more}


def tokens(usage: dict | None) -> int:
    return sum((usage or {}).get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens",
                                                   "cache_read_input_tokens", "output_tokens"))


def run(command: list[str], prompt: str, cwd, env: dict, seconds: int) -> dict:
    try:
        done = subprocess.run([program(), "-p", "--output-format", "json", "--strict-mcp-config", *command],
                              input=prompt, cwd=cwd, env=env, capture_output=True, text=True, timeout=seconds)
        out = json.loads(done.stdout)
    except subprocess.TimeoutExpired:
        raise Unusable(f"claude took over {seconds} s") from None
    except ValueError:
        raise Unusable(f"claude exited {done.returncode}: {done.stdout[:300]}{done.stderr[:300]}") from None
    if out.get("is_error"):
        raise Unusable(f"claude failed: {str(out.get('result'))[:300]}")
    return out


def ask(prompt: str, system: str, model: str = "sonnet") -> tuple[str, float]:
    """One question to a model without tools: the answer and its cost."""
    out = run(["--model", model, "--setting-sources", "", "--tools", "", "--no-session-persistence",
               "--system-prompt", system], prompt, tempfile.gettempdir(), environment(), 300)
    return out.get("result") or "", out.get("total_cost_usd") or 0


def session(prompt: str, *, cwd: Path, project: Path, speaker: str, model: str, env: dict, plugin: Path | None,
            resume: str | None) -> dict:
    """One session, or one more turn of the session ``resume``. It sees no settings of the
    reader: --setting-sources leaves out their settings, plugins and CLAUDE.md, and
    --strict-mcp-config their MCP servers."""
    servers, allowed = {"sales": SALES_SERVER}, ["mcp__sales", "Write(./**)", "Edit(./**)"]
    more = []
    if plugin:
        servers[MEMORY_SERVER] = {"type": "stdio", "command": "uv",
                                  "args": ["run", "--script", str(plugin / "mcp/server.py")]}
        allowed.append("mcp__" + MEMORY_SERVER)
        more += ["--plugin-dir", str(plugin)]
    if cwd != project:        # one team's folder: the project's notes are in reach as well
        more += ["--add-dir", str(project)]
        allowed.append(f"Edit(/{project}/NOTES.md)")
    if resume:
        more += ["--resume", resume]
    return run(["--model", model, "--setting-sources", "project,local",
                "--mcp-config", json.dumps({"mcpServers": servers}), "--append-system-prompt", speaker, *more,
                "--allowedTools", *allowed, "--disallowedTools", "Bash", "Agent", "WebFetch", "WebSearch"],
               prompt, cwd, env, SESSION_SECONDS)


def transcripts(cwd: Path) -> Path:
    """The folder in which Claude Code keeps the sessions of a working folder."""
    config = Path(os.getenv("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    return config / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(cwd))


def read_transcript(path: Path, project: Path, prompt: str, resumed: bool) -> dict:
    """What one turn did: calls, failed calls and hooks, reads outside the project, and how much
    memory the agent received, by a hook, a memory tool, or a notes file."""
    facts = {"calls": 0, "failed_calls": 0, "failed_hooks": 0, "outside_reads": 0,
             "memory_calls": 0, "memory_chars": 0, "errors": []}
    uses, started = {}, not resumed
    for line in path.read_text().splitlines():
        row = json.loads(line)
        content = (row.get("message") or {}).get("content")
        if not started:           # the earlier turns of a resumed session
            said = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False).replace('\\"', '"')
            started = row.get("type") == "user" and prompt[:60] in said
            continue
        attached = row.get("attachment") or {}
        kind = str(attached.get("type"))
        if kind == "hook_additional_context":
            text = attached.get("content") or ""
            facts["memory_chars"] += len(text if isinstance(text, str) else "\n".join(text))
        elif attached.get("exitCode") or kind.startswith("hook_") and kind not in HOOK_RESULTS:
            facts["failed_hooks"] += 1
        for part in content if isinstance(content, list) else []:
            if part.get("type") == "tool_use":
                uses[part["id"]] = part
                facts["calls"] += 1
            elif part.get("type") == "tool_result":
                read_result(facts, uses.get(part.get("tool_use_id")) or {}, part, project)
    return facts


def read_result(facts: dict, use: dict, part: dict, project: Path) -> None:
    tool, given, body = str(use.get("name")), use.get("input") or {}, part.get("content")
    text = body if isinstance(body, str) else "\n".join(str(p.get("text", "")) for p in body or [])
    if part.get("is_error"):
        facts["failed_calls"] += 1
        facts["errors"].append(f"{tool}: {text[:160]}")
    where, reads = str(given.get("file_path") or given.get("path") or ""), tool in ("Read", "Grep", "Glob")
    if reads and not part.get("is_error") and (
            ".." in json.dumps(given) or where.startswith("/") and not where.startswith(str(project))):
        facts["outside_reads"] += 1
    if MEMORY_SERVER in tool or tool in ("Read", "Grep") and re.search(r"NOTES\.md|notes/", json.dumps(given)):
        facts["memory_calls"] += 1
        facts["memory_chars"] += len(text)
