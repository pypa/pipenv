import os
import re
from html.parser import HTMLParser
from urllib.parse import unquote, urlparse, urlsplit, urlunsplit


# Lazy-imported on first use to keep ``pipenv`` CLI startup off the
# pip-internal network/download chain.  Without these, importing
# ``pipenv.utils.internet`` (which is pulled in transitively by
# ``pipenv.environments`` → ``pipenv.cli.command``) costs ~78 ms on
# every invocation, even commands that never touch a remote URL.
def _urllib3_util():
    from pipenv.patched.pip._vendor.urllib3 import util as urllib3_util

    return urllib3_util


def get_requests_session(max_retries=1, verify_ssl=True, cache_dir=None, source=None):
    """Load requests lazily."""
    from pipenv.patched.pip._internal.cli.index_command import (
        _create_truststore_ssl_context,
    )
    from pipenv.patched.pip._internal.locations import USER_CACHE_DIR
    from pipenv.patched.pip._internal.network.download import PipSession
    from pipenv.patched.pip._vendor.cachecontrol.adapter import CacheControlAdapter
    from pipenv.utils.http_cache import VariantCacheController

    if cache_dir is None:
        cache_dir = USER_CACHE_DIR
    pip_client_cert = os.environ.get("PIP_CLIENT_CERT")
    index_urls = [source] if source else None
    requests_session = PipSession(
        cache=cache_dir,
        retries=max_retries,
        index_urls=index_urls,
        ssl_context=_create_truststore_ssl_context(),
    )
    for adapter in requests_session.adapters.values():
        if isinstance(adapter, CacheControlAdapter):
            adapter.controller = VariantCacheController(adapter.cache)
    if pip_client_cert:
        requests_session.cert = pip_client_cert
    if verify_ssl is False:
        requests_session.verify = False
    return requests_session


_DEFAULT_PORTS = {"http": 80, "https": 443}


def is_valid_url(url):
    """Checks if a given string is an url"""
    if not isinstance(url, str) or not url:
        return False
    # urlparse strips leading spaces and embedded tabs and newlines.
    if url.startswith(" ") or any(c.isspace() and c != " " for c in url):
        return False
    try:
        pieces = urlparse(url)
        # Accessing .port/.hostname raises ValueError for a malformed
        # port or bracketed host; a validator must report those as
        # invalid instead of crashing its callers.
        port = pieces.port
        hostname = pieces.hostname
    except ValueError:
        return False
    if port is not None and not 0 < port <= 65535:
        return False
    if pieces.scheme == "file":
        # file:// URLs have no netloc (no host), but are otherwise valid
        # index/source locations - pip's own file:// index support relies
        # on exactly this (see pip._internal.index.collector).
        # Local paths may contain literal spaces as well as encoded %20.
        return bool(pieces.path) and all(
            " " not in part for part in (pieces.netloc, pieces.query, pieces.fragment)
        )
    return bool(pieces.scheme and hostname) and " " not in url


def url_scheme(url):
    """Return the lowercase scheme of ``url`` (``""`` if it has none).

    URL schemes are case-insensitive, so classification must go through
    the parsed scheme: a substring/startswith check on the raw string
    marks ``HTTPS://`` sources insecure (emitting ``--trusted-host`` and
    disabling TLS verification) and an ``http://`` URL whose path merely
    contains ``https://`` secure.
    """
    if not isinstance(url, str):
        return ""
    return urlparse(url).scheme.lower()


def is_pypi_url(url):
    # Only the scheme and ASCII hostname are case-insensitive; the path
    # stays case-sensitive. A blanket re.IGNORECASE would also fold
    # non-ASCII lookalikes (e.g. the dotless i in "pyp\u0131.org") and
    # "/SIMPLE", letting a mirror replace a different index.
    if not isinstance(url, str):
        return False
    # Keep semicolon parameters in the path for the exact match below.
    try:
        pieces = urlsplit(url)
        hostname = pieces.hostname
        port = pieces.port
    except ValueError:
        return False
    scheme = pieces.scheme.lower()
    # Compare the hostname, not the raw netloc: userinfo, an explicit
    # default port (https://pypi.org:443/simple/) and a trailing-dot
    # FQDN (pypi.org.) all name the same index, so mirror replacement
    # must recognise them. A non-default port is a different endpoint.
    return (
        scheme in _DEFAULT_PORTS
        and hostname is not None
        and hostname.removesuffix(".") in {"pypi.org", "pypi.python.org"}
        and port in {None, _DEFAULT_PORTS[scheme]}
        and pieces.path in {"/simple", "/simple/"}
        and not pieces.query
        and not pieces.fragment
    )


def replace_pypi_sources(sources, pypi_replacement_source):
    return [pypi_replacement_source] + [
        source for source in sources if not is_pypi_url(source["url"])
    ]


