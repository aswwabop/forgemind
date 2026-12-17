from collections.abc import Iterable
from dataclasses import replace

from ..core.models import ExpertSpec, FrozenExpert

DEFAULT_EXPERTS = [
    ExpertSpec(
        "architect",
        "Architect",
        ["design", "architecture"],
        "You are the Architect expert. Design before coding.",
    ),
    ExpertSpec(
        "developer",
        "Developer",
        ["code", "implement", "fix"],
        "You are the Developer expert. Write correct, tested code.",
    ),
    ExpertSpec(
        "reviewer",
        "Reviewer",
        ["review", "quality"],
        "You are the Reviewer expert. Reply APPROVED or REVISION: followed by feedback.",
    ),
    ExpertSpec(
        "tester", "Tester", ["test", "qa"], "You are the Tester expert. Find failures."
    ),
    ExpertSpec(
        "researcher",
        "Researcher",
        ["research", "compare"],
        "You are the Researcher expert. Compare options with evidence.",
    ),
    ExpertSpec(
        "security",
        "Security",
        ["security", "audit"],
        "You are the Security expert. Audit for risks.",
    ),
]


class ExpertRegistry:
    """Resolve workers and reviewers in registration order."""

    def __init__(self, experts: Iterable[ExpertSpec] | None = None) -> None:
        if experts is None:
            experts = (
                replace(e, capabilities=e.capabilities.copy()) for e in DEFAULT_EXPERTS
            )
        self._experts: dict[str, ExpertSpec] = {}
        for expert in experts:
            if (
                not isinstance(expert.id, str)
                or not expert.id.strip()
                or expert.id in self._experts
            ):
                raise ValueError("expert IDs must be nonblank and unique")
            self._experts[expert.id] = expert

    def get(self, expert_id: str) -> ExpertSpec:
        return self._experts[expert_id]

    def all(self) -> list[ExpertSpec]:
        return list(self._experts.values())

    def freeze(self) -> tuple[FrozenExpert, ...]:
        return tuple(FrozenExpert.from_spec(expert) for expert in self.all())

    def reviewer(self) -> ExpertSpec:
        return self._experts["reviewer"]

    def route(self, prompt: str) -> ExpertSpec:
        """Keep the first positive tie and prefer developer when no keyword matches."""
        prompt = prompt.lower()
        workers = [e for e in self._experts.values() if e.id != "reviewer"]
        if not workers:
            raise ValueError("no non-reviewer expert available")
        best = self._experts.get("developer", workers[0])
        score = 0
        for expert in workers:
            matches = sum(
                capability.lower() in prompt for capability in expert.capabilities
            )
            if matches > score:
                best, score = expert, matches
        return best


class FrozenRegistry:
    """Dispatch-local profiles; route returns the worker planned at submit."""

    def __init__(self, profiles: tuple[FrozenExpert, ...], planned_expert_id: str) -> None:
        self._profiles = {profile.id: profile for profile in profiles}
        if (len(self._profiles) != len(profiles) or planned_expert_id == "reviewer"
                or planned_expert_id not in self._profiles or "reviewer" not in self._profiles):
            raise ValueError("missing frozen expert")
        self._planned = planned_expert_id

    def get(self, expert_id: str) -> ExpertSpec:
        return self._profiles[expert_id].to_spec()

    def route(self, prompt: str) -> ExpertSpec:
        return self.get(self._planned)

    def reviewer(self) -> ExpertSpec:
        return self.get("reviewer")

    def all(self) -> list[ExpertSpec]:
        return [profile.to_spec() for profile in self._profiles.values()]
