"""``pipenv publish`` — selection, destination resolution, execution.

This module implements ``pipenv publish`` end to end: it selects the
artifacts (explicit paths or the saved build selection), resolves the
destination repository, prints the release summary, runs
``twine check --strict``, optionally performs a dry run, asks for
confirmation, re-verifies the artifact digests, and uploads via twine.

Error model (read this before editing)
--------------------------------------
This module never prints a raw traceback and never calls ``sys.exit``.
Failures are signalled to the caller (:func:`do_publish`) by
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

* ``0`` — uploaded (or every file skipped) successfully; also the dry-run
  exit code.
* ``1`` — failure: ``twine check`` failed, the upload failed, a selected
  file changed before upload, twine is missing, or twine's output could not
  be parsed (every file is reported failed).
* ``2`` — usage/selection errors (conflicting options, nothing selected,
  saved selection failed verification, bad repository configuration,
  insecure URL, ``--skip-existing`` for a non-PyPI host, confirmation
  refused or unavailable).

Execution notes
---------------
* ``twine check --strict`` is the only external call made in ``--dry-run``
  mode; it is offline. A dry run performs no network access, no credential
  lookup and no backend execution.
* Credentials are never placed on the command line. Twine reads
  ``TWINE_*`` environment variables, keyring and ``.pypirc`` itself.
* When the target was resolved from a configured section, Twine receives
  ``--repository NAME`` and the same configuration path. Built-ins without
  configuration use an empty config. Other targets use ``--repository-url``.
* ``--build`` runs ``pipenv build`` first (see :mod:`pipenv.routines.build`),
  then proceeds with the freshly saved selection — exactly the artifacts the
  build just moved into ``dist/``.  It is rejected with exit code 2, before
  anything runs, when combined with ``--dry-run`` (a dry run must not build
  anything), positional paths (mutually exclusive with ``--build``), or
  ``--non-interactive`` (a combined build+publish runs project-controlled
  code and always requires an interactive confirmation; CI must run
  ``pipenv build`` and ``pipenv publish`` as separate jobs). The build
  subprocess environment is scrubbed of ``TWINE_*`` by the build routine; the
  upload step receives the normal process environment. If the build fails,
  publish exits with the build's exit code before uploading anything; the
  build already invalidated the previous saved selection.
* Confirmation prompt: when ``--build`` produced the artifacts, the prompt
  states that the build backend executed project-controlled code and lists
  exactly which files will be uploaded.
* ``--skip-existing`` is honoured only for the PyPI and TestPyPI hosts.
  It reports files as "skipped", never as "verified".
* twine's combined stdout/stderr is parsed to classify each file as
  uploaded / skipped / failed / unattempted. The first failure stops the
  batch; files after the failed one are reported unattempted. Output is
  scrubbed (all ``TWINE_*`` environment values, URL userinfo, and
  ``password=``/``token=`` query parameters) before it is printed.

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

Credentials embedded in a direct URL (``https://user:pass@host/``) are **stripped**
before the URL is returned, and a warning is printed. Configured URLs with
embedded credentials and URLs with queries are rejected. Credentials never
reach argv, logs, or the dry-run output; ``display`` is always
``scheme://host[:port]/path`` without credentials.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from contextlib import redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from pipenv.patched.pip._vendor.rich.markup import escape as rich_escape
from pipenv.routines import build as _build_routine
from pipenv.utils import console, err
from pipenv.utils.build_state import load_selection, selection_path, verify_selection
from pipenv.utils.distributions import (
    DistributionError,
    sha256_file,
    validate_selection,
)
from pipenv.utils.publish_tools import ToolUnavailableError, require_tool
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
    ``name``    — the repository *name* when resolved via a name (flag, env,
                  pypirc section, or built-in); ``None`` for direct-URL and
                  default resolution. Used to pass ``--repository NAME`` to
                  twine (letting twine apply env/keyring/config natively)
                  instead of ``--repository-url URL``.
    """

    url: str
    source: str
    display: str
    name: str | None = None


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

    try:
        infos = validate_selection([entry.path for entry in selection.files])
    except DistributionError as exc:
        raise PublishUsageError(str(exc)) from exc
    for info, entry in zip(infos, selection.files, strict=True):
        if info.sha256 != entry.sha256 or info.size != entry.size:
            raise PublishUsageError(f"{info.filename} changed during verification")
    return infos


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
    try:
        host = _host_display(parsed.hostname or "", parsed.port)
    except ValueError:
        host = parsed.hostname or ""
    return urlunsplit((parsed.scheme, host, parsed.path, "", ""))


