"""Unit tests for the ``pipenv.utils.sources.Sources`` subsystem.

These tests pin the behaviour of the ``Sources`` subsystem that was
extracted from ``pipenv.project.Project`` in task T_D.2. They cover the
constructor, the data accessors (the ``all`` property and
``pipfile_sources``), and the writer (``add_index_to_pipfile``) so that
future refactors of ``Project`` cannot silently regress any of these
behaviours.
"""

from __future__ import annotations

import hashlib
from unittest import mock
from urllib.parse import quote

import pytest

from pipenv.exceptions import ResolutionFailure
from pipenv.patched.pip._internal.exceptions import PipError
from pipenv.patched.pip._internal.exceptions.network import (
    ConnectionFailedError,
    ConnectionTimeoutError,
)
from pipenv.patched.pip._internal.models.link import Link
from pipenv.patched.pip._vendor.packaging.specifiers import SpecifierSet
from pipenv.patched.pip._vendor.requests.exceptions import (
    ChunkedEncodingError,
    RequestException,
    Timeout,
)
from pipenv.project import Project
from pipenv.utils.sources import SourceNotFound, Sources

PIPFILE_SINGLE_SOURCE = """\
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]

[dev-packages]
"""

PIPFILE_MULTI_SOURCE = """\
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[[source]]
url = "https://example.com/simple"
verify_ssl = false
name = "example"

[packages]

[dev-packages]
"""


@pytest.fixture
def project_single(tmp_path, monkeypatch):
    """Project pointing at a Pipfile with a single PyPI source."""
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text(PIPFILE_SINGLE_SOURCE)
    monkeypatch.chdir(tmp_path)
    return Project(chdir=False)


@pytest.fixture
def project_multi(tmp_path, monkeypatch):
    """Project pointing at a Pipfile with two named sources."""
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text(PIPFILE_MULTI_SOURCE)
    monkeypatch.chdir(tmp_path)
    return Project(chdir=False)


@pytest.mark.utils
def test_sources_constructor_takes_project(project_single):
    """``Sources(project)`` accepts a ``Project`` reference."""
    sources = Sources(project_single)
    assert sources is not None


@pytest.mark.utils
def test_project_sources_returns_sources_subsystem(project_single):
    """``project.sources`` returns a ``Sources`` subsystem instance,
    cached for the project lifetime."""
    first = project_single.sources
    second = project_single.sources
    assert isinstance(first, Sources)
    # Cached: two accesses return the same instance.
    assert first is second


@pytest.mark.utils
@pytest.mark.parametrize(
    "network_error",
    [RequestException("requests failure"), PipError("pip network failure")],
)
def test_get_hashes_from_pypi_handles_network_errors(project_single, network_error):
    """PyPI API failures fall through to the resolver's other hash sources."""
    session = mock.Mock()
    session.get.side_effect = network_error
    requirement = mock.Mock()
    requirement.name = "example"
    requirement.specifier = None

    with mock.patch.object(
        project_single.sources,
        "get_requests_session_for_source",
        return_value=session,
    ):
        result = project_single.sources.get_hashes_from_pypi(
            requirement, project_single.sources.default
        )

    assert result is None


@pytest.mark.utils
def test_sources_all_returns_list_of_dicts(project_single):
    """``project.sources.all`` exposes the source list (formerly the
    ``project.sources`` data property)."""
    entries = project_single.sources.all
    assert isinstance(entries, list)
    assert len(entries) == 1
    assert entries[0]["name"] == "pypi"
    assert entries[0]["url"] == "https://pypi.org/simple"


@pytest.mark.utils
def test_sources_default_returns_first_source(project_single):
    """``Sources.default`` returns the first source (formerly
    ``project.sources_default``)."""
    default = project_single.sources.default
    assert default["name"] == "pypi"


@pytest.mark.utils
def test_sources_pipfile_sources_reads_from_pipfile(project_multi):
    """``Sources.pipfile_sources()`` returns the [[source]] tables from
    the Pipfile, ignoring any lockfile state."""
    sources = project_multi.sources.pipfile_sources()
    assert [s["name"] for s in sources] == ["pypi", "example"]


