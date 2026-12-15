# Phase 5 evaluation core

Run from the checkout root with Python 3.10+ and SQLite. The evaluation CLI always
uses scripted mock replies and prints Markdown to stdout. Save a JSON
baseline before changing the controller. Run the second command on the
candidate checkout using the same baseline file.

```bash
PYTHONPATH=src python3 -m forgemind.evaluation --json baseline.json
PYTHONPATH=src python3 -m forgemind.evaluation --baseline baseline.json --json candidate.json > report.md
```

Keep the baseline with its source revision. Use distinct paths for all three
files because shell redirection truncates its destination before Python starts.

## What the suite exercises

Each case creates a fresh Muse controller, gateway and in-memory SQLite
repository. Replay checks that the original prompt and the relevant draft
or feedback reach subsequent stages. An exhausted script raises a gateway
error. The harness reads the saved snapshot, final event and ordered review
verdicts before closing the repository. Existing databases are untouched.

| Case | Worker | Expected behavior |
| --- | --- | --- |
| design | architect | Return queue and summarize after approval |
| revision | developer | Revise 5 to 6 after feedback and receive approval |
| retry | tester | Recover from one gateway error and answer yes |
| reject | researcher | Reject the incorrect choice of 3 over 8 and skip summary |
| audit | security | Classify a public log of private addresses as unsafe |
| fallback | developer | Route an unmatched prompt and preserve Ω |

The reference run passes six cases with 20 calls, 375 estimated tokens and
seven matching decisions. The rejected task displays a failed task status
and a passing benchmark result. An unrelated failure cannot satisfy that case.

## Scores

- **Success rate** counts cases passing every check divided by all cases.
  Checks cover route, final status, exact draft, summary, rejection reason,
  call count and verdict sequence. The harness catches exceptions from `controller.run` and sets the error
  flag. Continuing requires readable history including a final event. Setup
  failures and missing history can abort the suite.
- **Cost** sums committed input and output tokens across all cases, including
  failed ones. MockGateway estimates counts from text lengths. Calls include
  failed attempts even when no usage was returned. No monetary rate is assumed.
- **Latency** measures elapsed time around controller.run with a monotonic
  nanosecond clock. The report shows milliseconds and the arithmetic mean
  over all cases. Setup, submission and report generation are excluded.
- **Review agreement** compares persisted verdicts with fixed labels in order.
  Divide matching positions by the longer sequence length. Sum matches and
  denominators across cases before dividing for the suite. Missing and extra
  verdicts count as mismatches. Muse treats unrecognized labels as rejection.

## Regression policy

Deltas are candidate minus baseline. Each case is checked independently for
lost success, lower agreement or increased cost. Pass `--token-allowance 5`
to allow up to five extra tokens per case. Local timing varies between runs.
Latency is informational unless you set a threshold such as
`--latency-allowance-ms 10` to allow up to ten extra milliseconds per case.
Both limits accept nonnegative integers and apply only when comparing.

Exit code 0 means all cases pass with no regressions. Code 1 indicates a
failed case or regression. Code 2 indicates a usage, file or baseline error.
JSON schema 1 stores observations and derived scores alongside a SHA-256
digest computed only from the ordered fixtures. Loading checks the schema, digest, case order, measurements
and recomputed scores. Treat baselines as trusted artifacts. The digest
identifies the suite and does not authenticate the producer. Reports omit
prompt and response bodies, exception messages, task IDs and timestamps.

## Python API

```python
from pathlib import Path
from forgemind.evaluation import Report, compare, run_suite

baseline = Report.from_json(Path("baseline.json").read_text(encoding="utf-8"))
candidate = run_suite()
comparison = compare(baseline, candidate, token_allowance=5)
print(comparison.deltas, comparison.regressions)
```

For controlled experiments pass a gateway factory taking one Case to
`run_suite`. Tests can also inject an integer nanosecond clock. See
[the evaluation tests](../tests/test_evaluation.py) for a cheaper reviewer
that incorrectly approves the first draft. Replay measures workflow behavior.
It cannot establish live model quality, provider latency or prompt effectiveness.
The harness never promotes a candidate or edits controller configuration.
