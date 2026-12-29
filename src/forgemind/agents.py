"""Agent provider registry, dispatch and supervision (app prototype).

Compliance boundary: providers are reached only through their official
APIs with the operator's own API key (or a local Ollama instance, or an
OpenAI-compatible relay the operator explicitly configured with that
relay's own key). Consumer subscriptions and web sessions are never
reused: no cookies are read, copied or replayed, and no login page is
embedded to capture a session. Meta's Muse product has no public
third-party API for this, so it is registered as an external link only;
ForgeMind's internal Muse controller is the assistant that assigns and
supervises work across the providers below.

Keys come from environment variables (injected by the operator or an OS
keychain helper) and are never stored, logged, returned to the browser,
or sent to any provider other than their own.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

MAX_PROMPT_BYTES = 64 * 1024
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
DEFAULT_TIMEOUT = 60.0


class AgentError(RuntimeError):
    """Safe, secret-free provider failure."""


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    kind: str  # openai | anthropic | gemini | ollama | relay | external
    endpoint: str
    key_env: str | None
    model_env: str
    default_model: str
    auth: str
    console_url: str


PROVIDERS: tuple[Provider, ...] = (
    Provider(
        "openai", "OpenAI (GPT)", "openai", "https://api.openai.com/v1/responses",
        "OPENAI_API_KEY", "FORGEMIND_OPENAI_MODEL", "gpt-5-mini",
        "Official API key (separate API billing; ChatGPT subscription is not an API credential)",
        "https://platform.openai.com/api-keys",
    ),
    Provider(
        "anthropic", "Anthropic (Claude)", "anthropic", "https://api.anthropic.com/v1/messages",
        "ANTHROPIC_API_KEY", "FORGEMIND_ANTHROPIC_MODEL", "claude-sonnet-4-5",
        "Official API key (Claude.ai subscription is separate from the API)",
        "https://console.anthropic.com/settings/keys",
    ),
    Provider(
        "gemini", "Google (Gemini)", "gemini",
        "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        "GEMINI_API_KEY", "FORGEMIND_GEMINI_MODEL", "gemini-2.5-flash",
        "Google AI Studio API key (consumer Gemini subscription is not API access)",
        "https://aistudio.google.com/apikey",
    ),
    Provider(
        "ollama", "Ollama (local)", "ollama", "http://127.0.0.1:11434/api/chat",
        None, "FORGEMIND_OLLAMA_MODEL", "llama3.1",
        "Local instance on loopback, no key; do not expose it to a network",
        "https://ollama.com/download",
    ),
    Provider(
        "relay", "OpenAI-compatible relay", "relay", "",
        "FORGEMIND_RELAY_API_KEY", "FORGEMIND_RELAY_MODEL", "",
        "Relay's own key + FORGEMIND_RELAY_BASE_URL (https, or http on loopback); "
        "the relay can see data sent to it and never receives other providers' keys",
        "",
    ),
    Provider(
        "muse", "Muse (Meta)", "external", "",
        None, "FORGEMIND_MUSE_MODEL", "",
        "No public third-party API: open the official Muse product; "
        "ForgeMind cannot log in as you or call it programmatically",
        "",  # official product entry is the operator's own app
    ),
)

_BY_ID = {p.id: p for p in PROVIDERS}


def provider(provider_id: str) -> Provider:
    try:
        return _BY_ID[provider_id]
    except KeyError:
        raise AgentError(f"unknown provider: {provider_id}") from None


def _model(p: Provider, env) -> str:
    return (env.get(p.model_env) or p.default_model).strip()


def _configured(p: Provider, env) -> bool:
    if p.kind == "external":
        return False
    if p.kind == "ollama":
        return True
    if p.kind == "relay":
        return bool(env.get(p.key_env) and env.get("FORGEMIND_RELAY_BASE_URL")
                    and _model(p, env))
    return bool(env.get(p.key_env))


def status(env=None) -> list[dict]:
    """Provider status for the assistant panel. Contains no secrets."""
    env = os.environ if env is None else env
    return [
        {
            "id": p.id, "name": p.name, "kind": p.kind,
            "configured": _configured(p, env),
            "model": _model(p, env) or None,
            "auth": p.auth, "console_url": p.console_url or None,
            "key_env": p.key_env,
        }
        for p in PROVIDERS
    ]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # never follow a redirect with a credential attached


def _relay_endpoint(env) -> str:
    base = (env.get("FORGEMIND_RELAY_BASE_URL") or "").rstrip("/")
    parsed = urlparse(base)
    loopback = parsed.hostname in ("127.0.0.1", "localhost", "::1")
    if parsed.scheme != "https" and not (parsed.scheme == "http" and loopback):
        raise AgentError("relay base URL must be https (or http on loopback)")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise AgentError("relay base URL must not embed credentials or a query")
    return base + "/responses"


def _request(p: Provider, prompt: str, env) -> urllib.request.Request:
    model = _model(p, env)
    if not model:
        raise AgentError(f"{p.name}: no model configured (set {p.model_env})")
    key = env.get(p.key_env, "") if p.key_env else ""
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if p.kind in ("openai", "relay"):
        url = p.endpoint if p.kind == "openai" else _relay_endpoint(env)
        body = {"model": model, "input": prompt}
        headers["Authorization"] = f"Bearer {key}"
    elif p.kind == "anthropic":
        url = p.endpoint
        body = {"model": model, "max_tokens": 4096,
                "messages": [{"role": "user", "content": prompt}]}
        headers["x-api-key"] = key
        headers["anthropic-version"] = "2023-06-01"
    elif p.kind == "gemini":
        url = p.endpoint.format(model=model)
        body = {"contents": [{"parts": [{"text": prompt}]}]}
        headers["x-goog-api-key"] = key
    elif p.kind == "ollama":
        url = p.endpoint
        body = {"model": model, "stream": False,
                "messages": [{"role": "user", "content": prompt}]}
    else:
        raise AgentError(f"{p.name} cannot be called programmatically; "
                         "open the official product instead")
    return urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")


def _extract(p: Provider, payload: dict) -> str:
    try:
        if p.kind in ("openai", "relay"):
            if isinstance(payload.get("output_text"), str):
                return payload["output_text"]
            parts = [c["text"] for item in payload["output"]
                     for c in item.get("content", []) if c.get("type") == "output_text"]
            return "".join(parts)
        if p.kind == "anthropic":
            return "".join(c["text"] for c in payload["content"] if c.get("type") == "text")
        if p.kind == "gemini":
            return "".join(part["text"] for part in
                           payload["candidates"][0]["content"]["parts"])
        if p.kind == "ollama":
            return payload["message"]["content"]
    except (KeyError, IndexError, TypeError, AttributeError):
        pass
    raise AgentError(f"{p.name}: unexpected response shape")


def ask(provider_id: str, prompt: str, *, env=None, opener=None,
        timeout: float = DEFAULT_TIMEOUT) -> dict:
    """Call one provider through its official API. Returns text + metadata."""
    env = os.environ if env is None else env
    p = provider(provider_id)
    if not prompt.strip() or len(prompt.encode("utf-8")) > MAX_PROMPT_BYTES:
        raise AgentError("prompt must be nonblank and at most 64 KiB")
    if p.kind != "external" and not _configured(p, env):
        raise AgentError(f"{p.name} is not configured; set {p.key_env or p.model_env} "
                         f"(get a key at {p.console_url or 'your relay console'})")
    request = _request(p, prompt, env)
    open_fn = opener or urllib.request.build_opener(_NoRedirect).open
    started = time.monotonic()
    try:
        with open_fn(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise AgentError(f"{p.name}: HTTP {exc.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise AgentError(f"{p.name}: request failed ({type(exc).__name__})") from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise AgentError(f"{p.name}: response too large")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise AgentError(f"{p.name}: response was not JSON") from None
    return {
        "provider": p.id, "model": _model(p, env),
        "text": _extract(p, payload),
        "duration_ms": round((time.monotonic() - started) * 1000),
    }


# --- Muse assistant supervision: assignment ledger + progress statistics ---
# The ledger records who was assigned what (provider/model/status/timing and
# character counts), never prompts, replies, keys or headers.

_SCHEMA = """
CREATE TABLE IF NOT EXISTS forgemind_agent_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL, model TEXT NOT NULL, label TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('running','completed','failed')),
    prompt_chars INTEGER NOT NULL, reply_chars INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER, error TEXT,
    created_at REAL NOT NULL, finished_at REAL
);
"""


class Supervisor:
    """Assign tasks to providers and report progress for the panel."""

    def __init__(self, db_path: str | Path, *, max_calls: int = 20,
                 read_only: bool = False):
        if max_calls < 1:
            raise ValueError("max_calls must be positive")
        self.max_calls = max_calls
        if read_only:
            uri = Path(db_path).resolve(strict=True).as_uri() + "?mode=ro"
            self._conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        else:
            self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        if not read_only:
            self._conn.executescript(_SCHEMA)
            self._conn.commit()
        self._calls = 0

    def close(self) -> None:
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def assign(self, provider_id: str, prompt: str, *, label: str = "",
               env=None, opener=None) -> dict:
        """Muse assigns one task, supervises it, and records the outcome."""
        if self._calls >= self.max_calls:
            raise AgentError(f"supervision budget exhausted ({self.max_calls} calls)")
        p = provider(provider_id)
        env = os.environ if env is None else env
        cursor = self._conn.execute(
            "INSERT INTO forgemind_agent_runs"
            " (provider, model, label, status, prompt_chars, created_at)"
            " VALUES (?, ?, ?, 'running', ?, ?)",
            (p.id, _model(p, env), label[:120], len(prompt), time.time()))
        self._conn.commit()
        run_id = cursor.lastrowid
        self._calls += 1
        try:
            result = ask(provider_id, prompt, env=env, opener=opener)
        except AgentError as exc:
            self._conn.execute(
                "UPDATE forgemind_agent_runs SET status='failed', error=?,"
                " finished_at=? WHERE id=?", (str(exc)[:300], time.time(), run_id))
            self._conn.commit()
            raise
        self._conn.execute(
            "UPDATE forgemind_agent_runs SET status='completed', reply_chars=?,"
            " duration_ms=?, finished_at=? WHERE id=?",
            (len(result["text"]), result["duration_ms"], time.time(), run_id))
        self._conn.commit()
        return {"run_id": run_id, **result}

    def progress(self, *, stale_after: float = 900.0) -> dict:
        """Per-provider progress statistics for the assistant panel."""
        now = time.time()
        if not self._conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table'"
                " AND name='forgemind_agent_runs'").fetchone():
            providers = [{**e, "completed": 0, "failed": 0, "running": 0,
                          "stale": 0, "reply_chars": 0,
                          "avg_duration_ms": None, "last_at": None}
                         for e in status()]
            return {"providers": providers,
                    "totals": {"completed": 0, "failed": 0, "running": 0, "stale": 0},
                    "recent": []}
        rows = self._conn.execute(
            "SELECT provider,"
            " SUM(status='completed') AS completed,"
            " SUM(status='failed') AS failed,"
            " SUM(status='running' AND created_at >= ?) AS running,"
            " SUM(status='running' AND created_at < ?) AS stale,"
            " COALESCE(SUM(reply_chars), 0) AS reply_chars,"
            " CAST(AVG(CASE WHEN status='completed' THEN duration_ms END) AS INTEGER)"
            "   AS avg_duration_ms,"
            " MAX(created_at) AS last_at"
            " FROM forgemind_agent_runs GROUP BY provider",
            (now - stale_after, now - stale_after)).fetchall()
        by_provider = {row["provider"]: dict(row) for row in rows}
        providers = []
        for entry in status():
            stats = by_provider.get(entry["id"], {})
            providers.append({**entry, **{
                key: stats.get(key) or 0
                for key in ("completed", "failed", "running", "stale", "reply_chars")
            }, "avg_duration_ms": stats.get("avg_duration_ms"),
                "last_at": stats.get("last_at")})
        recent = [dict(row) for row in self._conn.execute(
            "SELECT id, provider, model, label, status, prompt_chars, reply_chars,"
            " duration_ms, error, created_at, finished_at"
            " FROM forgemind_agent_runs ORDER BY id DESC LIMIT 20")]
        totals = {
            key: sum(p[key] for p in providers)
            for key in ("completed", "failed", "running", "stale")
        }
        return {"providers": providers, "totals": totals, "recent": recent}
