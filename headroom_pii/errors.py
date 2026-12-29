class ProtectionError(Exception):
    """A dependency or a protection operation failed. Never include request data."""


class InvalidRequest(Exception):
    """The request is outside the supported text chat contract."""