def create_mirror_source(url, name):
    return {
        "url": url,
        # https:// is secure, and file:// has no TLS to verify (so
        # there's nothing to flag as untrusted - marking it
        # verify_ssl=False would make prepare_pip_source_args emit a
        # nonsensical "--trusted-host None", since file:// URLs have no
        # host for pip's --trusted-host flag). Every other scheme
        # (plain http://, ftp://, ...) keeps the original insecure
        # classification so prepare_pip_source_args still supplies
        # --trusted-host for it.
        "verify_ssl": url_scheme(url) in {"https", "file"},
        "name": name,
    }


def download_file(url, filename, max_retries=1):
    """Downloads file from url to a path with filename"""
    with get_requests_session(max_retries).get(url, stream=True) as r:
        if not r.ok:
            raise OSError("Unable to download file")

        with open(filename, "wb") as f:
            for chunk in r.iter_content(chunk_size=8192):
                f.write(chunk)


def _extract_host_port(url):
    parsed = _urllib3_util().parse_url(url)
    host = parsed.host
    if not host:
        return None, None
    if "$" in host:
        _, sep, rest = url.partition("//")
        authority = re.split(r"[/?#]", rest if sep else url, maxsplit=1)[0]
        hostport = authority.rpartition("@")[2]
        start = hostport.lower().rfind(host)
        if start != -1:
            host = hostport[start : start + len(host)]
    return host, parsed.port


def get_host_and_port(url):
    """Get the host, or the host:port pair if port is explicitly included, for the given URL.

    Examples:
    >>> get_host_and_port('example.com')
    'example.com'
    >>> get_host_and_port('example.com:443')
    'example.com:443'
    >>> get_host_and_port('http://example.com')
    'example.com'
    >>> get_host_and_port('https://example.com/')
    'example.com'
    >>> get_host_and_port('https://example.com:8081')
    'example.com:8081'
    >>> get_host_and_port('ssh://example.com')
    'example.com'

    :param url: the URL string to parse
    :return: a string with the host:port pair if the URL includes port number explicitly; otherwise, returns host only
    """
    host, port = _extract_host_port(url)
    return f"{host}:{port}" if host and port else host


def get_url_name(url):
    if not isinstance(url, str):
        return None
    parsed = _urllib3_util().parse_url(url)
    if parsed.host:
        return parsed.host
    if parsed.scheme == "file" and parsed.path:
        # file:// URLs have no host; fall back to the last path segment
        # so callers that use this as a source name don't get None.
        return os.path.basename(parsed.path.rstrip("/")) or None
    return None


def is_url_equal(url: str, other_url: str) -> bool:
    """
    Compare two urls by scheme, host, and path, ignoring auth

    :param str url: The initial URL to compare
    :param str other_url: The second URL to compare
    :return: Whether the URLs are equal without **auth**, **query**, and **fragment**
    :rtype: bool

    >>> is_url_equal("https://user:pass@mydomain.com/some/path?some_query",
    ...                  "https://user2:pass2@mydomain.com/some/path")
    True

    >>> is_url_equal("https://user:pass@mydomain.com/some/path?some_query",
    ...                  "https://mydomain.com/some?some_query")
    False
    """
    if not isinstance(url, str):
        raise TypeError(f"Expected string for url, received {url!r}")
    if not isinstance(other_url, str):
        raise TypeError(f"Expected string for url, received {other_url!r}")
    urllib3_util = _urllib3_util()

    def normalize(value):
        parsed = urllib3_util.parse_url(value)
        host = parsed.host
        if host and host.endswith(".") and not host.endswith("]."):
            # A trailing-dot FQDN names the same host as the bare form.
            host = host[:-1]
        port = parsed.port
        if port is not None and _DEFAULT_PORTS.get(parsed.scheme) == port:
            # An explicit default port names the same endpoint.
            port = None
        return (parsed.scheme, host, port, parsed.path)

    try:
        return normalize(url) == normalize(other_url)
    except Exception:
        # An unparseable URL is only equal to itself verbatim; source
        # lookup must not crash on a malformed stored URL.
        return url == other_url


def proper_case(package_name):
    """Properly case project name from pypi.org."""
    # Hit the simple API.
    r = get_requests_session().get(
        f"https://pypi.org/pypi/{package_name}/json", timeout=3, stream=True
    )
    r.close()
    if not r.ok:
        raise OSError(f"Unable to find package {package_name} in PyPI repository.")

    regex = r"https://pypi\.org/pypi/(.*)/json$"
    match = re.search(regex, r.url)
    good_name = match.group(1)

    return good_name


