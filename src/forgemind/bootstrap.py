from os import PathLike

from .core.interfaces import ModelGateway
from .events import EventBus
from .gateway import MockGateway
from .muse import MuseController
from .runtime import ExpertRegistry, ExpertRuntime
from .storage import SqliteTaskRepository
from .tasks import TaskEngine


def build_controller(
    db_path: str | PathLike[str] = ":memory:",
    gateway: ModelGateway | None = None,
    *,
    event_bus: EventBus | None = None,
    max_attempts: int = 2,
    max_revisions: int = 2,
    token_budget: int = 200_000,
    time_budget: float = 600,
) -> MuseController[SqliteTaskRepository]:
    """Share a SQLite repository and gateway across all stages of a run."""
    repo = SqliteTaskRepository(db_path)
    if gateway is None:
        gateway = MockGateway()
    try:
        return MuseController(
            repo,
            TaskEngine(repo, event_bus),
            ExpertRegistry(),
            ExpertRuntime(gateway),
            gateway,
            memory=repo.memory,
            max_attempts=max_attempts,
            max_revisions=max_revisions,
            token_budget=token_budget,
            time_budget=time_budget,
        )
    except BaseException:
        repo.close()
        raise
