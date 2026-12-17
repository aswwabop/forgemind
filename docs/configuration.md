# Configuration

## Command line

The module entry point and the `forgemind` script declared in
[pyproject.toml](../pyproject.toml) call [cli.main](../src/forgemind/cli.py).
The examples here run from the checkout root.

| Argument | Behavior |
| --- | --- |
| `prompt` | One or more positional arguments joined with a space. Muse requires nonblank UTF-8 text up to 262,144 bytes. The shell or OS may impose a smaller limit. |
| `--db PATH` | Defaults to `forgemind.db`. Supply an existing writable parent directory. Use `:memory:` for a disposable run. |
| `--live` | Constructs `OpenAICompatGateway`. Without it the CLI always uses `MockGateway`, even when credentials are present. |
| `-h`, `--help` | Print usage and exit with 0. |

Normal task output is [JSON](quickstart.md). The CLI returns 0 for completion
and 1 for other returned statuses. Argument errors and invalid submitted
prompts produce usage on stderr and exit 2. Unhandled errors such as a database
open failure can terminate the process without a JSON result.

## Python controller limits

[build_controller](../src/forgemind/bootstrap.py) takes `db_path=":memory:"`,
`gateway=None`, an optional `event_bus` for the engine and the limits below. A `None` gateway selects
the mock. Set limits in Python. The CLI uses the defaults.

| Keyword | Default | Accepted values and meaning |
| --- | --- | --- |
| `max_attempts` | 2 | Integer ≥ 1. Includes the first worker call. Each granted revision adds one planned call. |
| `max_revisions` | 2 | Integer ≥ 0. Zero fails on the first revision request. |
| `token_budget` | 200000 | Integer ≥ 0. Counts input plus output across all three stages. |
| `time_budget` | 600 | Nonnegative seconds representable within the finite float range, starting at standalone `run` or first graph dispatch. |

Booleans are invalid. Invalid limits raise `ValueError` during construction.
A worker gateway failure retries only while `attempts - revisions < max_attempts`.
With defaults, two revisions and one retry allow at most four worker calls.
Review and summary gateway errors fail the task immediately.

Muse checks tokens before routing and after each successful model response.
Reaching the limit before summary fails the task. At summary, an exact fit
succeeds if time remains. The monotonic deadline is checked before each
worker, review and summary call and after summary. Neither budget can stop
a call already in progress. See [architecture](architecture.md) for what
gets recorded on failure.

## Select models in Python

**All built-in experts default to `mock`, even with `--live`.** The CLI has
no model override. Use it with a compatible endpoint that accepts that name.
For a different model, configure the controller's registry before running.
This offline example verifies the model names sent at all three stages.

```bash
PYTHONPATH=src python3 - <<'PY'
from forgemind.bootstrap import build_controller
from forgemind.gateway import MockGateway

gateway = MockGateway()
ctl = build_controller(gateway=gateway, max_attempts=1, time_budget=30)
for expert in ctl.registry.all():
    expert.model = "review-model" if expert.id == "reviewer" else "work-model"
task = ctl.run(ctl.submit("compare cache options").id)
assert task.expert_id == "researcher"
assert [r.model for r in gateway.calls] == ["work-model", "review-model", "work-model"]
print(task.status.value)
ctl.repo.close()
PY
```

For HTTP use, supply `OpenAICompatGateway` from `forgemind.gateway` in place
of the mock, choose model IDs supported by your endpoint and remove the
mock-specific `calls` assertion. The summary uses the selected worker's model.
Each new default registry gets a deep copy of the built-in specs.

## HTTP gateway

The [adapter](../src/forgemind/gateway/openai_compat.py) reads the process
environment at construction. It does not load a `.env` file. Nonempty
constructor values for the URL and key take precedence.

| Constructor argument | Environment | Fallback |
| --- | --- | --- |
| `base_url` | `FORGEMIND_BASE_URL` | `https://api.openai.com/v1` |
| `api_key` | `FORGEMIND_API_KEY` | Empty. Generation raises `GatewayError` before sending. |
| `timeout` | None | 120 seconds passed to `urllib.request.urlopen` |

Set the base URL including any version prefix. The gateway strips trailing
slashes and appends `/responses`. It POSTs JSON with bearer authorization,
`model`, `max_output_tokens` (1000 by default) and `input` containing system
then user messages with string content.

The adapter reads up to 2 MiB plus one byte to detect oversized responses.
It expects a JSON object with an omitted or `completed` status, concatenates
`output_text` parts from `output[].content[]` without separators and requires
`usage.input_tokens` and `usage.output_tokens`. See [response validation](interfaces.md).
There is no streaming or retry loop inside the adapter.
Remote endpoints must use HTTPS. Plain HTTP is accepted only for `localhost`
or a loopback IP address for local development. Redirects are rejected so the
bearer key is never forwarded to a different endpoint.

To check the missing-key path without contacting a provider, run this block.
It checks for exit code 1. Expect `failed`, zero tokens and a null summary.

```bash
status=0
FORGEMIND_API_KEY='' PYTHONPATH=src python3 -m forgemind --live --db :memory: "code" || status=$?
test "$status" -eq 1
```
