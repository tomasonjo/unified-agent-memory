#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10,<3.15"
# dependencies = ["litellm>=1.0", "tenacity>=8.0", "fastembed>=0.4"]
# ///
"""LLM access for Unified Agent Memory's background agents.

The interactive session already has a model; this module is not for it.
It serves the plugin's background jobs, the ones hooks kick off around
the session: memory extraction at stop, consolidation of what
accumulated, and similar work that needs a completion of its own
without touching the conversation.

One entry point, :func:`llm_complete`, behind one backend knob
(``UAM_LLM_BACKEND``):

- ``claude-cli`` (default): spawns headless Claude Code (``claude -p``),
  which authenticates exactly like the interactive session that
  triggered the hook, so the subscription login already on the machine
  pays for the call and there is nothing to set up. Runs Haiku by
  default (``UAM_CLAUDE_CLI_MODEL`` overrides) so background calls stay
  quick and cheap. The spawned session carries the
  ``UAM_IN_LLM_SUBPROCESS`` sentinel so this plugin's own hooks no-op
  inside it instead of capturing the nested session or recursing.
- ``litellm``: the escape hatch to every other provider.
  ``UAM_LLM_MODEL`` is a LiteLLM model string, authenticated by the
  matching provider key (``OPENAI_API_KEY`` and so on), which LiteLLM
  reads from the environment itself. Anthropic model strings can still
  run on the subscription: the helper reads a fresh Claude Code OAuth
  token from the platform credential store (Keychain on macOS,
  libsecret on Linux, ``CLAUDE_CODE_OAUTH_TOKEN`` as a headless
  fallback) and passes it as the call-scoped ``api_key``, falling back
  to ``ANTHROPIC_API_KEY``, and degrading to headless ``claude -p``
  when neither is usable.

Retrieval embeddings are separate from completions, because headless
Claude Code has no embeddings endpoint. :func:`embed_texts` uses the model
named by ``UAM_EMBEDDING_MODEL``, whatever the backend:

- unset, or ``local``: ``BAAI/bge-small-en-v1.5`` (384 dimensions), run on
  this machine by fastembed. Nothing leaves the machine and no key is
  needed; the model files (about 70 MB) download once into the plugin's
  data directory. ``local/<name>`` picks another fastembed model.
- any other value: a LiteLLM model string, such as
  ``openai/text-embedding-3-small``, paid for by its provider key.
- ``off``: no embeddings. :func:`embeddings_ready` is false and retrieval
  stays on fulltext search.

Vectors from different models do not compare, so a graph keeps to the
model it started with; after a change, the stored vectors need
re-embedding.

The module mirrors the sister meta-knowledge-graph project's design and
imports with the standard library alone; litellm is imported lazily
inside the backend that needs it. Runnable directly for a smoke test:

    uv run --script hooks/llm.py "Reply with one word: ready"
"""

from __future__ import annotations

import base64
import binascii
import getpass
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

HOOK_DIR = Path(__file__).resolve().parent
if str(HOOK_DIR) not in sys.path:
    sys.path.insert(0, str(HOOK_DIR))

from common import LLM_SUBPROCESS_SENTINEL  # noqa: E402

DEFAULT_LLM_MODEL = "anthropic/claude-haiku-4-5"
DEFAULT_CLAUDE_CLI_MODEL = "haiku"
DEFAULT_CLAUDE_CLI_TIMEOUT = 300.0
DEFAULT_NUM_RETRIES = 2
EMBEDDING_TIMEOUT_SECONDS = 10.0
# ``local/<fastembed model name>`` runs on this machine; anything else is a
# LiteLLM model string.
LOCAL_EMBEDDING_PREFIX = "local/"
DEFAULT_EMBEDDING_MODEL = LOCAL_EMBEDDING_PREFIX + "BAAI/bge-small-en-v1.5"
EMBEDDINGS_OFF = ("off", "none", "false", "0")

CLAUDE_CODE_CREDENTIAL_SERVICE = "Claude Code-credentials"
OAUTH_TOKEN_PREFIX = "sk-ant-oat"
OAUTH_READ_TIMEOUT_SECONDS = 5
OAUTH_EXPIRY_GRACE_SECONDS = 60


def llm_backend() -> str:
    """``claude-cli`` (default) or ``litellm``; anything unrecognised
    means claude-cli, the backend that needs no configuration."""
    explicit = (os.getenv("UAM_LLM_BACKEND") or "").strip().lower()
    if explicit == "litellm":
        return "litellm"
    return "claude-cli"


def llm_model() -> str:
    return os.getenv("UAM_LLM_MODEL") or DEFAULT_LLM_MODEL


