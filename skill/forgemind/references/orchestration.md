# Orchestration overview

- **Controller** routes each task by keyword to one of five specialist
  workers (prompt + model configurations, not separate processes).
- **Reviewer** is a separate agent that approves, requests changes, or
  rejects every draft; revisions loop back to the worker within budget.
- **Budgets** (tokens, attempts, deadlines) are enforced by Python, not by
  the models.
- **Graphs** run ready nodes in parallel waves; edges impose order without
  passing draft text between nodes. State lives in SQLite, so a graph can
  resume after the host process is killed and restarted.
- **Events** record every committed transition; the read-only console
  paginates them by task ID and renders the dependency graph as SVG.
- **Memory, tool policy, sandbox, evaluation, plugins** are opt-in host
  capabilities; the default workflow returns text only.
