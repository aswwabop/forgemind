class ForgeMindError(Exception):
    """Base exception for workflow and adapter failures."""


class InvalidTransition(ForgeMindError):
    """The requested edge is unavailable from this task state."""


class BudgetExhausted(ForgeMindError):
    """A caller or adapter exhausted its allowance. Muse records budget failures on tasks."""


class ConcurrencyError(ForgeMindError):
    """A write conflicts with the task version."""


class GatewayError(ForgeMindError):
    """A model request failed or returned an unusable reply.

    Optional ``category``/``status``/``retry_after`` let the scheduler apply
    the bounded retry policy (forgemind.retry) end to end: transient
    categories retry with backoff, permanent ones fail immediately.
    """

    def __init__(self, *args, category: str | None = None,
                 status: int | None = None,
                 retry_after: float | None = None) -> None:
        super().__init__(*args)
        self.category = category
        self.status = status
        self.retry_after = retry_after
