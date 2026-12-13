"""Registry for Pipenv's bundled resolver backends.

To add a backend, register it in :data:`REGISTRY` below.
"""
from __future__ import annotations

from pipenv.resolver.backends.base import REGISTRY, Backend
from pipenv.resolver.backends.pip import PipBackend
from pipenv.resolver.backends.pure_python import PurePythonBackend
from pipenv.resolver.backends.uv import UvBackend

# Used when the CLI, environment, and Pipfile leave the backend unset.
DEFAULT_BACKEND_NAME = "pure-python"

# Populate the registry on import.  The dict object lives on
# ``pipenv.resolver.backends.base`` so it is shared — tests that
# monkey-patch via ``mock.patch.dict`` see the same dict no matter
# which module they reach for.
REGISTRY["pip"] = PipBackend
REGISTRY["pure-python"] = PurePythonBackend
# gh-6109: the uv backend shells out to a system ``uv`` binary; its
# ``is_available()`` gates dispatch so a missing binary fails loud.
REGISTRY["uv"] = UvBackend


def get_backend(name: str) -> Backend:
    """Look up a backend by registry key.

    Parameters
    ----------
    name
        Backend name, e.g. ``"pip"``.

    Returns
    -------
    Backend
        The backend instance (NOT the class).  Instantiated on demand
        so the registry can hold either classes or module-level
        singletons; both shapes round-trip cleanly through this call.

    Raises
    ------
    KeyError
        If ``name`` is not registered.  The message names the bad
        backend AND lists the available ones so users can recover
        from a typo without having to read the source.  This is the
        "fail-loud" behaviour required by the maintainer sign-off
        (2026-05-12, answer 4).
    """
    if name not in REGISTRY:
        available = ", ".join(sorted(REGISTRY)) or "(none registered)"
        raise KeyError(
            f"unknown resolver backend {name!r}; available: {available}"
        )
    entry = REGISTRY[name]
    # The registry may hold either backend *classes* (the in-tree shape
    # used for ``PipBackend``) or pre-instantiated *singletons* (useful
    # for tests and for future backends that need to hold connection
    # state across calls).  Instantiate if we got a class, otherwise
    # return the instance directly.
    if isinstance(entry, type):
        return entry()
    return entry


def list_backends() -> list[str]:
    """Return the sorted list of registered backend names."""
    return sorted(REGISTRY)


__all__ = [
    "Backend",
    "DEFAULT_BACKEND_NAME",
    "PipBackend",
    "PurePythonBackend",
    "REGISTRY",
    "UvBackend",
    "get_backend",
    "list_backends",
]