def _strip_credentials_from_url(
    url: str | None,
) -> tuple[str | None, tuple[str, str] | None]:
    """Split userinfo (username/password) out of a URL.

    Returns ``(stripped_url, (username, password))``.  When the URL has no
    embedded credentials the second element is ``None`` and the URL is
    returned unchanged.  Username and password are URL-decoded so callers
    can hand them straight to authentication backends (e.g. netrc).

    See GHSA-8xgg-v3jj-95m2: pipenv must not propagate credentials embedded
    in source URLs to subprocess argv where they are visible via ``ps`` and
    ``/proc/<pid>/cmdline``.
    """
    if not url:
        return url, None
    parsed = urlparse(url)
    if not parsed.username and not parsed.password:
        return url, None

    netloc = parsed.netloc.rsplit("@", 1)[-1]
    stripped = urlunsplit(
        (parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment)
    )
    username = unquote(parsed.username) if parsed.username else ""
    password = unquote(parsed.password) if parsed.password else ""
    return stripped, (username, password)


def _read_existing_netrc_content() -> str:
    """Read the user's existing netrc file (if any) so that we can preserve
    its entries when writing a temporary netrc.  Returns an empty string when
    no netrc is configured or readable.
    """
    candidates = []
    netrc_env = os.environ.get("NETRC")
    if netrc_env:
        candidates.append(netrc_env)
    home = os.path.expanduser("~")
    if home and home != "~":
        if os.name == "nt":
            candidates.extend(
                [os.path.join(home, "_netrc"), os.path.join(home, ".netrc")]
            )
        else:
            candidates.append(os.path.join(home, ".netrc"))
    for path in candidates:
        if not path or not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8-sig") as fh:
                return fh.read()
        except OSError:
            continue
    return ""


def _quote_netrc_value(value: str) -> str:
    """Quote a login or password that netrc would otherwise misread.

    This includes empty values, as in ``https://token@host/simple``.  Without
    quotes, netrc takes the next word of the file as the value and then rejects
    the whole file, so the credentials of all hosts are lost.
    """
    if value and not re.search(r'[\s"\\]', value):
        return value
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def write_credentials_netrc(sources, directory) -> str | None:
    """Write a netrc file containing credentials extracted from source URLs.

    Pipenv strips userinfo from index URLs before they reach pip's argv (to
    avoid leaking secrets via process listings, GHSA-8xgg-v3jj-95m2).  We
    re-introduce those credentials to pip via a temporary netrc file whose
    location is exposed through the ``NETRC`` environment variable.  Pip
    (via its vendored ``requests``) will consult this file when it needs
    HTTP basic auth for an index host.

    Existing user netrc entries are preserved by appending the contents of
    the user's netrc to the temporary file, so unrelated machines remain
    authenticatable.

    Returns the absolute path to the netrc file, or ``None`` when no
    credentialed sources were supplied.
    """
    if not sources:
        return None

    machine_blocks = []
    seen_hosts = set()
    for source in sources:
        url = source.get("url") if isinstance(source, dict) else None
        if not url:
            continue
        _, creds = _strip_credentials_from_url(url)
        if creds is None:
            continue
        username, password = creds
        host = urlparse(url).hostname
        if not host or host in seen_hosts:
            continue
        seen_hosts.add(host)
        machine_blocks.append(
            f"machine {host}\n"
            f"  login {_quote_netrc_value(username)}\n"
            f"  password {_quote_netrc_value(password)}\n"
        )

    if not machine_blocks:
        return None

    existing = _read_existing_netrc_content().strip()
    body = "\n".join(machine_blocks)
    if existing:
        # ``netrc.authenticators()`` returns the LAST matching entry for a
        # host, so our Pipfile-derived blocks must come AFTER the user's
        # existing netrc; otherwise a stale system entry for the same host
        # silently overrides the credentials the user just supplied via
        # Pipfile env-vars (regression seen after GHSA-8xgg-v3jj-95m2 moved
        # auth off argv onto netrc — gh-6670).
        body = f"{existing}\n\n{body}"

    netrc_path = os.path.join(str(directory), "pipenv-netrc")
    # Write with restrictive permissions: netrc parsers (and pip's vendored
    # requests) refuse to read world-readable netrc files on POSIX systems.
    fd = os.open(
        netrc_path,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
        0o600,
    )
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
        if not hasattr(os, "fchmod"):
            try:
                os.chmod(netrc_path, 0o600)
            except OSError:
                pass  # Some platforms cannot tighten permissions after creation.
    except Exception:
        try:
            os.unlink(netrc_path)
        except OSError:
            pass  # Preserve the original write failure if cleanup also fails.
        raise
    return netrc_path


class PackageIndexHTMLParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        # If tag is an anchor
        if tag == "a":
            # find href attribute
            self.urls += [attr[1] for attr in attrs if attr[0] == "href"]
