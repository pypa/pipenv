"""Minimal ``.pypirc`` support for ``pipenv publish``.

Only what pipenv needs:

* locate the config file (``--config-file`` flag > ``TWINE_CONFIG_FILE``
  environment variable > ``~/.pypirc``),
* parse ``[distutils] index-servers`` plus the named sections it declares,
* support the legacy style with no ``[distutils]`` section at all (a lone
  ``[pypi]``-style section with ``repository =`` is accepted),
* provide the built-in names ``pypi`` and ``testpypi`` so they work with no
  config file at all.

Credentials (``username`` / ``password`` / tokens) are never read, stored or
logged by this module.  Twine performs its own credential lookup when it is
invoked, so anything found here is ignored on purpose.

Resolution rules for a requested repository ``NAME``:

1. If the config file (when it exists) declares ``[distutils]
   index-servers``, ``NAME`` must appear in that list; otherwise the named
   section alone is consulted (legacy fallback).  A config that declares the
   name in ``index-servers`` but has no matching ``[NAME]`` section, or a
   custom section without a ``repository`` key, is a hard error (raised as
   :class:`PypircError`).
2. If the config file does not exist, it simply contributes nothing and the
   built-in table is consulted.
3. If the file exists but cannot be parsed, that is a hard error — pipenv
   never silently falls back to PyPI.

A section that exists but is not listed in ``index-servers`` is ignored, and
requesting a name the config does not define yields ``None`` so the caller
can fall back to the built-in table or report the missing section.
"""

from __future__ import annotations

import configparser
import os
from pathlib import Path

__all__ = [
    "BUILTIN_REPOSITORIES",
    "PypircError",
    "default_config_path",
    "resolve_config_path",
    "load_pypirc",
    "find_repository",
    "find_builtin",
]

BUILTIN_REPOSITORIES = {
    "pypi": "https://upload.pypi.org/legacy/",
    "testpypi": "https://test.pypi.org/legacy/",
}


class PypircError(Exception):
    """The config file exists but could not be read or parsed.

    Carries a message that names the file and the reason; callers are
    expected to render it as a user-facing error, never as a traceback.
    """


def default_config_path() -> Path:
    """Return the default config file location (``~/.pypirc``)."""
    return Path(os.path.expanduser("~/.pypirc"))


def resolve_config_path(
    flag_path: str | None = None,
    env: dict | None = None,
) -> Path:
    """Resolve which config file to consult.

    Precedence: ``flag_path`` (``--config-file``) > ``TWINE_CONFIG_FILE``
    environment variable > ``~/.pypirc``.  ``env`` is injectable for tests;
    defaults to ``os.environ``.
    """
    if flag_path:
        return Path(os.path.expanduser(flag_path))
    environ = os.environ if env is None else env
    env_path = environ.get("TWINE_CONFIG_FILE")
    if env_path:
        return Path(os.path.expanduser(env_path))
    return default_config_path()


def load_pypirc(path) -> dict | None:
    """Parse ``path`` and return a mapping of ``section -> {option: value}``.

    Section names match Twine exactly. Option keys are lower-cased.  Returns ``None`` when the
    file does not exist (which is always fine — callers fall back to the
    built-in table).  Raises :class:`PypircError` when the file exists but is
    unreadable or unparseable.
    """
    path = Path(path)
    if not path.exists():
        return None
    if not path.is_file():
        raise PypircError(f"{path}: not a regular file")

    parser = configparser.RawConfigParser()
    try:
        with open(path, encoding="utf-8") as handle:
            # Twine reads the same file for the upload and fails on the mark,
            # so stop before the distributions are checked.
            if handle.read(1) == "\ufeff":
                raise PypircError(
                    f"{path}: starts with a UTF-8 byte order mark, which Twine "
                    "cannot read. Save the file as UTF-8 without it."
                )
            handle.seek(0)
            parser.read_file(handle)
    except (configparser.Error, UnicodeDecodeError, OSError) as exc:
        raise PypircError(
            f"{path}: could not parse config file ({type(exc).__name__})"
        ) from exc

    config: dict[str, dict[str, str]] = {}
    for section in parser.sections():
        config[section] = {
            key.lower(): value.strip()
            for key, value in parser.items(section)
            if key in {"repository", "index-servers"}
        }
    return config


def _index_servers(config: dict) -> list[str] | None:
    distutils = config.get("distutils")
    if distutils is None:
        return None
    raw = distutils.get("index-servers")
    if raw is None:
        return None
    servers = raw.split()
    return servers


def find_repository(
    config: dict | None, name: str, *, path: Path | str = "~/.pypirc"
) -> str | None:
    """Look up ``name`` in a parsed config (or built-in table).

    Returns the repository URL, or ``None`` when the name is not defined
    anywhere (callers report that as “repository not found … consulted
    <path>“).  Raises :class:`PypircError` when the config is structurally
    invalid (index-servers declares the name but the section is missing, or
    a custom section defines no ``repository``).
    """
    target = name

    if config is None:
        return None

    servers = _index_servers(config)
    if servers is not None and target not in servers:
        # Not declared in this config; the caller may still fall back to the
        # built-in table or report the miss.
        return None

    section = config.get(target)
    if section is None:
        if servers is not None:
            raise PypircError(
                f"{path}: repository {name!r} is listed in the [distutils] "
                f"index-servers list but section [{name}] is missing"
            )
        return None

    if servers is None and name not in BUILTIN_REPOSITORIES:
        raise PypircError(f"{path}: list {name!r} in [distutils] index-servers for Twine")
    # Twine supplies URLs for its two built-ins. Keep the section as the
    # source so Twine also receives the configured credentials. An explicit
    # empty URL is still an error, even for a built-in.
    url = section.get("repository", BUILTIN_REPOSITORIES.get(target))
    if not url:
        raise PypircError(f"{path}: section [{name}] does not define a 'repository' key")
    return url


def find_builtin(name: str) -> str | None:
    """Return the built-in URL for ``name`` (case-insensitive), or ``None``."""
    return BUILTIN_REPOSITORIES.get(name.lower())
