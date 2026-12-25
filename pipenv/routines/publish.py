"""``pipenv publish`` — selection and destination resolution.

This module is the first half of ``pipenv publish`` (task T5).  The second
half (T6) plugs in here: after ``select_files`` and ``resolve_repository``
produce the artifacts and the target, T6 runs ``twine check``, the dry-run,
the confirmation prompt, and the upload.

Error model (read this before editing)
--------------------------------------
This module never prints a raw traceback and never calls ``sys.exit``.
Failures are signalled to the caller (:func:`do_publish`, and later T6) by
raising :class:`PublishError` subclasses:

* :class:`PublishError` — any user-facing failure. ``exit_code`` is ``1``.
* :class:`PublishUsageError` — usage/selection/destination errors: empty or
  unknown selection, conflicting flags/environment, unparseable or unknown
  repository configuration, refusal to use an insecure URL. ``exit_code`` is
  ``2``.

``do_publish`` (the ``cmd_publish`` entry point) catches ``PublishError``,
prints the message to stderr and returns the exit code; ``0`` means success.
``DistributionError``/``PypircError`` from the lower-level modules are
converted into ``PublishUsageError`` at the boundary.

Exit codes (whole command):

* ``0`` — uploaded/checked successfully (T6).
* ``1`` — failure (upload/check failure; also returned by this module until
  T6 lands its execution half — this module performs selection and
  resolution only, prints the summary, and reports that execution is not
  implemented yet).
* ``2`` — usage/selection errors (conflicting options, nothing selected,
  saved selection failed verification, bad repository configuration,
  insecure URL).

Selection rules
---------------
* With positional paths: they are resolved to absolute paths and validated
  (existence, no duplicate paths/basenames, valid wheels/sdists of a single
  release) via :func:`pipenv.utils.distributions.validate_selection`.
* Without positional paths: the saved build selection is loaded from
  ``pipenv build``'s state file.  Every recorded file is re-verified
  (existence, size, SHA-256).  Any mismatch is a hard error listing *every*
  problem — the saved selection can detect a modified artifact but cannot
  protect against a malicious local change between verification and upload
  (see the TOCTOU note in the docs).
* A missing/corrupt/empty saved selection is exit code 2 with instructions
  to run ``pipenv build`` or pass files explicitly.

Destination resolution
----------------------
Never derived from pipenv's configured pip index / ``default_source``.
Precedence:

1. Flags: ``--repository NAME`` / ``--repository-url URL`` (both together is
   an error, enforced here and in ``cli``).
2. Environment: ``TWINE_REPOSITORY`` / ``TWINE_REPOSITORY_URL`` (both set is
   an error; a flag of the *opposite* kind mixed with an env var is an
   error too).
3. ``.pypirc``: path from ``--config-file`` > ``TWINE_CONFIG_FILE`` >
   ``~/.pypirc``.  Missing file is fine.  File exists but is unparseable →
   hard error naming the path and the parse error; never a silent fallback
   to PyPI.  A ``NAME`` resolved from the config wins over the built-in
   table (so a config can redefine ``pypi``).
4. Default: ``https://upload.pypi.org/legacy/``.

Built-in names work with no config at all: ``pypi`` →
``https://upload.pypi.org/legacy/``, ``testpypi`` →
``https://test.pypi.org/legacy/``.

HTTPS enforcement: the final URL must be ``https://`` unless the host is
loopback (``localhost``, ``127.0.0.1``, ``::1``), in which case plain
``http://`` is allowed (needed by the local integration fixture).  Any other
scheme, a non-loopback ``http://``, or a missing host is a hard error.

Credentials embedded in a URL (``https://user:pass@host/``) are **stripped**
before the URL is returned, and a warning is printed.  Credentials never
reach argv, logs, or the dry-run output; ``display`` is always
``scheme://host[:port]/path`` without credentials.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from pipenv.patched.pip._vendor.rich.markup import escape as rich_escape
from pipenv.utils import console, err
from pipenv.utils.build_state import load_selection, selection_path, verify_selection
from pipenv.utils.distributions import (
    DistributionError,
    inspect_distribution,
    validate_selection,
)
from pipenv.utils.pypirc import (
    PypircError,
    find_builtin,
    find_repository,
    load_pypirc,
    resolve_config_path,
)

__all__ = [
    "PublishError",
    "PublishUsageError",
    "ResolvedRepository",
    "select_files",
    "resolve_repository",
    "format_summary",
    "do_publish",
    "DEFAULT_REPOSITORY_URL",
]

DEFAULT_REPOSITORY_URL = "https://upload.pypi.org/legacy/"

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class PublishError(Exception):
    """A user-facing publish failure. ``exit_code`` doubles as the CLI exit code."""

    exit_code = 1


class PublishUsageError(PublishError):
    """Usage/selection/destination error. Maps to exit code 2."""

    exit_code = 2


@dataclass(frozen=True)
class ResolvedRepository:
    """The destination a publish would upload to.

    ``url``     — effective upload URL; never contains userinfo.
    ``source``  — one of ``flag``, ``env``, ``pypirc``, ``builtin``, ``default``;
                  describes where the URL came from (a direct
                  ``--repository-url``/``TWINE_REPOSITORY_URL`` value is
                  ``flag``/``env``; a named repository resolved against the
                  config file is ``pypirc``; a built-in name is ``builtin``).
    ``display`` — ``scheme://host[:port]/path`` only; safe to print.
    """

    url: str
    source: str
    display: str


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------


def _project_directory(state) -> Path:
    """Best-effort project directory for the state's project.

    Falls back to the process cwd when the state carries no usable project
    (publish must work in directories with no Pipfile).
    """
    project = getattr(state, "project", None)
    pipfile = getattr(project, "pipfile", None)
    directory = getattr(pipfile, "project_directory", None)
    if directory:
        return Path(directory).resolve()
    return Path.cwd().resolve()


def _no_selection_message(project_dir: Path, cache_dir) -> str:
    state_file = selection_path(project_dir, cache_dir=cache_dir)
    return (
        "nothing to publish: no distribution files were given and no saved "
        "build selection was found.\n"
        "Run `pipenv build` first, or pass the files explicitly: "
        "`pipenv publish path/to/dist.whl path/to/dist.tar.gz`.\n"
        f"Saved selections are stored at {state_file}."
    )


def select_files(args, state, *, cache_dir=None):
    """Resolve the artifacts to publish.

    Returns the list of :class:`~pipenv.utils.distributions.DistributionInfo`
    in selection order. Raises :class:`PublishUsageError` (exit code 2) on any
    selection problem.
    """
    paths = getattr(args, "paths", None) or []
    if paths:
        resolved = [Path(p).expanduser().resolve() for p in paths]
        try:
            return validate_selection(resolved)
        except DistributionError as exc:
            raise PublishUsageError(str(exc)) from exc

    project_dir = _project_directory(state)
    selection = load_selection(project_dir, cache_dir=cache_dir)
    if selection is None:
        raise PublishUsageError(_no_selection_message(project_dir, cache_dir))

    if not selection.files:
        raise PublishUsageError(
            "saved build selection contains no files; run `pipenv build` "
            "to record a fresh selection."
        )

    ok, problems = verify_selection(selection)
    if not ok:
        details = "\n".join(f"  - {problem}" for problem in problems)
        raise PublishUsageError(
            "saved build selection failed verification; refusing to publish "
            "artifacts that changed since the build:\n"
            f"{details}\n"
            "Re-run `pipenv build` to record a fresh selection. "
            "Note: the saved selection only detects changes, it cannot prove "
            "the files were not modified and restored."
        )

    infos = []
    for entry in selection.files:
        try:
            infos.append(inspect_distribution(entry.path))
        except DistributionError as exc:
            raise PublishUsageError(f"{entry.filename}: {exc}") from exc

    try:
        return validate_selection([info.path for info in infos])
    except DistributionError as exc:
        raise PublishUsageError(str(exc)) from exc


# ---------------------------------------------------------------------------
# Destination resolution
# ---------------------------------------------------------------------------


def _host_display(host: str, port) -> str:
    host = host.lower()
    if ":" in host:  # IPv6 literal — needs brackets in URLs
        host = f"[{host}]"
    return f"{host}:{port}" if port is not None else host


def _redact(url: str) -> str:
    """Strip userinfo (and fragment) from a URL for safe display in errors."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return "<unparseable URL>"
    if parsed.username is None and parsed.password is None:
        return url
    try:
        host = _host_display(parsed.hostname or "", parsed.port)
    except ValueError:
        host = parsed.hostname or ""
    return urlunsplit((parsed.scheme, host, parsed.path, parsed.query, ""))