@pytest.mark.utils
def test_sources_index_urls_returns_url_list(project_multi):
    """``Sources.index_urls`` returns just the URL strings."""
    urls = project_multi.sources.index_urls
    assert "https://pypi.org/simple" in urls
    assert "https://example.com/simple" in urls


@pytest.mark.utils
def test_sources_get_source_by_name(project_multi):
    """``Sources.get_source(name=...)`` finds a source by name."""
    source = project_multi.sources.get_source(name="example")
    assert source["url"] == "https://example.com/simple"


@pytest.mark.utils
def test_sources_get_source_by_url(project_multi):
    """``Sources.get_source(url=...)`` finds a source by URL."""
    source = project_multi.sources.get_source(url="https://example.com/simple")
    assert source["name"] == "example"


@pytest.mark.utils
def test_sources_get_source_raises_when_missing(project_single):
    """``Sources.get_source`` raises ``SourceNotFound`` for unknown names."""
    with pytest.raises(SourceNotFound):
        project_single.sources.get_source(name="does-not-exist")


@pytest.mark.utils
def test_sources_find_source_resolves_name(project_multi):
    """``Sources.find_source`` resolves a source by name or URL."""
    by_name = project_multi.sources.find_source("example")
    by_url = project_multi.sources.find_source("https://example.com/simple")
    assert by_name["name"] == "example"
    assert by_url["name"] == "example"


@pytest.mark.utils
def test_sources_get_index_by_name_returns_match(project_multi):
    """``Sources.get_index_by_name`` returns the source dict for a name."""
    source = project_multi.sources.get_index_by_name("example")
    assert source is not None
    assert source["url"] == "https://example.com/simple"


@pytest.mark.utils
def test_sources_src_name_from_url_synthesises_unique(project_single):
    """``Sources.src_name_from_url`` produces a non-empty name string for
    a new URL not already present in the Pipfile."""
    name = project_single.sources.src_name_from_url(
        "https://my-custom-index.example.com/simple"
    )
    assert name
    assert isinstance(name, str)


@pytest.mark.utils
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        # Credentials in the authority must never reach the generated
        # source name: it is written to the Pipfile and the lockfile.
        ("https://user:s3cret@private.example.com:8443/simple", "privateexample8443"),
        ("https://token@private.example.com/simple", "privateexample"),
        # Hostnames are case-insensitive; a trailing root dot is the
        # same host, not an extra label.
        ("https://PRIVATE.Example.COM./simple", "privateexample"),
        # IP literals keep every octet/group and carry no brackets.
        ("https://192.168.1.10:8443/simple", "1921681108443"),
        ("https://[2001:db8::1]:8443/simple", "2001db818443"),
        ("http://localhost:8080/simple", "localhost8080"),
        ("http://localhost:80/simple", "localhost"),
        ("https://private.example.com:443/simple", "privateexample"),
        ("https://private.example.com:80/simple", "privateexample80"),
        ("http://localhost:443/simple", "localhost443"),
        ("https://files.pythonhosted.org/simple", "filespythonhosted"),
    ],
)
def test_sources_src_name_from_url_uses_hostname_only(project_single, url, expected):
    assert project_single.sources.src_name_from_url(url) == expected


def test_sources_src_name_from_url_file_url_with_dotted_basename(project_single):
    """A file:// URL's path-basename fallback must not be run through
    the hostname/TLD rpartition split - that would mis-split a dotted
    directory name like "index.v1" into just "index", discarding the
    ".v1" and losing the uniqueness this fallback exists to provide.
    Regression for a Copilot PR review finding on #6731.
    """
    name = project_single.sources.src_name_from_url("file:///tmp/index.v1")
    assert name
    assert "v1" in name


def test_sources_src_name_from_url_file_url_with_dotfile_basename(project_single):
    """A file:// URL whose basename is a dotfile (e.g. ".index") must not
    produce an empty source name - rpartition(".") on ".index" yields
    ("", ".", "index"), and naively taking the part before the dot
    gives "". Regression for a Copilot PR review finding on #6731.
    """
    name = project_single.sources.src_name_from_url("file:///tmp/.index")
    assert name


@pytest.mark.utils
def test_sources_populate_source_fills_defaults():
    """``Sources.populate_source`` infers ``name`` and ``verify_ssl`` from
    ``url`` when missing."""
    out = Sources.populate_source({"url": "https://example.org/simple"})
    assert out["name"]
    assert out["verify_ssl"] is True


