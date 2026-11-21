class NotFoundError(Exception):
    """An application resource does not exist."""


class ConflictError(Exception):
    """The requested operation conflicts with existing data."""


class BusinessRuleError(Exception):
    """The request is well-formed but a business rule refuses it (HTTP 422)."""
