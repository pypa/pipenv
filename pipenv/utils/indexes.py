from __future__ import annotations

import os
import re
import shlex
from collections.abc import Mapping

from pipenv.exceptions import PipenvUsageError
from pipenv.utils.constants import MYPY_RUNNING

from .internet import (
    _extract_host_port,
    _strip_credentials_from_url,
    create_mirror_source,
    is_pypi_url,
)

if MYPY_RUNNING:
    from pipenv.project import Project, TSource  # noqa


def get_insecure_source_host(url, verify_ssl):
    """Return the ``--trusted-host`` value for a source, or ``None``.

    ``--trusted-host`` is a hostname allowlist; it's meaningless for a
    hostless URL (file:// has no host to trust or distrust) and pip's own
    source-is-verified bookkeeping (verify_ssl) has no way to express "not
    applicable" - it's a plain bool (see the ``Source`` model in
    ``pipenv/utils/pipfile_models``). Skipping on a missing host
    avoids emitting the nonsensical literal "--trusted-host None" regardless
    of what verify_ssl says.

    Only the hostname and optional port are returned, never URL credentials.
    Keep the name descriptive of that value: CodeQL treats names containing
    ``trusted`` as sources of secrets (code-scanning alert #27).
    """
    if verify_ssl:
        return None
    host, port = _extract_host_port(url)
    if not host:
        return None
    return f"{host}:{port}" if port is not None else host


def _normalize_trusted_host(trusted_host):
    if "$" in trusted_host:
        return trusted_host
    # A trailing-dot FQDN names the same host as the bare form, as in
    # is_url_equal and is_pypi_url, with or without an explicit port.
    normalized = trusted_host.lower()
    if normalized.endswith("."):
        normalized = normalized[:-1]
    return normalized.replace(".:", ":", 1)


def is_trusted_host(url, trusted_hosts):
    """Match a complete hostname and, if specified, the exact port."""
    if not trusted_hosts:
        return False
    host, port = _extract_host_port(url)
    if host is None:
        return False
    if "$" not in host and host.endswith(".") and not host.endswith("]."):
        host = host[:-1]
    normalized = {
        _normalize_trusted_host(th) for th in trusted_hosts if isinstance(th, str) and th
    }
    return host in normalized or (port is not None and f"{host}:{port}" in normalized)


def prepare_pip_source_args(sources, pip_args=None):
    """Build pip CLI args for ``sources``.

    Credentials embedded in source URLs are stripped before they are added
    to the argument list — argv is exposed to other local users via
    ``ps aux`` and ``/proc/<pid>/cmdline``, so passing secrets there leaks
    them.  Pip recovers the credentials from a netrc file that pipenv
    writes alongside the subprocess invocation (or from any user-configured
    keyring/netrc).  See GHSA-8xgg-v3jj-95m2.
    """

    def _add_trusted_host_if_needed(url, verify_ssl):
        host_and_port = get_insecure_source_host(url, verify_ssl)
        if host_and_port:
            pip_args.extend(["--trusted-host", host_and_port])

    if pip_args is None:
        pip_args = []
    if sources:
        # Add the source to pip.
        package_url = sources[0].get("url")
        if not package_url:
            raise PipenvUsageError("[[source]] section does not contain a URL.")
        sanitized_url, _ = _strip_credentials_from_url(package_url)
        pip_args.extend(["-i", sanitized_url])
        _add_trusted_host_if_needed(sanitized_url, sources[0].get("verify_ssl", True))
        # Add additional sources as extra indexes.
        if len(sources) > 1:
            for source in sources[1:]:
                url = source.get("url")
                if not url:  # not harmless, just don't continue
                    continue
                sanitized_extra_url, _ = _strip_credentials_from_url(url)
                pip_args.extend(["--extra-index-url", sanitized_extra_url])
                _add_trusted_host_if_needed(
                    sanitized_extra_url, source.get("verify_ssl", True)
                )
    return pip_args


def apply_trusted_hosts(source, trusted_hosts):
    """Apply per-call trust to the selected endpoint without editing stored sources."""
    if (
        source.get("url")
        and source.get("verify_ssl", True)
        and is_trusted_host(source["url"], trusted_hosts)
    ):
        return {**source, "verify_ssl": False}
    return source


