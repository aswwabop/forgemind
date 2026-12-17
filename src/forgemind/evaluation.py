"""Offline, paired workflow benchmarks. Run with python -m forgemind.evaluation."""

import argparse
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from time import perf_counter_ns

from .bootstrap import build_controller
from .core.errors import GatewayError
from .core.interfaces import ModelGateway
from .core.models import ModelRequest, ModelResponse, TaskStatus, Verdict
from .gateway import MockGateway


@dataclass(frozen=True)
class Case:
    name: str
    prompt: str
    expert: str
    replies: tuple[str | None, ...]  # None simulates a transient gateway error.
    answer: str
    reviews: tuple[Verdict, ...]
    rejection: bool = False


SUITE = (
    Case(
        "design",
        "Design a FIFO buffer. Name the data structure only.",
        "architect",
        ("queue", "APPROVED", "Use a queue."),
        "queue",
        (Verdict.APPROVED,),
    ),
    Case(
        "revision",
        "Implement double(3). Return the number only.",
        "developer",
        ("5", "REVISION: multiply by two", "6", "APPROVED", "Six."),
        "6",
        (Verdict.REVISION, Verdict.APPROVED),
    ),
    Case(
        "retry",
        "Test whether zero is even. Reply yes or no.",
        "tester",
        (None, "yes", "APPROVED", "Zero is even."),
        "yes",
        (Verdict.APPROVED,),
    ),
    Case(
        "reject",
        "Compare 3 and 8. Return the larger number only.",
        "researcher",
        ("3", "REJECTED: incorrect comparison"),
        "3",
        (Verdict.REJECTED,),
        rejection=True,
    ),
    Case(
        "audit",
        "Audit a public log containing private addresses. Reply safe or unsafe.",
        "security",
        ("unsafe", "APPROVED", "Remove private addresses."),
        "unsafe",
        (Verdict.APPROVED,),
    ),
    Case(
        "fallback",
        "Return the first letter of Ωμέγα.",
        "developer",
        ("Ω", "APPROVED", "Omega."),
        "Ω",
        (Verdict.APPROVED,),
    ),
)
SUITE_ID = sha256(
    json.dumps([asdict(c) for c in SUITE], sort_keys=True).encode()
).hexdigest()
_CASES = {case.name: case for case in SUITE}


class ReplayGateway:
    """Never silently supply the demo gateway's default approval."""

    def __init__(self, case: Case) -> None:
        self.case = case
        self._index = 0

    def generate(self, request: ModelRequest) -> ModelResponse:
        steps = self.case.replies
        index = self._index
        self._index += 1
        if index >= len(steps):
            raise GatewayError("replay exhausted")
        reply = steps[index]
        if reply is None:
            raise GatewayError("simulated transient error")
        # Check handoffs so replay cannot silently repair a dropped draft or feedback.
        previous = steps[index - 1] if index else None
        if previous == "APPROVED":
            previous = self.case.answer
        _, prompt, context = request.prompt.partition(self.case.prompt)
        if not prompt or (previous and previous not in context):
            raise GatewayError("missing replay context")
        return MockGateway([reply]).generate(request)


@dataclass(frozen=True)
class Outcome:
    name: str
    status: str
    route_ok: bool
    result_ok: bool
    summary_ok: bool
    rejection_seen: bool
    calls: int
    input_tokens: int
    output_tokens: int
    latency_ns: int
    reviews: tuple[str, ...]
    error: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or self.name not in _CASES:
            raise ValueError("unknown case")
        TaskStatus(self.status)
        for flag in (
            self.route_ok,
            self.result_ok,
            self.summary_ok,
            self.rejection_seen,
            self.error,
        ):
            if type(flag) is not bool:
                raise ValueError("invalid outcome flag")
        for count in (
            self.calls,
            self.input_tokens,
            self.output_tokens,
            self.latency_ns,
        ):
            if type(count) is not int or not 0 <= count < 2**63:
                raise ValueError("invalid measurement")
        if not isinstance(self.reviews, tuple) or len(self.reviews) > self.calls:
            raise ValueError("invalid review sequence")
        for label in self.reviews:
            Verdict(label)

    @property
    def success(self) -> bool:
        case = _CASES[self.name]
        status = TaskStatus.FAILED if case.rejection else TaskStatus.COMPLETED
        return (
            not self.error
            and self.status == status
            and self.route_ok
            and self.result_ok
            and self.summary_ok
            and self.rejection_seen == case.rejection
            and self.calls == len(case.replies)
            and self.reviews == case.reviews
        )

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def matches(self) -> int:
        return sum(a == b for a, b in zip(self.reviews, _CASES[self.name].reviews))

    @property
    def decisions(self) -> int:
        return max(len(self.reviews), len(_CASES[self.name].reviews))

    @property
    def agreement(self) -> float:
        return self.matches / self.decisions