def _finalize(url: str, source: str, name: str | None = None) -> ResolvedRepository:
    url = url.strip()
    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise PublishUsageError(f"unparseable repository URL: {exc}") from exc

    if parsed.query:
        raise PublishUsageError("Repository URLs cannot contain query parameters")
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
        if source == "pypirc":
            raise PublishUsageError(
                "Remove embedded credentials from the .pypirc repository URL"
            )
        err.print(
            "[yellow]warning: repository URL embeds credentials; they are "
            "stripped and will not be used for authentication - use keyring, "
            ".pypirc, or TWINE_USERNAME/TWINE_PASSWORD instead[/yellow]"
        )
    # Credentials are always dropped, along with the fragment.
    clean_url = urlunsplit((scheme, hostport, path, parsed.query, ""))
    display = f"{scheme}://{hostport}{path}"
    return ResolvedRepository(url=clean_url, source=source, display=display, name=name)


def resolve_repository(args) -> ResolvedRepository:
    """Resolve the upload destination from flags, environment and .pypirc.

    Raises :class:`PublishUsageError` on any conflict or misconfiguration.
    """
    if (
        getattr(args, "repository", None) == ""
        or getattr(args, "repository_url", None) == ""
    ):
        raise PublishUsageError("An explicit repository name or URL cannot be empty")
    flag_name = getattr(args, "repository", None) or None
    flag_url = getattr(args, "repository_url", None) or None
    for variable in ("TWINE_REPOSITORY", "TWINE_REPOSITORY_URL"):
        if variable in os.environ and not os.environ[variable].strip():
            raise PublishUsageError(
                f"{variable} is blank. Set a destination or unset the variable."
            )
    env_name = os.environ.get("TWINE_REPOSITORY")
    env_url = os.environ.get("TWINE_REPOSITORY_URL")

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
        return _finalize(found, source="pypirc", name=name)
    builtin = find_builtin(name)
    if builtin is not None:
        return _finalize(
            builtin, source="builtin", name=name.lower() if config is None else None
        )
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
# Execution (T6)
# ---------------------------------------------------------------------------


# Hosts for which ``--skip-existing`` is honoured. Anywhere else it is a
# usage error: silently "skipping" on an arbitrary index could mask a
# mistaken target.
_SKIP_EXISTING_HOSTS = frozenset({"upload.pypi.org", "test.pypi.org"})

_ANSI_RE = re.compile(r"\x1b\[\??[0-9;]*[A-Za-z]")
_TWINE_ACTION_RE = re.compile(r"\b(Uploading|Skipping)(?:\s+|$)(.*)")


_TWINE_PROMPTS = (
    "Enter your username: ",
    "Enter your password: ",
    "Enter your API token: ",
)


def _capture_upload(stream):
    """Show only known prompts live. Buffer everything else for redaction."""
    output = []
    # Twine flushes prompts without a newline and waits for terminal input.
    # Reading a whole line here would block until the user answered.
    prefix = ""
    while char := stream.read(1):
        prefix += char
        if prefix in _TWINE_PROMPTS:
            sys.stderr.write(prefix)
            sys.stderr.flush()
        elif any(prompt.startswith(prefix) for prompt in _TWINE_PROMPTS):
            continue
        else:
            output.append(prefix)
            if char != "\n":
                output.append(stream.readline())
        prefix = ""
    return "".join(output) + prefix


