class ForgeMindError(Exception):
    """Base exception for workflow and adapter failures."""


class InvalidTransition(ForgeMindError):
    """The requested edge is unavailable from this task state."""


class BudgetExhausted(ForgeMindError):
    """A caller or adapter exhausted its allowance. Muse records budget failures on tasks."""


class ConcurrencyError(ForgeMindError):
    """A write conflicts with the task version."""


class GatewayError(ForgeMindError):
    """A model request failed or returned an unusable reply."""