def _finalize(url: str, source: str) -> ResolvedRepository:
    url = url.strip()
    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise PublishUsageError(f"unparseable repository URL: {exc}") from exc

    scheme = (parsed.scheme or "").lower()
    redacted = _redact(url)
    try:
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise PublishUsageError(f"{redacted}: invalid host or port: {exc}") from exc

    if not scheme or not hostname:
        raise PublishUsageError(
            f"{redacted} is not a valid repository URL; it must be an absolute "
            "URL such as https://upload.pypi.org/legacy/"
        )

    host = hostname.lower()
    if scheme == "http":
        if host not in _LOOPBACK_HOSTS:
            raise PublishUsageError(
                f"refusing insecure repository URL {redacted}: http is only "
                f"allowed for loopback hosts ({', '.join(sorted(_LOOPBACK_HOSTS))}); "
                "everything else must use https"
            )
    elif scheme != "https":
        raise PublishUsageError(
            f"refusing repository URL {redacted}: only https:// is supported "
            "(http is allowed for loopback hosts only)"
        )

    hostport = _host_display(hostname, port)
    path = parsed.path or "/"

    if parsed.username is not None or parsed.password is not None:
        err.print(
            "[yellow]warning: repository URL embeds credentials; they are "
            "stripped and will not be used for authentication - use keyring, "
            ".pypirc, or TWINE_USERNAME/TWINE_PASSWORD instead[/yellow]"
        )
    # Credentials are always dropped, along with the fragment.
    clean_url = urlunsplit((scheme, hostport, path, parsed.query, ""))
    display = f"{scheme}://{hostport}{path}"
    return ResolvedRepository(url=clean_url, source=source, display=display)