def _run(cmd):
    """Run *cmd*, capturing combined stdout+stderr as text.

    Module-level so tests can monkeypatch it. Never raises for a non-zero
    exit code; raises ``OSError`` if the process cannot be started.
    """
    with subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        # Encourage Rich to keep upload messages on one line even on pipes.
        # Some terminals still wrap them, so the parser handles both forms.
        env={**os.environ, "COLUMNS": "512"},
        text=True,
        errors="replace",
    ) as process:
        if "upload" in cmd and "--non-interactive" not in cmd:
            output = _capture_upload(process.stdout)
        else:
            output = process.stdout.read()
        return subprocess.CompletedProcess(cmd, process.wait(), stdout=output)


def _redact_output(text):
    """Scrub secrets from captured twine output before it is printed/logged.

    Removes: (a) the value of every ``TWINE_*`` environment variable,
    (b) userinfo (``user:pass@``) from any URL, (c) ``password=``/``token=``
    query parameters.
    """
    if not text:
        return text
    for key, value in os.environ.items():
        if key.startswith("TWINE_") and value:
            text = text.replace(value, "***")
    # userinfo in URLs: scheme://user[:password]@host
    text = re.sub(r"([a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s@]*(:[^/\s@]*)?@", r"\1***@", text)
    # password= / token= query parameters (any case)
    text = re.sub(r"(?i)(password|token)=[^&\s]*", r"\1=***", text)
    return text


def _classify_uploads(output, filenames, returncode):
    """Classify each file as uploaded / skipped / failed / unattempted.

    twine aborts the batch on the first failure, so in a failing run the
    last attempted (non-skipped) file is the failed one and everything after
    it is unattempted. Files skipped via ``--skip-existing`` are reported as
    skipped, never as uploaded or verified. If the output contains no
    per-file lines at all, every file is reported failed. A successful process must
    account for each selected filename.
    """
    text = _ANSI_RE.sub("", output or "")
    attempted = []
    skipped = []
    action = None
    name = ""
    for line in text.splitlines():
        # Rich can wrap after the verb and again within a long filename.
        # A new action always starts a fresh record, even after a partial one.
        match = _TWINE_ACTION_RE.search(line)
        if match:
            action, fragment = match.groups()
            name = ""
        elif action and line.strip():
            fragment = line
        else:
            action = None
            continue

        if action == "Skipping":
            fragment = fragment.partition(" because")[0]
        name += fragment.strip()
        if name in filenames:
            records = attempted if action == "Uploading" else skipped
            if name not in records:
                records.append(name)
            action = None
        elif not any(f.startswith(name) for f in filenames):
            # Discard banners and unrelated output immediately.
            action = None

    attempted_set = set(attempted)
    skipped_set = set(skipped)
    uploaded = [f for f in filenames if f in attempted_set and f not in skipped_set]
    skipped_list = [f for f in filenames if f in skipped_set]

    if returncode == 0:
        # A successful process alone cannot distinguish uploads from skips.
        return {
            "uploaded": uploaded,
            "skipped": skipped_list,
            "failed": [
                f for f in filenames if f not in attempted_set and f not in skipped_set
            ],
            "unattempted": [],
        }

    # Twine can sort wheels ahead of sdists regardless of CLI order.
    active = [f for f in attempted if f not in skipped_set]
    if active:
        failed = [active[-1]]
        uploaded = active[:-1]
        unattempted = [
            f for f in filenames if f not in attempted_set and f not in skipped_set
        ]
    else:
        failed = [f for f in filenames if f not in skipped_set]
        uploaded = []
        unattempted = []
    return {
        "uploaded": uploaded,
        "skipped": skipped_list,
        "failed": failed,
        "unattempted": unattempted,
    }


