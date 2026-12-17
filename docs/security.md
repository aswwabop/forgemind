# Security and data handling

ForgeMind runs in your Python process without built-in user accounts or tenant
isolation. Muse and the CLI generate and store text. Python hosts can opt into
the [tool gateway](policy-tools.md) and [sandbox router](sandbox.md). Host
adapters have process privileges. Local Linux execution retains filesystem and
network access. Only run trusted code there. E2B sends source to an external
service and reads `E2B_API_KEY` separately from model credentials.

Keep tool approvals separate from draft review. The gateway and router retain
bounded in-memory logs and separate quotas. Neither survives replacement.
Treat graph names, tool identifiers and stored memory evidence as sensitive.
Memory expiry hides records from retrieval while leaving bytes on disk.

## Where task data goes

| Destination | Contents and precautions |
| --- | --- |
| Process and shell | CLI prompts are command arguments and may appear in process listings and shell history. Use synthetic inputs when demonstrating a problem. |
| SQLite | The CLI defaults to a local file. Prompts, drafts, review rationale, feedback, summaries and event payloads can persist. Newly created databases use owner-only permissions. Protect existing database files, WAL and shared-memory files, and backups. |
| Standard output | The CLI prints result and summary fields even on failed tasks. Check captured logs before sharing them. |
| Mock gateway | Requests remain in the instance's `calls` list. The fallback worker echoes part of the prompt. |
| HTTP endpoint | The configured service receives the system prompt and user input. Later calls can include draft text or reviewer feedback. Check the service's retention policy before sending data. |

There is no automatic redaction, application-level database encryption or
automatic purge of task history. A failed task may still contain a complete draft in
`agent_runs`. The repository inserts history rows but does not prevent a
file owner from editing them. Treat history as debugging information.
Use `--db :memory:` for disposable CLI runs. This only changes SQLite
storage. Shell history, terminal logs and remote processing are separate.

## Credentials and endpoints

- Supply the key through a protected process environment or a trusted
  Python caller. Keep it out of prompts, source files and database paths.
  The HTTP adapter stores the key on the instance and sends it in the
  Authorization header. The task schema has no dedicated key field.
- Remote model endpoints must use HTTPS. Plain HTTP is allowed only for
  `localhost` or a loopback IP address. The gateway rejects redirects, embedded
  URL credentials, queries and fragments before sending the bearer key. See
  [configuration](configuration.md) for endpoint precedence.
- The repository ignores `.env`, `*.db`, `*.db-wal` and `*.db-shm`. Custom
  filenames may still appear in version control. Inspect changes before sharing.

## Review and resource limits

Model replies and reviewer feedback are untrusted text. The reviewer has a
separate role but may share the same model and endpoint. The default mock
approves automatically. Independently check generated code, factual claims
and proposed actions before using them. Custom adapters execute with the
permissions of the host process.

Budget checks happen between calls. A slow request can exceed the task
deadline and an oversized token count can be discovered after processing.
Usage reflects returned counts. It cannot account for every request that
failed in transit. Set provider-side spending controls where needed.

## Reporting a concern

Prepare a minimal reproduction using synthetic data, Python version, task
stage and expected behavior. Remove tokens, private URLs and task content
from logs. For sensitive reports, contact the maintainers privately through
a verified channel before sharing details publicly. If a credential was
exposed, revoke or rotate it with its issuer and review stored copies.
