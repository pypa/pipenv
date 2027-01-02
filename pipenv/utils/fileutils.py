"""A collection for utilities for working with files and paths."""

import atexit
import io
import os
import sys
import warnings
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, Optional
from urllib import parse as urllib_parse
from urllib.parse import quote

if TYPE_CHECKING:
    # Only needed for the ``Optional["PipSession"]`` annotation on
    # :func:`open_file`; eagerly importing it at module load pulls in
    # ~78 ms of pip-internal modules (network.download → cachecontrol →
    # requests) on every ``pipenv`` invocation, even commands that
    # never open a remote file (``pipenv lock``, ``pipenv --version``).
    from pipenv.patched.pip._internal.network.download import PipSession


def is_file_url(url: Any) -> bool:
    """Returns true if the given url is a file url."""
    if not url:
        return False
    if not isinstance(url, str):
        try:
            url = url.url
        except AttributeError as exc:
            raise ValueError(f"Cannot parse url from unknown type: {url!r}") from exc
    return urllib_parse.urlparse(url.lower()).scheme == "file"


def url_to_path(url: str) -> Path:
    """Convert a valid file url to a local filesystem path.

    Follows logic taken from pip's equivalent function
    """
    assert is_file_url(url), "Only file: urls can be converted to local paths"
    _, netloc, path, _, _ = urllib_parse.urlsplit(url)
    # localhost denotes the local machine, just like an empty authority.
    if netloc.lower() == "localhost":
        netloc = ""
    elif netloc:
        netloc = "\\\\" + netloc

    # Lazy: ``urllib.request`` loads ``http.client`` and ``ssl``.
    from urllib.request import url2pathname

    path_str = url2pathname(netloc + path)
    return Path(path_str)


if os.name == "nt":
    # code taken from click _winconsole.py
    from ctypes import create_unicode_buffer, windll  # type: ignore[attr-defined]

    def get_long_path(short_path: str) -> str:
        BUFFER_SIZE = 500
        buffer = create_unicode_buffer(BUFFER_SIZE)
        get_long_path_name = windll.kernel32.GetLongPathNameW
        get_long_path_name(short_path, buffer, BUFFER_SIZE)
        return buffer.value


def extended_length_path(path: Path) -> Path:
    """Allow Windows file operations beyond MAX_PATH without a system setting."""
    if os.name != "nt":
        return Path(path)

    # Extended-length paths must be absolute and use native separators.
    absolute = os.path.abspath(path)
    if absolute.startswith(("\\\\?\\", "\\\\.\\")):
        return Path(absolute)
    if absolute.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + absolute[2:])
    return Path("\\\\?\\" + absolute)


def normalize_path(path: str | Path) -> str:
    """Return a case-normalized absolute variable-expanded path."""
    # Convert to string if it's a Path object
    path_str = str(path)

    # Expand user directory and environment variables
    # (pathlib doesn't have expandvars equivalent)
    expanded_path = os.path.expandvars(Path(path_str).expanduser())

    # Create Path object, resolve to absolute path, and return as string
    return str(Path(expanded_path).resolve())


def normalize_drive(path):
    """Normalize drive in path so they stay consistent.

    This currently only affects local drives on Windows, which can be
    identified with either upper or lower cased drive names. The case is
    always converted to uppercase because it seems to be preferred.
    """
    if os.name != "nt":
        return path

    # Handle Path objects
    if isinstance(path, Path):
        path_str = str(path)
        result = normalize_drive(path_str)
        return Path(result) if result != path_str else path

    # Handle strings
    if isinstance(path, str):
        # Use PureWindowsPath to handle Windows-specific path operations
        win_path = PureWindowsPath(path)
        drive = win_path.drive

        # Only match (lower cased) local drives (e.g. 'c:'), not UNC mounts
        if drive.islower() and len(drive) == 2 and drive[1] == ":":
            # Replace just the drive part with its uppercase version
            return f"{drive.upper()}{path[2:]}"

    # Return unchanged for non-string, non-Path objects or paths without lowercase drives
    return path


def path_to_url(path):
    """Convert the supplied local path to a file uri.

    :param str path: A string pointing to or representing a local path
    :return: A `file://` uri for the same location
    :rtype: str
    >>> path_to_url("/home/user/code/myrepo/myfile.zip")
    'file:///home/user/code/myrepo/myfile.zip'
    """
    if not path:
        return path  # type: ignore

    # Create an absolute path
    abs_path = Path(path).resolve()

    # Normalize drive letter on Windows
    normalized_path = normalize_drive(str(abs_path))

    # Convert to POSIX path format
    posix_path = Path(normalized_path).as_posix()

    if os.name == "nt" and posix_path[1] == ":":
        drive, _, remainder = posix_path.partition(":")
        # Handle half-surrogates that were never actually part of a surrogate pair
        quoted_path = quote(remainder, errors="backslashreplace")
        return f"file:///{drive}:{quoted_path}"

    # Handle dangling surrogates on Linux
    quoted_path = quote(posix_path, errors="backslashreplace")
    return f"file://{quoted_path}"