def get_project_index(
    project: Project,
    index: str | TSource | None = None,
    trusted_hosts: list[str] | None = None,
) -> TSource:
    from pipenv.utils.internet import is_valid_url
    from pipenv.utils.sources import SourceNotFound

    if isinstance(index, Mapping):
        source = project.sources.find_source(index.get("url"))
        return apply_trusted_hosts(source, trusted_hosts)
    try:
        source = project.sources.find_source(index)
    except SourceNotFound as exc:
        # If the index is not found and it's not a valid URL, raise an error
        if not is_valid_url(index):
            available_sources = ", ".join(
                f"'{s.get('name')}'" for s in project.sources.all if s.get("name")
            )
            raise PipenvUsageError(
                f"Index '{index}' was not found in Pipfile sources and is not a valid URL.\n"
                f"Available sources: {available_sources or 'none'}\n"
                f"Hint: Use a valid URL or add the index to your Pipfile [[source]] section."
            ) from exc
        src_name = project.sources.src_name_from_url(index)
        source = {"url": index, "verify_ssl": True, "name": src_name}
    return apply_trusted_hosts(source, trusted_hosts)


def get_source_list(
    project: Project,
    index: str | TSource | None = None,
    extra_indexes: str | list[str] | None = None,
    trusted_hosts: list[str] | None = None,
    pypi_mirror: str | None = None,
    *,
    lockfile_sources: list[TSource] | None = None,
    preserve_names: bool = False,
) -> list[TSource]:
    base_sources = project.sources.all if lockfile_sources is None else lockfile_sources
    sources = base_sources[:]
    if index:
        sources.append(get_project_index(project, index))
    if isinstance(extra_indexes, str):
        extra_indexes = [extra_indexes]
    for extra_index in extra_indexes or ():
        sources.append(get_project_index(project, extra_index))

    # Resolve mirrors before matching trust or duplicates. Trust for pypi.org
    # must not carry over to a different host.
    pypi_mirror = pypi_mirror or os.environ.get("PIPENV_PYPI_MIRROR")
    result = []
    seen = set()
    for source in sources:
        if pypi_mirror and is_pypi_url(source["url"]):
            source = create_mirror_source(pypi_mirror, source["name"])
        # Per-index installs look up locked dependencies by source name.
        key = (source.get("url"), source.get("name") if preserve_names else None)
        if key not in seen:
            seen.add(key)
            result.append(apply_trusted_hosts(source, trusted_hosts))
    return result


# Match quoted index options before falling back to ordinary whitespace
# splitting. Only these options use shell quoting: shlex would strip quotes
# from environment markers and consume backslashes in Windows paths.
_INDEX_TOKEN = re.compile(
    r"""(?:--(?:index-url|extra-index-url|trusted-host)(?:=|\s+)|-i(?:=|\s+)?)"""
    r"""(?:"(?:[^"\\]|\\.)*"|'[^']*')(?=\s|$)|(?P<plain>\S+)"""
)


def _index_tokens(line):
    for match in _INDEX_TOKEN.finditer(line):
        if match["plain"] is not None:
            yield match[0]
        else:
            yield from shlex.split(match[0])


def parse_indexes(line, strict=False):
    from argparse import ArgumentParser

    class _IndexArgumentParser(ArgumentParser):
        # This scans requirement lines inside a running pipenv process,
        # it is not a CLI: a malformed line (e.g. "--extra-index-url"
        # with no value) must surface as a ValueError for the caller,
        # not print argparse usage to stderr and SystemExit the process.
        def error(self, message):
            raise ValueError(message)

    comment_re = re.compile(r"(?:^|\s+)#.*$")
    line = comment_re.sub("", line)
    # add_help=False for the same reason: "-h"/"--help" on a scanned line
    # is remainder text, not a request to print help and exit(0).
    parser = _IndexArgumentParser("indexes", allow_abbrev=False, add_help=False)
    # Append so a repeated flag is visible: with the default store action
    # argparse keeps only the last value, and strict mode could not tell
    # "--extra-index-url A --extra-index-url B" from a single argument --
    # the first index was silently dropped during requirements import.
    parser.add_argument("-i", "--index-url", dest="index", action="append")
    parser.add_argument("--extra-index-url", dest="extra_index", action="append")
    parser.add_argument("--trusted-host", dest="trusted_host", action="append")
    args, remainder = parser.parse_known_args(list(_index_tokens(line)))
    # "--index-url=" parses to an empty string, which callers treat as
    # "no index on this line" and silently drop -- the import then
    # proceeds against the default index. It is the same malformed
    # line as "--index-url" with no value, so reject it the same way.
    for flag, values in (
        ("--index-url", args.index),
        ("--extra-index-url", args.extra_index),
        ("--trusted-host", args.trusted_host),
    ):
        if values and "" in values:
            raise ValueError(f"argument {flag}: expected one argument")
    index = args.index[-1] if args.index else None
    extra_index = args.extra_index[-1] if args.extra_index else None
    trusted_host = args.trusted_host[-1] if args.trusted_host else None
    if strict and (
        len(args.index or [])
        + len(args.extra_index or [])
        + len(args.trusted_host or [])
        + bool(remainder)
        > 1
    ):
        raise ValueError("Index arguments must be on their own lines.")
    return index, extra_index, trusted_host, remainder