def _print_report(outcome, *, json_output=False):
    lines = []
    for group in ("uploaded", "skipped", "failed", "unattempted"):
        names = outcome[group]
        lines.append(f"{group.capitalize()} ({len(names)}):")
        if names:
            lines.extend(f"  {name}" for name in names)
        else:
            lines.append("  none")
    body = "\n".join(lines)
    if json_output:
        err.print(body)
    else:
        console.print(body)


def _changed_files(infos):
    """Re-hash selected files; return a list of problem descriptions."""
    problems = []
    for info in infos:
        try:
            digest = sha256_file(info.path)
            size = Path(info.path).stat().st_size
        except OSError as exc:
            problems.append(f"{info.filename}: unreadable ({exc})")
            continue
        if digest != info.sha256:
            problems.append(f"{info.filename}: sha256 changed since selection")
        elif size != info.size:
            problems.append(f"{info.filename}: size changed since selection")
    return problems


def _confirm_upload(name, version, display, *, build=False, files=()) -> bool:
    """Ask the user to confirm the upload. Returns True to proceed.

    When ``build`` is set, the prompt also states that the build backend
    executed project-controlled code and lists exactly which files will be
    uploaded.
    """
    if build:
        file_lines = "\n".join(f"  {path}" for path in files)
        prompt = (
            "The build backend executed project-controlled code; "
            "the artifacts below were produced by it.\n"
            f"The following files will be uploaded:\n{file_lines}\n"
            f"Upload {name} {version} to {display}? [y/N] "
        )
    else:
        prompt = f"Upload {name} {version} to {display}? [y/N] "
    try:
        if not sys.stdin.isatty():
            err.print(
                "[red]cannot confirm upload: standard input is not a TTY; "
                "pass --non-interactive in automation[/red]"
            )
            return False
        sys.stderr.write(prompt)
        sys.stderr.flush()
        answer = sys.stdin.readline()
    except (EOFError, OSError):
        answer = ""
    if answer.strip().lower() in ("y", "yes"):
        return True
    err.print("aborted: no files were uploaded.")
    return False


def _check_build_request(args) -> str | None:
    """Return an error message if ``--build`` is combined with unsupported
    options, otherwise ``None``.

    Must run before any build, selection or network access happens.
    """
    if getattr(args, "dry_run", False):
        return (
            "--build cannot be combined with --dry-run: a dry run must not "
            "execute the build backend or touch dist/. Run `pipenv build` "
            "first, then `pipenv publish --dry-run`."
        )
    if getattr(args, "paths", None):
        return (
            "--build cannot be combined with explicit paths: --build publishes "
            "exactly the artifacts produced by the build. Drop the paths or "
            "drop --build."
        )
    if getattr(args, "non_interactive", False):
        return (
            "--build cannot be combined with --non-interactive: a combined "
            "build+publish runs project-controlled code and requires an "
            "interactive confirmation. In automation, run `pipenv build` and "
            "`pipenv publish --non-interactive` as separate steps."
        )
    return None


def _run_build(args, state) -> int | None:
    """Run the build routine for ``--build``.

    Returns ``None`` on success, or the exit code the caller should return on
    failure. The build routine has already printed its own error message
    (including that the previous saved selection was discarded); we add a
    short publish-side note so the failure does not look like a selection
    problem.
    """
    build_args = argparse.Namespace(
        wheel_only=False,
        sdist_only=False,
        no_isolation=False,
        json=False,
    )
    # Only the publish summary belongs on stdout for --json.
    with redirect_stdout(sys.stderr):
        code = _build_routine.do_build(build_args, state)
    if code == 0:
        return None
    err.print(
        "[red]pipenv publish aborted: the build failed, so nothing was uploaded. "
        "The previously saved build selection was discarded by the build.[/red]"
    )
    return code