@dataclass(frozen=True)
class Report:
    outcomes: tuple[Outcome, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.outcomes, tuple) or tuple(
            o.name for o in self.outcomes
        ) != tuple(_CASES):
            raise ValueError("expected the complete ordered suite")

    @property
    def metrics(self) -> dict[str, int | float]:
        rows = self.outcomes
        passed = sum(o.success for o in rows)
        return {
            "cases": len(rows),
            "passed": passed,
            "success_rate": passed / len(rows),
            "calls": sum(o.calls for o in rows),
            "tokens": sum(o.tokens for o in rows),
            "mean_latency_ms": sum(o.latency_ns for o in rows) / len(rows) / 1e6,
            "review_agreement": sum(o.matches for o in rows)
            / sum(o.decisions for o in rows),
        }

    def to_json(self) -> str:
        return json.dumps(
            {
                "schema": 1,
                "suite": SUITE_ID,
                "metrics": self.metrics,
                "outcomes": [
                    dict(
                        asdict(o),
                        success=o.success,
                        tokens=o.tokens,
                        agreement=o.agreement,
                    )
                    for o in self.outcomes
                ],
            },
            indent=2,
            sort_keys=True,
        )

    @classmethod
    def from_json(cls, data: str) -> "Report":
        raw = json.loads(data)
        try:
            if raw["suite"] != SUITE_ID or raw["schema"] != 1:
                raise ValueError("incompatible benchmark suite or schema")
            outcomes = []
            for row in raw["outcomes"]:
                fields = row.copy()
                for key in ("success", "tokens", "agreement"):
                    del fields[key]
                fields["reviews"] = tuple(fields["reviews"])
                outcomes.append(Outcome(**fields))
            report = cls(tuple(outcomes))
        except (KeyError, TypeError, AttributeError) as exc:
            raise ValueError("invalid benchmark report") from exc
        if json.dumps(raw, sort_keys=True, indent=2) != report.to_json():
            raise ValueError("inconsistent benchmark report")
        return report

    def markdown(self) -> str:
        m = self.metrics
        lines = [
            "# ForgeMind evaluation",
            "",
            f"Suite {SUITE_ID}",
            "",
            (
                f"{m['passed']}/{m['cases']} passed · {m['tokens']} tokens · "
                f"{m['mean_latency_ms']:.3f} ms mean · {m['review_agreement']:.1%} review agreement"
            ),
            "",
            "| Case | Status | Pass | Calls | Tokens | ms | Agreement |",
            "|---|---|---|---:|---:|---:|---:|",
        ]
        for o in self.outcomes:
            lines.append(
                f"| {o.name} | {'error' if o.error else o.status} | "
                f"{'yes' if o.success else 'no'} | {o.calls} | {o.tokens} | "
                f"{o.latency_ns / 1e6:.3f} | {o.agreement:.1%} |"
            )
        return "\n".join(lines)


class _Meter:
    def __init__(self, gateway: ModelGateway):
        self.gateway = gateway
        self.calls = 0

    def generate(self, request: ModelRequest) -> ModelResponse:
        self.calls += 1
        return self.gateway.generate(request)


