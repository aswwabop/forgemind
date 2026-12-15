from collections import deque
from collections.abc import Iterable
from threading import Lock

from ..core.models import ModelRequest, ModelResponse, Usage


class MockGateway:
    """Deterministic offline gateway for demos and tests."""

    def __init__(self, script: Iterable[str] | None = None) -> None:
        self._lock = Lock()
        self.script = deque(script or ())
        self.calls: list[ModelRequest] = []

    def generate(self, request: ModelRequest) -> ModelResponse:
        with self._lock:
            self.calls.append(request)
            scripted = bool(self.script)
            if scripted:
                text = self.script.popleft()
        if not scripted:
            system = request.system.lower()
            if "reviewer expert" in system:
                text = "APPROVED: output satisfies the task."
            elif "summar" in system:
                text = "Summary: task completed and approved by reviewer."
            else:
                text = f"Expert result for: {request.prompt[:120]}"
        return ModelResponse(
            text=text,
            model=request.model,
            usage=Usage(
                len(request.prompt) // 4 + 1,
                len(text) // 4 + 1 if isinstance(text, str) else 0,
            ),
        )