@pytest.mark.utils
@pytest.mark.parametrize(
    "url,expected",
    [
        # URL schemes are case-insensitive: an uppercase HTTPS source is
        # still TLS-verified and must not gain a --trusted-host flag.
        ("HTTPS://example.org/simple", True),
        ("Https://example.org/simple", True),
        # Only the scheme counts: "https://" appearing in the path of a
        # plain-http source does not make it secure.
        ("http://example.org/https://mirror.example/simple", False),
        ("HTTP://example.org/simple", False),
    ],
)
def test_sources_populate_source_verify_ssl_uses_scheme(url, expected):
    out = Sources.populate_source({"url": url})
    assert out["verify_ssl"] is expected


@pytest.mark.utils
def test_sources_populate_source_coerces_verify_ssl_string():
    """String ``verify_ssl`` values are coerced to bool."""
    out = Sources.populate_source(
        {
            "url": "https://example.org/simple",
            "name": "x",
            "verify_ssl": "false",
        }
    )
    assert out["verify_ssl"] is False


@pytest.mark.utils
def test_sources_add_index_to_pipfile_appends_new_source(project_single):
    """``Sources.add_index_to_pipfile`` appends a new [[source]] block and
    writes the Pipfile."""
    index_name = project_single.sources.add_index_to_pipfile(
        "https://new-index.example.com/simple", verify_ssl=True
    )
    assert index_name
    # The new source must show up in the persisted Pipfile.
    sources_after = project_single.sources.pipfile_sources()
    urls = [s["url"] for s in sources_after]
    assert "https://new-index.example.com/simple" in urls


@pytest.mark.utils
def test_sources_add_index_to_pipfile_returns_existing_name(project_multi):
    """Re-adding an existing URL returns its existing source name without
    creating a duplicate entry."""
    before = project_multi.sources.pipfile_sources()
    name = project_multi.sources.add_index_to_pipfile("https://example.com/simple")
    after = project_multi.sources.pipfile_sources()
    assert name == "example"
    assert len(before) == len(after)


def _hashes_from_index(project, pages, requirement):
    """Return the names whose fake hash is collected, and the pages requested.

    ``pages`` maps the path of an index page to the links on it.  Each link has
    its own name as the hash.
    """
    requested = []

    def get(url, timeout):
        path = url.partition("#")[0].removeprefix("https://idx.example.com/simple/pkg/")
        requested.append(path)
        links = [quote(link) for link in pages[path]]
        text = "".join(f'<a href="{link}#sha256={link}">x</a>' for link in links)
        return mock.Mock(text=text)

    ireq = mock.Mock(specifier=SpecifierSet(requirement))
    ireq.name = "pkg"
    with mock.patch.object(
        project.sources,
        "get_requests_session_for_source",
        return_value=mock.Mock(get=get),
    ):
        hashes = project.sources.get_hashes_from_remote_index_urls(
            ireq, {"name": "private", "url": "https://idx.example.com/simple"}
        )
    return [value.removeprefix("sha256:") for value in hashes], requested


@pytest.mark.utils
@pytest.mark.parametrize(
    "requirement, matching, others",
    [
        (
            "==1.0",
            [
                "pkg-1.0+local-py3-none-any.whl",
                "pkg-1.0-py3-none-any.whl",
                "pkg-1.0.0.zip",
                "pkg-1.0.linux-x86_64.tar.bz2",
                "pkg-1.0.tar.gz",
            ],
            [
                "pkg-1.0.1-py3-none-any.whl",
                "pkg-1.0.1.tar.gz",
                "pkg-1.0.1.tar.bz2",
                "pkg-1.0.1",
                "pkg-11.0.tar.bz2",
                "pkg-1.0rc1.tar.bz2",
                "pkg-1.0rc1.tar.gz",
                "pkg-11.0-py3-none-any.whl",
                "pkg-2.0-py3-none-any.whl",
                "../../files/1.0/pkg-2.0.tar.gz",
            ],
        ),
        (
            "==7",
            ["pkg-7.tar.gz"],
            ["pkg-6.7.tar.gz", "pkg-7.1.tar.gz", "pkg-8-cp37-abi3-any.whl"],
        ),
        ("==1.0rc1", ["pkg-1.0rc1.tar.gz"], ["pkg-1.0rc10.tar.gz", "pkg-1.0.tar.gz"]),
    ],
)
def test_get_hashes_from_remote_index_urls_of_pinned_version(
    project_single, requirement, matching, others
):
    """Files of 1.0.1 or 11.0 must not be hashed for ``==1.0``."""
    hashes, _ = _hashes_from_index(project_single, {"": others + matching}, requirement)

    assert hashes == matching


