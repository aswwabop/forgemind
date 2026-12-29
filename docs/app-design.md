# ForgeMind as an app · 软件封装设计

## Route decision / 路线评估 (asked GPT, 2026-12-29)

| Route | Verdict |
|---|---|
| Tauri | Shell is small, but a no-Python install still needs a per-platform bundled Python runtime, plus Rust, cross-platform builds and signing. Mobile packaging does not move the Python/SQLite backend for free. Later, if "double-click, no Python" becomes a hard requirement. |
| Electron | Bundles Chromium + Node (tens to hundreds of MB) and Python is still extra. No official mobile route. Rejected for a solo-maintained stdlib project. |
| **Local PWA + desktop launcher (implemented)** | Reuses the existing loopback console and SQLite, zero new dependencies. Needs Python 3.10+ on the computer; the launcher starts the backend and opens the browser, and the browser can install the console as a standalone app where supported. |

Mobile honesty: a phone's `127.0.0.1` is the phone, not the computer.
Remote phone access needs a separate HTTPS + identity design; fully
offline phone use needs a backend port. A manifest alone solves neither,
so neither is claimed.

## What shipped in this round

- `forgemind desktop` (`src/forgemind/desktop.py`): creates
  `~/.forgemind/forgemind.db` on first run, binds a fixed
  `127.0.0.1:8765` (stable PWA origin), opens the browser only after the
  bind succeeds, and exits without opening anything on a port conflict.
  `scripts/launch-forgemind.sh` / `.cmd` are the double-click targets.
- Local login: the operator token. From `FORGEMIND_OPERATOR_TOKEN` when
  set, otherwise generated per session and printed once in the launcher
  terminal. It is pasted into the panel, kept only in tab memory, sent as
  an `Authorization` header, and never placed in a URL, file, log, or
  browser storage.
- PWA shell (`src/forgemind/_console.py`): `manifest.webmanifest`
  (standalone, 192/512 icons generated deterministically with the stdlib),
  `sw.js`, `offline.html`. The service worker precaches only the fixed
  unauthenticated shell; `/v1/...` API and agent-status responses are
  network-only and never enter Cache Storage, and the server marks them
  `Cache-Control: no-store` (shell assets are `no-cache` so the worker may
  store them). Navigation falls back to the offline page, which shows no
  earlier data. Host/Origin checks and per-request token auth are
  unchanged.

## Agents inside the app / 软件内接入各 agent

Design rule (GPT-reviewed): **the model proposes, the controller
authorizes and executes.** ForgeMind's internal Muse controller is the
assistant; it assigns tasks to providers, supervises them, and reports
progress. Providers are reached only through official APIs with the
operator's own credentials:

| Provider | Official access | Not allowed / not possible |
|---|---|---|
| OpenAI (GPT) | `OPENAI_API_KEY`, Responses API, separate API billing | Using a ChatGPT subscription or web session as an API credential |
| Anthropic (Claude) | `ANTHROPIC_API_KEY`, Messages API | Reusing a Claude.ai session |
| Google (Gemini) | `GEMINI_API_KEY` (AI Studio); Vertex AI + IAM/OAuth for enterprise | Treating a consumer Gemini subscription as API access |
| Ollama | Local loopback instance, no key | Exposing the unauthenticated port to a network |
| OpenAI-compatible relay | Operator-configured https base URL + the relay's own key | Forwarding another provider's key to the relay; non-https endpoints |
| Muse (Meta) | Open the official Muse product | No public third-party API exists for this: ForgeMind cannot log in as the operator, reuse a session, or call Muse programmatically. If an official connector appears later, Muse would call ForgeMind's restricted tools while credentials stay in this backend. |

Never built: reading/copying/replaying web cookies, embedding a login
page to capture a session, automating consumer web UIs to spend
subscription quota, sharing accounts or personal keys, reverse-engineering
private product APIs, or handing provider keys to the browser, a model, or
another provider.

### Prototype implemented

- `src/forgemind/agents.py`: provider registry (fixed endpoints, auth
  notes, official key-console links), `status()` with no secrets,
  `ask()` per-provider adapters (no redirects with credentials, timeout,
  response-size cap, secret-free errors), and `Supervisor`: assignment
  ledger in SQLite (`forgemind_agent_runs`: provider/model/label/status/
  timing/character counts — never prompts, replies, or keys), a per-process
  call budget, and `progress()` per-provider statistics (completed/failed/
  running/stale, average duration, recent runs).
- CLI: `forgemind agents list` and
  `forgemind agents ask <provider> <prompt> [--db ...] [--label ...]`.
  A missing key is requested with `getpass` on a TTY and held only in that
  process; keys are never accepted as command-line arguments.
- Panel: authenticated `GET /v1/agents` feeds the console's Agents
  section (status + progress when launched via `forgemind desktop`).
  The browser never sees a provider key.

### Credential storage roadmap

Today: environment variables (optionally injected by an OS keychain
helper) or interactive `getpass`. Desktop packaging later: macOS Keychain /
Windows Credential Manager / Linux Secret Service. No plaintext `.env`, no
home-grown encryption in a stdlib prototype; an encrypted file would need a
mature crypto component with the master key kept outside the file.

## Acceptance checks

`tests/test_app_agents.py` covers: manifest/SW/offline/icon assets and the
SW never-cache rule for `/v1/`; shell `no-cache` vs API `no-store`;
authenticated `/v1/agents` with no secret leakage; provider adapters
against fake openers (request shape, auth header per provider, extraction,
relay URL validation, external Muse refusal); supervisor assignment,
failure recording, budget, and progress statistics; desktop first-run DB
creation and port-conflict behaviour (browser not opened).
`scripts/console_smoke.py` renders the console in headless Chrome.
