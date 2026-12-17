from dataclasses import dataclass
from os import PathLike

from .coordination import LeaseStore, Outbox, ToolLedger
from .core.interfaces import ModelGateway
from .events import EventBus
from .gateway import MockGateway
from .memory_integration import MemoryWorkerHook
from .muse import MuseController
from .runtime import ExpertRegistry, ExpertRuntime
from .scheduler import Scheduler
from .storage import SqliteTaskRepository
from .tasks import TaskEngine


@dataclass
class CoordinationBundle:
    """Phase 11 stores sharing one coordination database file.

    Each store keeps its own connection to the same local file (WAL);
    ``close`` releases all three. Hosts pass ``lease_store`` to a
    Scheduler, ``ledger``/``outbox`` to a ToolGateway, and ``outbox``
    to an OutboxConsumer.
    """

    lease_store: LeaseStore
    outbox: Outbox
    ledger: ToolLedger

    def close(self) -> None:
        for store in (self.lease_store, self.outbox, self.ledger):
            try:
                store.close()
            except Exception:
                pass

    def __enter__(self) -> "CoordinationBundle":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def build_coordination(
    db_path: str | PathLike[str],
    *,
    outbox_max_attempts: int = 5,
) -> CoordinationBundle:
    """Open lease/outbox/ledger stores on one coordination database.

    Explicit opt-in: nothing is created unless a host calls this (or
    passes ``coordination_db`` to :func:`build_controller`). A failure
    opening any store closes the ones already opened and propagates;
    there is no silent fallback to in-memory coordination.
    """
    path = str(db_path)
    lease_store = LeaseStore(path)
    try:
        outbox = Outbox(path, max_attempts=outbox_max_attempts)
        try:
            ledger = ToolLedger(path)
        except BaseException:
            outbox.close()
            raise
    except BaseException:
        lease_store.close()
        raise
    return CoordinationBundle(lease_store, outbox, ledger)


def build_scheduler(
    controller: MuseController[SqliteTaskRepository],
    coordination: CoordinationBundle | None = None,
    *,
    lease_owner: str | None = None,
    lease_ttl: float = 30.0,
    **scheduler_kwargs,
) -> Scheduler:
    """Scheduler for ``controller``; with a coordination bundle it
    holds the per-graph cross-process lease (11.6), without one it is
    exactly the pre-Phase-11 scheduler."""
    if coordination is None:
        return Scheduler(controller, **scheduler_kwargs)
    return Scheduler(
        controller,
        lease_store=coordination.lease_store,
        lease_owner=lease_owner,
        lease_ttl=lease_ttl,
        **scheduler_kwargs,
    )


def build_controller(
    db_path: str | PathLike[str] = ":memory:",
    gateway: ModelGateway | None = None,
    *,
    event_bus: EventBus | None = None,
    max_attempts: int = 2,
    max_revisions: int = 2,
    token_budget: int = 200_000,
    time_budget: float = 600,
    memory_hook: MemoryWorkerHook | None = None,
    coordination_db: str | PathLike[str] | None = None,
    lease_owner: str | None = None,
    lease_ttl: float = 30.0,
) -> MuseController[SqliteTaskRepository]:
    """Share a SQLite repository and gateway across all stages of a run.

    ``coordination_db`` is opt-in (11.8): when set, the controller
    gains ``coordination`` (a :class:`CoordinationBundle`) and
    ``scheduler`` (lease-holding, see :func:`build_scheduler`); the
    host owns closing the bundle. When unset both attributes are
    ``None`` and behaviour is unchanged from before Phase 11.
    """
    repo = SqliteTaskRepository(db_path)
    if gateway is None:
        gateway = MockGateway()
    coordination = None
    try:
        controller = MuseController(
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
            memory_hook=memory_hook,
        )
        if coordination_db is not None:
            coordination = build_coordination(coordination_db)
            controller.coordination = coordination
            controller.scheduler = build_scheduler(
                controller, coordination,
                lease_owner=lease_owner, lease_ttl=lease_ttl)
        else:
            controller.coordination = None
            controller.scheduler = None
        return controller
    except BaseException:
        if coordination is not None:
            coordination.close()
        repo.close()
        raise