@pytest.mark.utils
def test_get_hashes_from_remote_index_urls_with_version_pages(project_single):
    """Only the page of the pinned version is requested."""
    pages = {
        "": ["../", "1.0/", "1.0.1/", "11.0/"],
        "1.0/": ["pkg-1.0.tar.gz", "pkg-1.0.1.tar.gz", "1.0/"],
        "1.0.1/": ["pkg-1.0.1.tar.gz"],
        "11.0/": ["pkg-11.0.tar.gz"],
    }

    hashes, requested = _hashes_from_index(project_single, pages, "==1.0")

    assert hashes == ["pkg-1.0.tar.gz"]
    assert requested == ["", "1.0/"]


@pytest.mark.utils
def test_legacy_version_ignores_directory_query_and_hash():
    specifier = SpecifierSet("==7")
    assert not Sources._is_link_of_version("pkg-8.tar.bz2#sha256=abc7", specifier)
    assert not Sources._is_link_of_version("7/pkg-8.tar.bz2?build=7", specifier)


@pytest.mark.utils
def test_version_page_downloads_only_matching_files(project_single):
    sources = project_single.sources
    session = mock.Mock()
    session.get.side_effect = [
        mock.Mock(text='<a href="1/">1</a>'),
        mock.Mock(
            text='<a href="../">parent</a><a href="1.0/">directory</a>'
            '<a href="pkg-1.tar.gz">matching</a><a href="pkg-2.tar.gz">other</a>'
        ),
    ]
    ireq = mock.Mock(specifier=SpecifierSet("==1.0"))
    ireq.name = "pkg"
    with (
        mock.patch.object(
            sources, "get_requests_session_for_source", return_value=session
        ),
        mock.patch.object(
            sources, "_get_file_hash", return_value="sha256:abc"
        ) as download,
    ):
        hashes = sources.get_hashes_from_remote_index_urls(
            ireq, {"name": "private", "url": "https://idx.example.com/simple"}
        )

    assert hashes == ["sha256:abc"]
    download.assert_called_once_with(session, mock.ANY)
    assert (
        download.call_args.args[1].url
        == "https://idx.example.com/simple/pkg/1/pkg-1.tar.gz"
    )


@pytest.mark.parametrize(
    ("failure", "cause"),
    [
        (mock.Mock(status_code=404), "404"),
        (Timeout("https://user:secret@host"), "Timeout"),
        (
            ConnectionFailedError("https://user:secret@host", "host", OSError("secret")),
            "ConnectionFailedError",
        ),
        (
            ConnectionTimeoutError(
                "https://user:secret@host", "host", kind="read", timeout=1
            ),
            "ConnectionTimeoutError",
        ),
        (ChunkedEncodingError("secret"), "ChunkedEncodingError"),
    ],
)
def test_file_hash_download_failure_is_safe_and_retryable(failure, cause, capsys):
    session = mock.Mock()
    success = mock.Mock(status_code=200)
    success.iter_content.return_value = iter([b"o", b"k"])
    session.get.side_effect = [failure, success]
    link = Link("https://user:secret@host/pkg-1.zip?token=secret")
    with pytest.raises(ResolutionFailure) as exc:
        Project.get_file_hash(session, link)
    assert cause in str(exc.value)
    assert "pkg-1.zip" in str(exc.value)
    assert "secret" not in str(exc.value) + capsys.readouterr().err
    expected = hashlib.sha256(b"ok").hexdigest()
    assert Project.get_file_hash(session, link) == f"sha256:{expected}"


def test_file_hash_local_file(tmp_path):
    artifact = tmp_path / "a file.zip"
    artifact.write_bytes(b"content")
    assert Project.get_file_hash(None, Link(artifact.as_uri())) == (
        "sha256:" + hashlib.sha256(b"content").hexdigest()
    )
