"""Errors shared by the review loop and its completion gate."""


class StateValidationError(ValueError):
    """Saved state or command input violates the loop contract."""


class StateSchemaError(StateValidationError):
    """The state schema cannot validate the input."""


class LoopConflict(StateValidationError):
    """The selected operation conflicts with the checkout or loop state."""
