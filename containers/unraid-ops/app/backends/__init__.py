"""Backends that talk to Docker: the Unraid API (preferred) and tecnativa/docker-socket-proxy."""


class BackendError(Exception):
    """A backend call failed (unreachable, refused, or unsupported)."""


class NotFound(BackendError):
    """No such container."""