def num_retries() -> int:
    try:
        return max(0, int(os.getenv("UAM_LLM_NUM_RETRIES", DEFAULT_NUM_RETRIES)))
    except ValueError:
        return DEFAULT_NUM_RETRIES


def embedding_model() -> str:
    """The embedding model from ``UAM_EMBEDDING_MODEL``; empty when turned off.

    Unset or ``local`` means the default local model. ``local/<name>``
    names another fastembed model, ``off`` turns embeddings off, and
    anything else is a LiteLLM model string.
    """
    value = (os.getenv("UAM_EMBEDDING_MODEL") or "").strip()
    if not value or value.lower() == "local":
        return DEFAULT_EMBEDDING_MODEL
    if value.lower() in EMBEDDINGS_OFF:
        return ""
    return value


def embeddings_ready() -> bool:
    """True unless embeddings are turned off.

    Without them, retrieval runs on fulltext alone and the memory tools
    keep the same row contract. The claude-cli backend has no embeddings
    endpoint, so a model here runs either on this machine or through
    LiteLLM and its provider key.
    """
    return bool(embedding_model())


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Embed ``texts`` with the configured model, one vector per text."""
    model = embedding_model()
    if model.startswith(LOCAL_EMBEDDING_PREFIX):
        return _embed_local(model[len(LOCAL_EMBEDDING_PREFIX):], texts)
    os.environ.setdefault("LITELLM_MODE", "PRODUCTION")
    import litellm

    response = litellm.embedding(
        model=model, input=texts, timeout=EMBEDDING_TIMEOUT_SECONDS
    )
    vectors = []
    for item in response.data:
        vector = item["embedding"] if isinstance(item, dict) else item.embedding
        vectors.append([float(value) for value in vector])
    return vectors


_local_models: dict = {}


def _embed_local(name: str, texts: list[str]) -> list[list[float]]:
    """Embed on this machine with fastembed, which runs the model on ONNX.

    The model is loaded once per process and its files are kept under the
    plugin's data directory: fastembed's own default is a temporary
    directory, which a reboot can clear.
    """
    model = _local_models.get(name)
    if model is None:
        from fastembed import TextEmbedding

        from common import data_dir

        cache = data_dir() / "models"
        cache.mkdir(parents=True, exist_ok=True)
        model = _local_models[name] = TextEmbedding(model_name=name, cache_dir=str(cache))
    return [[float(value) for value in vector] for vector in model.embed(texts)]


def completion_model() -> str:
    """The model background completions run on, as recorded beside their output."""
    if llm_backend() == "claude-cli":
        cli_model = (os.getenv("UAM_CLAUDE_CLI_MODEL") or DEFAULT_CLAUDE_CLI_MODEL).strip()
        return f"claude-cli/{cli_model}"
    return llm_model()


def llm_complete(
    messages: list[dict[str, str]],
    *,
    model: str | None = None,
    max_tokens: int | None = None,
) -> str:
    """Single entry point for hook LLM calls.

    Takes chat-style messages, dispatches to the configured backend, and
    returns the response text; callers keep their own post-processing.
    ``max_tokens`` is the output allowance on the litellm backend; headless
    Claude Code uses the model's own limit.
    """
    if llm_backend() == "claude-cli":
        return _complete_claude_cli(messages)
    return _complete_litellm(messages, model, max_tokens)


# --- litellm backend ---------------------------------------------------------


def _complete_litellm(
    messages: list[dict[str, str]], model: str | None, max_tokens: int | None = None
) -> str:
    model_name = model or llm_model()
    api_key = _anthropic_subscription_token(model_name)

    # An Anthropic model with no readable subscription token and no
    # explicit key would only fail inside litellm. The claude-cli
    # backend still works there, because the CLI refreshes its own
    # OAuth token, so degrade to it instead of erroring; as a side
    # effect the refreshed token makes the next litellm call direct.
    if (
        _is_anthropic_model(model_name)
        and not api_key
        and not _has_explicit_anthropic_auth()
        and shutil.which("claude")
    ):
        print(
            "[llm] no usable subscription token or Anthropic key; "
            "falling back to headless claude",
            file=sys.stderr,
        )
        return _complete_claude_cli(messages)

    # litellm auto-loads a .env on first import in its default DEV mode,
    # which would reintroduce exactly the project-file leak the canonical
    # env file exists to close; pin PRODUCTION so the environment the
    # hooks loaded is the one the call sees.
    os.environ.setdefault("LITELLM_MODE", "PRODUCTION")
    import litellm

    kwargs: dict = {
        "model": model_name,
        "messages": messages,
        "num_retries": num_retries(),
    }
    if api_key:
        kwargs["api_key"] = api_key
    if max_tokens:
        kwargs["max_tokens"] = max_tokens
    response = litellm.completion(**kwargs)
    return response.choices[0].message.content or ""


def _has_explicit_anthropic_auth() -> bool:
    return any(
        os.environ.get(key)
        for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
    )


def _is_anthropic_model(model: str) -> bool:
    normalized = model.strip().lower()
    return normalized.startswith(("anthropic/", "anthropic_text/", "claude-"))


def _anthropic_subscription_token(model: str) -> str | None:
    """Call-scoped ``api_key`` override, when the subscription should pay.

    Anthropic models prefer the logged-in Claude Code subscription, so a
    fresh OAuth token is read at call time. Returning ``None`` lets
    LiteLLM fall back to the provider key in the environment, which is
    also the whole story for non-Anthropic models.
    """
    if not _is_anthropic_model(model):
        return None
    return _read_claude_oauth_token()


def _read_claude_oauth_token() -> str | None:
    for raw in _oauth_payload_candidates():
        token = _parse_oauth_payload(raw)
        if token:
            return token
    return None


def _oauth_payload_candidates() -> Iterator[str]:
    """Raw credential payloads, most authoritative first.

    The platform credential store wins because Claude Code refreshes the
    token in place there; the environment variable remains a fallback
    for headless machines with no keychain or libsecret entry.
    """
    if sys.platform == "darwin":
        account = getpass.getuser()
        for cmd in (
            ["security", "find-generic-password",
             "-s", CLAUDE_CODE_CREDENTIAL_SERVICE, "-a", account, "-w"],
            ["security", "find-generic-password",
             "-s", CLAUDE_CODE_CREDENTIAL_SERVICE, "-w"],
        ):
            out = _run_quiet(cmd)
            if out:
                yield out
    elif sys.platform.startswith("linux") and shutil.which("secret-tool"):
        out = _run_quiet(
            ["secret-tool", "lookup",
             "service", CLAUDE_CODE_CREDENTIAL_SERVICE,
             "account", getpass.getuser()]
        )
        if out:
            yield out
    env_token = os.getenv("CLAUDE_CODE_OAUTH_TOKEN")
    if env_token:
        yield env_token


def _run_quiet(cmd: list[str]) -> str | None:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=OAUTH_READ_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    out = proc.stdout.strip()
    return out if proc.returncode == 0 and out else None


def _parse_oauth_payload(raw: str) -> str | None:
    """Extract a usable access token from one credential payload.

    Accepts both shapes the sources produce: the credential store's JSON
    envelope with ``claudeAiOauth.accessToken``, and a bare token string.
    Expired tokens are rejected here so the caller simply tries the next
    source.
    """
    value = raw.strip()
    if not value:
        return None
    try:
        payload = json.loads(value)
    except json.JSONDecodeError:
        token = value.removeprefix("Bearer ").strip()
        if not _looks_like_oauth_token(token):
            return None
        return None if _is_expired(_jwt_exp_seconds(token)) else token
    oauth = payload.get("claudeAiOauth") if isinstance(payload, dict) else None
    if not isinstance(oauth, dict):
        return None
    token = oauth.get("accessToken")
    if not isinstance(token, str) or not _looks_like_oauth_token(token):
        return None
    expires_at = _expires_at_seconds(oauth.get("expiresAt"))
    if expires_at is None:
        expires_at = _jwt_exp_seconds(token)
    return None if _is_expired(expires_at) else token


def _looks_like_oauth_token(token: str) -> bool:
    return token.startswith(OAUTH_TOKEN_PREFIX) or len(token.split(".")) == 3


def _expires_at_seconds(value) -> float | None:
    if not isinstance(value, (int, float)):
        return None
    # The credential JSON stores milliseconds; JWT exp stores seconds.
    return float(value) / 1000 if value > 10_000_000_000 else float(value)


def _jwt_exp_seconds(token: str) -> float | None:
    parts = token.split(".")
    if len(parts) != 3:
        return None
    payload = parts[1]
    payload += "=" * (-len(payload) % 4)
    try:
        decoded = base64.urlsafe_b64decode(payload.encode("ascii"))
        data = json.loads(decoded.decode("utf-8"))
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError):
        return None
    exp = data.get("exp") if isinstance(data, dict) else None
    return float(exp) if isinstance(exp, (int, float)) else None


def _is_expired(expires_at: float | None) -> bool:
    return expires_at is not None and expires_at + OAUTH_EXPIRY_GRACE_SECONDS < time.time()


# --- claude-cli backend ------------------------------------------------------


def _claude_cli_env() -> dict[str, str]:
    """Environment for the spawned ``claude -p``.

    Sets the recursion sentinel so this plugin's own hooks no-op in the
    nested session, and clears competing Anthropic credentials so the
    subscription login wins the auth precedence chain;
    ``ANTHROPIC_API_KEY`` would otherwise take priority in ``-p`` mode.
    ``CLAUDE_CODE_OAUTH_TOKEN`` is kept.
    """
    env = os.environ.copy()
    env[LLM_SUBPROCESS_SENTINEL] = "1"
    for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
        env.pop(key, None)
    return env


# A completion needs no tools, no MCP servers, and no saved session: without
# these, every background call would start the machine's MCP servers (this
# plugin's own among them), could wander off reading files, and would leave
# a resumable session behind. Hooks are off as well: another plugin's or the
# user's own SessionStart hook would add its text to every background call,
# and this plugin's hooks would start a process per event only to find the
# sentinel and exit. Only hooks are turned off, not the settings files, since
# a login can be configured there. Older CLIs that lack a flag get a second
# try without them.
CLAUDE_CLI_COMPLETION_FLAGS = [
    "--settings",
    '{"disableAllHooks": true}',
    "--tools",
    "",
    "--strict-mcp-config",
    "--no-session-persistence",
]


def _complete_claude_cli_once(messages: list[dict[str, str]]) -> str:
    """One completion through the harness's headless agent.

    System messages replace the default Claude Code prompt (the coding
    agent persona is not wanted here); the rest is piped via stdin,
    which is robust for large inputs where argument length is capped.
    Returns the ``result`` text from the ``--output-format json``
    envelope. Deliberately not run with ``--bare``: bare mode never
    reads OAuth or the keychain, which would defeat subscription auth.
    """
    system = "\n\n".join(
        m["content"]
        for m in messages
        if m.get("role") == "system" and m.get("content")
    )
    user = "\n\n".join(
        m["content"]
        for m in messages
        if m.get("role") != "system" and m.get("content")
    )
    cmd = ["claude", "-p", "--output-format", "json"]
    if system:
        cmd += ["--system-prompt", system]
    # Haiku by default: a hook's background completion should stay quick
    # and cheap on the subscription; UAM_CLAUDE_CLI_MODEL raises it.
    model = (os.getenv("UAM_CLAUDE_CLI_MODEL") or DEFAULT_CLAUDE_CLI_MODEL).strip()
    if model:
        cmd += ["--model", model]
    timeout = float(
        os.getenv("UAM_CLAUDE_CLI_TIMEOUT") or DEFAULT_CLAUDE_CLI_TIMEOUT
    )

    def run(args: list[str]) -> subprocess.CompletedProcess:
        # The CLI reads and writes UTF-8. Text mode without an encoding
        # would use the ANSI code page on Windows, which cannot encode
        # every character a transcript holds.
        return subprocess.run(
            args,
            input=user,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            env=_claude_cli_env(),
            cwd=tempfile.gettempdir(),
            timeout=timeout,
        )

    proc = run(cmd + CLAUDE_CLI_COMPLETION_FLAGS)
    if proc.returncode != 0 and "unknown option" in (proc.stderr or "").lower():
        proc = run(cmd)
    if proc.returncode != 0:
        # Auth and API failures arrive as a JSON envelope on stdout with
        # an empty stderr, so mine the envelope for the actual reason.
        detail = (proc.stderr or "").strip()
        if not detail:
            try:
                detail = str(json.loads(proc.stdout).get("result") or "").strip()
            except (json.JSONDecodeError, AttributeError):
                detail = (proc.stdout or "").strip()
        raise RuntimeError(f"claude -p exited {proc.returncode}: {detail[:300]}")
    envelope = json.loads(proc.stdout)
    # An error can also come back as a result, with a zero exit; its text
    # is the error message, not a completion.
    if envelope.get("is_error"):
        raise RuntimeError(f"claude -p failed: {str(envelope.get('result'))[:300]}")
    return envelope.get("result") or ""


def _complete_claude_cli(messages: list[dict[str, str]]) -> str:
    """:func:`_complete_claude_cli_once` with retries and backoff."""
    retries = num_retries()
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            return _complete_claude_cli_once(messages)
        except (
            RuntimeError,
            OSError,
            subprocess.TimeoutExpired,
            json.JSONDecodeError,
        ) as exc:
            last_exc = exc
            if attempt == retries:
                break
            time.sleep(2**attempt)
    assert last_exc is not None
    raise last_exc


if __name__ == "__main__":
    from common import load_env

    load_env()
    prompt = sys.argv[1] if len(sys.argv) > 1 else "Reply with one word: ready"
    print(llm_complete([{"role": "user", "content": prompt}]))