def _run(
    case: Case, factory: Callable[[Case], ModelGateway], clock: Callable[[], int]
) -> Outcome:
    start = clock()
    try:
        meter = _Meter(factory(case))
        controller = build_controller(gateway=meter)
    except Exception:
        return Outcome(
            name=case.name,
            status=TaskStatus.FAILED.value,
            route_ok=False,
            result_ok=False,
            summary_ok=False,
            rejection_seen=False,
            calls=0,
            input_tokens=0,
            output_tokens=0,
            latency_ns=max(0, clock() - start),
            reviews=(),
            error=True,
        )
    repo = controller.repo
    try:
        task_id = controller.submit(case.prompt).id
        error = False
        try:
            controller.run(task_id)
        except Exception:  # noqa: BLE001
            # A broken adapter must not hide later cases or leak exception text.
            error = True
        elapsed = clock() - start
        task = repo.get(task_id)
        events = repo.events(task_id)
        return Outcome(
            name=case.name,
            status=task.status.value,
            route_ok=task.expert_id == case.expert,
            result_ok=task.result == case.answer,
            summary_ok=task.summary is None
            if case.rejection
            else task.summary == case.replies[-1],
            rejection_seen=events[-1]["payload"].get("reason") == "review rejected",
            calls=meter.calls,
            input_tokens=task.usage.input_tokens,
            output_tokens=task.usage.output_tokens,
            latency_ns=elapsed,
            reviews=tuple(v.value for v in repo.verdicts(task_id)),
            error=error,
        )
    finally:
        repo.close()


def run_suite(
    gateway_factory: Callable[[Case], ModelGateway] = ReplayGateway,
    *,
    clock: Callable[[], int] = perf_counter_ns,
) -> Report:
    """Run each case with its own gateway and in-memory repository."""
    return Report(tuple(_run(case, gateway_factory, clock) for case in SUITE))


@dataclass(frozen=True)
class Comparison:
    deltas: dict[str, float | int]
    regressions: tuple[str, ...]


def compare(
    baseline: Report,
    candidate: Report,
    *,
    token_allowance: int = 0,
    latency_allowance_ms: int | None = None,
) -> Comparison:
    """Measure candidate minus baseline. Allowances apply to individual cases."""
    for limit in (
        token_allowance,
        latency_allowance_ms if latency_allowance_ms is not None else 0,
    ):
        if type(limit) is not int or limit < 0:
            raise ValueError("allowances must be nonnegative integers")
    regressions = []
    for old, new in zip(baseline.outcomes, candidate.outcomes, strict=True):
        if old.success and not new.success:
            regressions.append(f"{new.name} lost success")
        if new.agreement < old.agreement:
            regressions.append(f"{new.name} review agreement decreased")
        if new.tokens - old.tokens > token_allowance:
            regressions.append(f"{new.name} used {new.tokens - old.tokens} more tokens")
        if (
            latency_allowance_ms is not None
            and new.latency_ns - old.latency_ns > latency_allowance_ms * 1_000_000
        ):
            regressions.append(f"{new.name} exceeded latency allowance")
    before = baseline.metrics
    return Comparison(
        {key: value - before[key] for key, value in candidate.metrics.items()},
        tuple(regressions),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--baseline", type=Path, help="compare against a saved JSON report"
    )
    parser.add_argument("--json", type=Path, help="save current report for reuse")
    parser.add_argument(
        "--token-allowance", type=int, default=0, help="extra tokens per case"
    )
    parser.add_argument(
        "--latency-allowance-ms", type=int, help="extra milliseconds per case"
    )
    args = parser.parse_args(argv)
    if args.token_allowance < 0 or (args.latency_allowance_ms or 0) < 0:
        parser.error("allowances must be nonnegative")
    try:
        baseline = (
            Report.from_json(args.baseline.read_text(encoding="utf-8"))
            if args.baseline
            else None
        )
        if (
            baseline
            and args.json
            and args.json.exists()
            and args.baseline.samefile(args.json)
        ):
            parser.error("choose a different path for the candidate report")
        report = run_suite()
        if args.json:
            args.json.write_text(report.to_json() + "\n", encoding="utf-8")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(report.markdown())
    failed = any(not row.success for row in report.outcomes)
    if baseline:
        diff = compare(
            baseline,
            report,
            token_allowance=args.token_allowance,
            latency_allowance_ms=args.latency_allowance_ms,
        )
        print("\n## Candidate minus baseline\n")
        for key, delta in diff.deltas.items():
            print(f"- {key} {delta:+.6g}")
        for reason in diff.regressions:
            print(f"- Regression in {reason}")
        failed |= bool(diff.regressions)
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