def resolve_repository(args) -> ResolvedRepository:
    """Resolve the upload destination from flags, environment and .pypirc.

    Raises :class:`PublishUsageError` on any conflict or misconfiguration.
    """
    flag_name = getattr(args, "repository", None) or None
    flag_url = getattr(args, "repository_url", None) or None
    env_name = os.environ.get("TWINE_REPOSITORY") or None
    env_url = os.environ.get("TWINE_REPOSITORY_URL") or None

    if flag_name and flag_url:
        raise PublishUsageError(
            "--repository and --repository-url are mutually exclusive; pick one"
        )
    if env_name and env_url:
        raise PublishUsageError(
            "TWINE_REPOSITORY and TWINE_REPOSITORY_URL are both set; unset one of them"
        )
    if flag_name and env_url:
        raise PublishUsageError(
            "--repository conflicts with TWINE_REPOSITORY_URL (a named "
            "repository mixed with a direct URL); pass only one of them"
        )
    if flag_url and env_name:
        raise PublishUsageError(
            "--repository-url conflicts with TWINE_REPOSITORY (a direct URL "
            "mixed with a named repository); pass only one of them"
        )

    # Precedence: a flag wins over an env var of the same kind.
    url = flag_url or env_url
    if url:
        return _finalize(url, source="flag" if flag_url else "env")

    name = flag_name or env_name
    if not name:
        return _finalize(DEFAULT_REPOSITORY_URL, source="default")

    config_path = resolve_config_path(getattr(args, "config_file", None))
    try:
        config = load_pypirc(config_path)
        found = find_repository(config, name, path=config_path)
    except PypircError as exc:
        raise PublishUsageError(str(exc)) from exc
    if found is not None:
        return _finalize(found, source="pypirc")
    builtin = find_builtin(name)
    if builtin is not None:
        return _finalize(builtin, source="builtin")
    raise PublishUsageError(
        f"repository {name!r} was not found: no built-in repository with that "
        f"name and no [{name}] section in {config_path} (the config file that "
        "was consulted). Add the section there, or pass --repository-url."
    )


# ---------------------------------------------------------------------------
# Summary rendering (consumed by T6)
# ---------------------------------------------------------------------------


def format_summary(infos, repo: ResolvedRepository, *, json_output: bool = False) -> str:
    """Render the release summary.

    ``json_output=True`` returns a JSON document (for stdout when ``--json``
    is passed); otherwise a human-readable summary. Never contains
    credentials — ``repo.display`` is the credential-free display URL.
    """
    name = infos[0].normalized_name if infos else "unknown"
    version = infos[0].version if infos else "unknown"
    if json_output:
        payload = {
            "target": repo.display,
            "source": repo.source,
            "name": name,
            "version": version,
            "files": [
                {
                    "filename": info.filename,
                    "path": str(info.path),
                    "kind": info.kind,
                    "size": info.size,
                    "sha256": info.sha256,
                }
                for info in infos
            ],
        }
        return json.dumps(payload, indent=2)
    lines = [
        f"Target: {repo.display} (source: {repo.source})",
        f"Release: {name} {version}",
    ]
    lines.extend(
        f"  {info.filename}  {info.size} bytes  sha256={info.sha256}" for info in infos
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Entry point (execution half is T6)
# ---------------------------------------------------------------------------


def do_publish(args, state) -> int:
    """Entry point for ``pipenv publish``; see the module docstring.

    Task T5 wires selection and destination resolution.  Until T6 lands,
    this prints the resolved summary and reports that execution is not
    implemented yet; nothing is uploaded.
    """
    try:
        infos = select_files(args, state)
        repo = resolve_repository(args)
    except PublishError as exc:
        err.print(f"[red]{rich_escape(str(exc))}[/red]")
        return exc.exit_code

    summary = format_summary(infos, repo, json_output=bool(getattr(args, "json", False)))
    if getattr(args, "json", False):
        print(summary)
    else:
        console.print(summary)
    err.print(
        "[yellow]pipenv publish: the upload execution is not implemented yet "
        "(task T6); nothing was uploaded.[/yellow]"
    )
    return 1