@contextmanager
def open_file(link, session: Optional["PipSession"] = None, stream: bool = False):
    """Open local or remote file for reading.

    :param pipenv.patched.pip._internal.index.Link link: A link object from resolving dependencies with
        pip, or else a URL.
    :param Optional[PipSession] session: A :class:`~PipSession` instance
    :param bool stream: Whether to stream the content if remote, default False
    :raises ValueError: If link points to a local directory.
    :return: a context manager to the opened file-like object
    """
    # Lazy import: ``is_valid_url`` lives in ``pipenv.utils.internet``
    # which itself transitively imports pip-internal network modules.
    # Keep that cost off the module-load critical path.
    from pipenv.utils.internet import is_valid_url

    if not isinstance(link, str):
        try:
            link = link.url_without_fragment
        except AttributeError as exc:
            raise ValueError(f"Cannot parse url from unknown type: {link!r}") from exc

    if not is_valid_url(link):
        path_obj = Path(link)
        if path_obj.exists():
            link = path_to_url(path_obj)

    if is_file_url(link):
        # Local URL
        local_path = Path(url_to_path(link))
        if local_path.is_dir():
            raise ValueError(f"Cannot open directory for read: {link}")
        else:
            with local_path.open("rb") as local_file:
                yield local_file
    else:
        with _open_remote(link, session, stream) as response:
            yield io.BytesIO(response.content)


@contextmanager
def _open_remote(url, session, stream):
    # Defer pip-internal imports until a caller needs a remote file.
    from pipenv.patched.pip._vendor.requests.exceptions import HTTPError

    if session is None:
        from pipenv.patched.pip._internal.locations import USER_CACHE_DIR
        from pipenv.patched.pip._internal.network.download import PipSession

        session = PipSession(cache=USER_CACHE_DIR)
    with closing(
        session.get(url, headers={"Accept-Encoding": "identity"}, stream=stream)
    ) as response:
        if response.status_code != 200:
            raise HTTPError(f"HTTP {response.status_code}", response=response)
        yield response


def iter_file_chunks(link, session, chunk_size=64 * 1024):
    """Read an artifact sequentially without buffering the entire response."""
    if link.is_file:
        with open_file(link) as fp:
            yield from iter(lambda: fp.read(chunk_size), b"")
    else:
        with _open_remote(link.url_without_fragment, session, stream=True) as response:
            # Match response.content even if a server ignores Accept-Encoding.
            yield from response.iter_content(chunk_size=chunk_size)


@contextmanager
def temp_path() -> Iterator[None]:
    """A context manager which allows the ability to set sys.path temporarily.

    >>> path_from_virtualenv = load_path("/path/to/venv/bin/python")
    >>> print(sys.path)
    [
        '/home/user/.pyenv/versions/3.7.0/bin',
        '/home/user/.pyenv/versions/3.7.0/lib/python37.zip',
        '/home/user/.pyenv/versions/3.7.0/lib/python3.7',
        '/home/user/.pyenv/versions/3.7.0/lib/python3.7/lib-dynload',
        '/home/user/.pyenv/versions/3.7.0/lib/python3.7/site-packages'
    ]
    >>> with temp_path():
            sys.path = path_from_virtualenv
            # Running in the context of the path above
            run(["pip", "install", "stuff"])
    >>> print(sys.path)
    [
        '/home/user/.pyenv/versions/3.7.0/bin',
        '/home/user/.pyenv/versions/3.7.0/lib/python37.zip',
        '/home/user/.pyenv/versions/3.7.0/lib/python3.7',
        '/home/user/.pyenv/versions/3.7.0/lib/python3.7/lib-dynload',
        '/home/user/.pyenv/versions/3.7.0/lib/python3.7/site-packages'
    ]
    """
    path = list(sys.path)
    try:
        yield
    finally:
        sys.path = list(path)


TRACKED_TEMPORARY_DIRECTORIES: list[TemporaryDirectory] = []


def create_tracked_tempdir(*args: Any, **kwargs: Any) -> Path:
    """Create a tracked temporary directory.

    This uses `TemporaryDirectory`, but does not remove the directory
    when the return value goes out of scope, instead registers a handler
    to clean up on program exit. The return value is the path to the
    created directory.
    """
    tempdir = TemporaryDirectory(*args, **kwargs)
    TRACKED_TEMPORARY_DIRECTORIES.append(tempdir)
    atexit.register(tempdir.cleanup)
    warnings.simplefilter("ignore", ResourceWarning)
    return Path(tempdir.name)


def check_for_unc_path(path: Path) -> bool:
    """Checks to see if a pathlib `Path` object is a unc path or not."""
    return bool(
        os.name == "nt"
        and len(path.drive) > 2
        and not path.drive[0].isalpha()
        and path.drive[1] != ":"
    )
