class NotFoundError(Exception):
    """An application resource does not exist."""


class ConflictError(Exception):
    """The requested operation conflicts with existing data."""