def do_publish(args, state) -> int:
    """Entry point for ``pipenv publish``; see the module docstring."""
    if getattr(args, "build", False):
        build_error = _check_build_request(args)
        if build_error is not None:
            err.print(f"[red]{rich_escape(build_error)}[/red]")
            return 2
        if not sys.stdin or not sys.stdin.isatty():
            err.print(
                "--build requires an interactive terminal before running project code."
            )
            return 2
        build_code = _run_build(args, state)
        if build_code is not None:
            return build_code

    try:
        infos = select_files(args, state)
        repo = resolve_repository(args)
    except PublishError as exc:
        err.print(f"[red]{rich_escape(str(exc))}[/red]")
        return exc.exit_code

    skip_existing = bool(getattr(args, "skip_existing", False))
    if skip_existing:
        host = (urlsplit(repo.url).hostname or "").lower()
        if host not in _SKIP_EXISTING_HOSTS:
            err.print(
                f"[red]--skip-existing is only allowed for repositories hosted "
                f"on upload.pypi.org or test.pypi.org (got {host or 'unknown host'}).[/red]"
            )
            return 2

    json_output = bool(getattr(args, "json", False))
    summary = format_summary(infos, repo, json_output=json_output)
    if json_output:
        print(summary)
    else:
        console.print(summary, markup=False)

    try:
        twine_cmd = require_tool("twine", "check and upload distributions")
    except ToolUnavailableError as exc:
        err.print(f"[red]{exc}[/red]")
        return 1

    files = [str(info.path) for info in infos]

    try:
        check = _run([*twine_cmd, "check", "--strict", *files])
    except OSError as exc:
        err.print(f"[red]Failed to run twine: {exc}[/red]")
        return 1
    check_output = _redact_output(check.stdout or "")
    if check.returncode != 0:
        if check_output.strip():
            err.print(check_output, markup=False)
        err.print("[red]twine check failed; aborting before upload.[/red]")
        return 1
    if check_output.strip():
        err.print(check_output, markup=False)

    if getattr(args, "dry_run", False):
        message = (
            f"Dry run: {len(infos)} file(s) would be uploaded to {repo.display}. "
            "No files were uploaded."
        )
        if json_output:
            err.print(message)
        else:
            console.print(message)
        return 0

    if not getattr(args, "non_interactive", False):
        build_requested = bool(getattr(args, "build", False))
        if not _confirm_upload(
            infos[0].normalized_name,
            infos[0].version,
            repo.display,
            build=build_requested,
            files=[str(info.path) for info in infos],
        ):
            return 2

    changed = _changed_files(infos)
    if changed:
        err.print(
            "[red]Refusing to upload: the selected files changed since they "
            "were inspected:[/red]"
        )
        for problem in changed:
            err.print(f"  {problem}")
        return 1

    cmd = [*twine_cmd, "upload"]
    if getattr(args, "non_interactive", False):
        cmd.append("--non-interactive")
    if skip_existing:
        cmd.append("--skip-existing")
    if repo.name:
        # Twine does not read TWINE_CONFIG_FILE. Pass the same config we checked
        # and recheck after the confirmation prompt before using its credentials.
        try:
            if resolve_repository(args) != repo:
                raise PublishUsageError("Repository changed before upload")
        except PublishError as exc:
            err.print(str(exc), markup=False)
            return exc.exit_code
        if repo.source == "pypirc":
            config_path = resolve_config_path(getattr(args, "config_file", None))
            cmd.extend(["--config-file", str(config_path)])
        else:
            cmd.extend(["--config-file", os.devnull])
        cmd.extend(["--repository", repo.name])
    else:
        cmd.extend(["--repository-url", repo.url])
    cmd.extend(files)

    try:
        result = _run(cmd)
    except OSError as exc:
        err.print(f"[red]Failed to run twine: {exc}[/red]")
        return 1
    output = _redact_output(result.stdout or "")
    if output.strip():
        err.print(output, markup=False)

    outcome = _classify_uploads(
        result.stdout, [info.filename for info in infos], result.returncode
    )
    _print_report(outcome, json_output=json_output)
    return 1 if result.returncode or outcome["failed"] or outcome["unattempted"] else 0
