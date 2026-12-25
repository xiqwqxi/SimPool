"""Public ArkRogue application interface."""

from .core.errors import DomainError, RemoteError

__all__ = ["ArkRogue", "DomainError", "RemoteError"]


def __getattr__(name):
    if name == "ArkRogue":
        from .app import ArkRogue

        return ArkRogue
    raise AttributeError(name)
