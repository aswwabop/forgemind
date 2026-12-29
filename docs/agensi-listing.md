# Agensi listing draft (free) — ForgeMind

Prepared locally; not submitted. Fields follow Agensi docs
(creator quickstart / submit on the website).

- **Name** (≤60 chars): ForgeMind multi-agent task review
- **Summary** (≤300 chars): Route a text task to specialist agents, have a
  separate reviewer approve each draft, and trace every step in SQLite.
  Runs offline with the Python standard library only.
- **Price**: Free (first listing, gather feedback; no payout method needed)
- **What it does** (3–6, verb-first):
  - Routes tasks by keyword to one of five specialist agents
  - Reviews every draft with a separate reviewer before summarizing
  - Records each transition in SQLite so runs can be traced and resumed
  - Retries only transient failures with backoff and a plain failure reason
  - Shows dependency graphs and task events in a local read-only console
- **Who it's for**: Developers who want auditable multi-agent drafting
  without third-party runtime dependencies or an API key for offline runs.
- **Limitations**: Reviewer approval checks workflow rules, not factual
  correctness. Default workflow returns text and does not edit project
  files. Console is single-operator, loopback only, read-only.
- **Tags**: multi-agent, orchestration, review, sqlite, workflow, python
- **ZIP**: `dist/forgemind-skill.zip` built by `scripts/package_skill.py`
  (SKILL.md at root, scripts/, references/, assets/; no external links,
  no secrets, well under size limits).

## Submission steps (owner does these; nothing registered yet)

1. Create account at agensi.io, turn on Creator Mode (Dashboard → Settings).
2. Fill profile (name, bio, avatar, link); storefront name 3–40 chars.
3. Free skill: no payout method needed. (Paid later: Stripe Connect or
   Zoneless USDC; creator keeps 70%.)
4. Submit at agensi.io/dashboard/submit: upload ZIP (≤50MB), fill name,
   summary, what-it-does; AI helper can draft empty fields from the ZIP.
5. Automated 8-point security scan + human review; most approved within
   a few hours (docs) / 24–48h (guide). Result in dashboard and email.
6. Once live: text/price edits go live immediately; a new ZIP goes
   through review as an update while the current version keeps serving.
   Free→paid conversion asks for confirmation first.
