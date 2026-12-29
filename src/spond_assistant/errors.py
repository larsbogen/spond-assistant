"""Safe public errors for Spond Assistant."""


class SpondAssistantError(Exception):
    """Base error with a message safe to display and log."""


class ConfigurationError(SpondAssistantError):
    """Configuration is missing or invalid."""


class ReadOnlyError(SpondAssistantError):
    """A write was blocked by read-only mode."""


class ConfirmationRequiredError(SpondAssistantError):
    """A write was not explicitly confirmed."""


class NotFoundError(SpondAssistantError):
    """A configured resource was not found."""


class AuthenticationError(SpondAssistantError):
    """Spond rejected the configured credentials."""


class PermissionDeniedError(SpondAssistantError):
    """Spond denied access to the requested operation."""


class RateLimitedError(SpondAssistantError):
    """Spond rate-limited the operation after bounded retries."""


class UpstreamTimeoutError(SpondAssistantError):
    """A Spond request exceeded its timeout."""


class UpstreamError(SpondAssistantError):
    """A safe, normalized upstream API failure."""


class IncompleteResultsError(UpstreamError):
    """A complete overview cannot be produced from the response."""


class UnconfirmedWriteError(UpstreamError):
    """The operation may have succeeded and must not be retried automatically."""
