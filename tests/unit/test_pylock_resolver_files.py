"""pylock.toml from the resolver's distribution files (GH-6909).

The pure-python backend reports the files it saw for each pin, so
writing pylock.toml needs no Simple API request after resolving. The
output must match what the Simple API lookup (still used for the pip and
uv backends, and as a fallback) produces for the same lock.
"""

import dataclasses
import json
import re
from unittest import mock

import pytest

from pipenv.project import Project
from pipenv.resolver.backends.pure_python import PurePythonBackend
from pipenv.resolver.manifest_cache import ParsedManifestCache
from pipenv.resolver.pep691 import _parse_pep503_html, _parse_pep691_json
from pipenv.resolver.schema import (
    SCHEMA_VERSION,
    Diagnostics,
    DistributionFile,
    LockedRequirement,
    PackageSpecs,
    ResolverOptions,
    ResolverRequest,
    ResolverResponse,
    ResolverSuccess,
    Source,
)
from pipenv.routines.context import RoutineContext
from pipenv.routines.lock import do_lock
from pipenv.utils.pylock import PylockFile, resolver_files_key

INDEX = "https://pypi.org/simple"
PAGE_URL = "https://pypi.org/simple/six/"
WHEEL_HASH = "a" * 64
SDIST_HASH = "b" * 64
OLD_WHEEL_HASH = "c" * 64
WHEEL_NAME = "six-1.17.0-py2.py3-none-any.whl"
SDIST_NAME = "six-1.17.0.tar.gz"

JSON_PAGE = json.dumps(
    {
        "meta": {"api-version": "1.1"},
        "name": "six",
        "files": [
            {
                "filename": "six-1.16.0-py2.py3-none-any.whl",
                "url": "https://files.pythonhosted.org/six-1.16.0-py2.py3-none-any.whl",
                "hashes": {"sha256": OLD_WHEEL_HASH},
                "size": 11000,
                "upload-time": "2021-05-05T14:00:00Z",
            },
            {
                "filename": SDIST_NAME,
                # Needs quoting: pip's Link quotes the path, so must we.
                "url": f"https://files.pythonhosted.org/pkgs+x/{SDIST_NAME}",
                "hashes": {"sha256": SDIST_HASH},
                "size": 45000,
                "upload-time": "2022-02-03T12:00:00Z",
            },
            {
                "filename": WHEEL_NAME,
                "url": f"https://files.pythonhosted.org/{WHEEL_NAME}",
                "hashes": {"sha256": WHEEL_HASH},
                "size": 61000,
                "upload-time": "2022-07-13T14:00:00.123456Z",
            },
        ],
    }
).encode()

# PEP 503 pages carry no size or upload-time; relative URLs resolve
# against the page URL.
HTML_PAGE = f"""<!DOCTYPE html><html><body>
<a href="../../packages/six-1.16.0-py2.py3-none-any.whl#sha256={OLD_WHEEL_HASH}">six-1.16.0-py2.py3-none-any.whl</a>
<a href="../../packages/{SDIST_NAME}#sha256={SDIST_HASH}">{SDIST_NAME}</a>
<a href="../../packages/{WHEEL_NAME}#sha256={WHEEL_HASH}">{WHEEL_NAME}</a>
</body></html>""".encode()

PAGES = {
    "json": (JSON_PAGE, "application/vnd.pypi.simple.v1+json", _parse_pep691_json),
    "html": (HTML_PAGE, "text/html", _parse_pep503_html),
}

PIPFILE = f"""\
[[source]]
url = "{INDEX}"
verify_ssl = true
name = "pypi"

[packages]
six = "==1.17.0"

[dev-packages]

[pipenv]
use_pylock = true
"""


class _Response:
    def __init__(self, body, content_type):
        self.content = body
        self.headers = {"Content-Type": content_type}
        self.encoding = "utf-8"
        self.url = PAGE_URL

    def raise_for_status(self):
        pass


class _Session:
    """Stand-in for ``get_requests_session`` that records every request."""

    def __init__(self, page):
        self.page = page
        self.requests = []

    def __call__(self, **kwargs):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def get(self, url, **kwargs):
        self.requests.append(url)
        return _Response(*self.page)


def _resolve_with_pure_python(tmp_path, page):
    """Run the pure-python backend's translation on a real parsed page.

    The page goes through the PEP 691/503 parser and the on-disk
    manifest cache, and the response through its JSON wire form, as in a
    real ``pipenv lock``.
    """
    body, _content_type, parse = PAGES[page]
    ParsedManifestCache(tmp_path / "manifests").put(
        INDEX, "six", parse(body, PAGE_URL), etag=None
    )
    # A fresh instance reads the candidates back from disk.
    cache = ParsedManifestCache(tmp_path / "manifests")
    candidates = cache.get(INDEX, "six").candidates
    resolved = next(c for c in candidates if c.filename == WHEEL_NAME)

    result = mock.Mock(mapping={("six", frozenset()): resolved}, criteria={})
    request = ResolverRequest(
        schema_version=SCHEMA_VERSION,
        category="default",
        packages=PackageSpecs(specs={"six": "six==1.17.0"}),
        options=ResolverOptions(backend="pure-python"),
        sources=(Source(name="pypi", url=INDEX),),
    )
    backend = PurePythonBackend(
        cache=cache,
        fetcher=mock.MagicMock(),
        session=mock.MagicMock(),
        metadata_cache=mock.MagicMock(),
        target_env={},
    )
    with mock.patch(
        "pipenv.resolver.backends.pure_python._drive_resolver", return_value=result
    ):
        response = backend.resolve(request)
    assert isinstance(response.result, ResolverSuccess), response.result
    wire = json.loads(json.dumps(response.to_json_dict()))
    return ResolverResponse.from_json_dict(wire).result.locked


def _lock(tmp_path, monkeypatch, locked, session):
    """``pipenv lock`` with ``use_pylock = true``; returns pylock.toml text."""
    project_dir = tmp_path / "project"
    project_dir.mkdir(parents=True)
    (project_dir / "Pipfile").write_text(PIPFILE)
    monkeypatch.chdir(project_dir)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    monkeypatch.setattr("pipenv.utils.resolver._resolution_cache", {})
    monkeypatch.setattr("pipenv.utils.internet.get_requests_session", session)
    project = Project(chdir=False)

    def fake_resolve(request):
        return ResolverResponse(
            schema_version=SCHEMA_VERSION,
            result=ResolverSuccess(kind="success", locked=tuple(locked)),
            diagnostics=Diagnostics(),
        )

    with (
        mock.patch.object(project.s, "PIPENV_RESOLVER_PARENT_PYTHON", True),
        mock.patch("pipenv.resolver.core.resolve_for_pipenv", side_effect=fake_resolve),
    ):
        do_lock(project, RoutineContext.from_cli(write=True, quiet=True))
    return (project_dir / "pylock.toml").read_text()


def _without_generation_date(text):
    return re.sub(r"(?m)^generation_date = .*$", "", text)


def test_pure_python_reports_distribution_files(tmp_path):
    (entry,) = _resolve_with_pure_python(tmp_path, "json")

    assert entry.hashes == (f"sha256:{WHEEL_HASH}", f"sha256:{SDIST_HASH}")
    files = {item.name: item for item in entry.files}
    assert set(files) == {WHEEL_NAME, SDIST_NAME}
    wheel = files[WHEEL_NAME]
    assert wheel.url == f"https://files.pythonhosted.org/{WHEEL_NAME}"
    assert wheel.index_url == INDEX
    assert wheel.hashes == (f"sha256:{WHEEL_HASH}",)
    assert wheel.size == 61000
    assert wheel.upload_time == "2022-07-13T14:00:00.123456+00:00"
    # Files feed pylock.toml only; Pipfile.lock entries stay as they were.
    assert "files" not in entry.to_lockfile_dict()


@pytest.mark.parametrize("page", ["json", "html"])
def test_lock_writes_identical_pylock_without_simple_api_requests(
    tmp_path, monkeypatch, page
):
    locked = _resolve_with_pure_python(tmp_path, page)
    body, content_type, _parse = PAGES[page]

    # Today's path (pip and uv backends): no files, one request per package.
    lookup = _Session((body, content_type))
    without_files = [dataclasses.replace(entry, files=()) for entry in locked]
    expected = _lock(tmp_path / "lookup", monkeypatch, without_files, lookup)
    assert lookup.requests == [PAGE_URL]

    # Pure-python backend: the resolver's files, no request at all.
    session = _Session((body, content_type))
    actual = _lock(tmp_path / "resolver", monkeypatch, locked, session)
    assert session.requests == []

    assert _without_generation_date(actual) == _without_generation_date(expected)
    assert WHEEL_NAME in actual and SDIST_NAME in actual
    if page == "json":
        assert "size = 61000" in actual
        assert "pkgs%2Bx" in actual


def _write_lockfile(tmp_path, hashes=(WHEEL_HASH, SDIST_HASH)):
    lockfile = tmp_path / "Pipfile.lock"
    lockfile.write_text(
        json.dumps(
            {
                "_meta": {"sources": [{"name": "pypi", "url": INDEX}]},
                "default": {
                    "six": {
                        "version": "==1.17.0",
                        "index": "pypi",
                        "hashes": [f"sha256:{value}" for value in hashes],
                    }
                },
                "develop": {},
            }
        )
    )
    return lockfile


def _supplied(**overrides):
    files = [
        DistributionFile(
            name=WHEEL_NAME,
            url=f"https://files.pythonhosted.org/{WHEEL_NAME}",
            index_url=INDEX,
            hashes=(f"sha256:{WHEEL_HASH}",),
            size=61000,
            upload_time="2022-07-13T14:00:00.123456+00:00",
        ),
        DistributionFile(
            name=SDIST_NAME,
            url=f"https://files.pythonhosted.org/pkgs+x/{SDIST_NAME}",
            index_url=INDEX,
            hashes=(f"sha256:{SDIST_HASH}",),
            size=45000,
            upload_time="2022-02-03T12:00:00+00:00",
        ),
    ]
    return [dataclasses.replace(item, **overrides) for item in files]


def _packages(tmp_path, monkeypatch, resolver_files):
    session = _Session(PAGES["json"][:2])
    monkeypatch.setattr("pipenv.utils.internet.get_requests_session", session)
    pylock = PylockFile.from_lockfile(
        _write_lockfile(tmp_path), resolver_files=resolver_files
    )
    return pylock.packages, session.requests


def test_supplied_files_match_simple_api_lookup(tmp_path, monkeypatch):
    expected, requests = _packages(tmp_path, monkeypatch, None)
    assert requests == [PAGE_URL]

    key = resolver_files_key("six", "==1.17.0", "pypi")
    actual, requests = _packages(tmp_path, monkeypatch, {key: _supplied()})
    assert requests == []
    assert actual == expected


@pytest.mark.parametrize(
    "resolver_files",
    [
        pytest.param({}, id="not-supplied"),
        pytest.param(
            {resolver_files_key("six", "==1.17.0", "pypi"): _supplied()[:1]},
            id="hash-not-covered",
        ),
        pytest.param(
            {
                resolver_files_key("six", "==1.17.0", "pypi"): _supplied(
                    index_url="https://mirror.example.org/simple"
                )
            },
            id="other-index",
        ),
        pytest.param(
            {resolver_files_key("six", "==1.16.0", "pypi"): _supplied()},
            id="other-version",
        ),
        pytest.param(
            {
                resolver_files_key("six", "==1.17.0", "pypi"): [
                    _supplied()[0],
                    dataclasses.replace(
                        _supplied()[1], url="https://files.example.org/six/download"
                    ),
                ]
            },
            # The lookup names a file after its URL, as pip's Link does, so
            # a URL that names no distribution is not one of its files.
            id="url-names-no-distribution",
        ),
    ],
)
def test_falls_back_to_simple_api_lookup(tmp_path, monkeypatch, resolver_files):
    expected, _ = _packages(tmp_path, monkeypatch, None)
    actual, requests = _packages(tmp_path, monkeypatch, resolver_files)
    assert requests == [PAGE_URL]
    assert actual == expected


def test_old_responses_without_files_still_parse():
    entry = LockedRequirement.from_json_dict(
        {"name": "six", "version": "==1.17.0", "hashes": [f"sha256:{WHEEL_HASH}"]}
    )
    assert entry.files == ()
    assert "files" not in entry.to_json_dict()


def test_distribution_files_round_trip_and_do_not_affect_equality():
    entry = LockedRequirement(name="six", version="==1.17.0", files=tuple(_supplied()))
    wire = json.loads(json.dumps(entry.to_json_dict()))
    parsed = LockedRequirement.from_json_dict(wire)
    assert parsed.files == entry.files
    assert parsed == LockedRequirement(name="six", version="==1.17.0")


def test_a_local_file_index_keeps_the_lookup(tmp_path, monkeypatch):
    """The lookup records no files for a ``file://`` index (it cannot read a
    directory as a page), so supplied files are not used there either."""
    calls = []

    def lookup(name, index_url, hashes, source=None):
        calls.append(index_url)
        return []

    monkeypatch.setattr("pipenv.utils.pylock._files_for_lockfile_hashes", lookup)
    index = (tmp_path / "simple").as_uri()
    lockfile = _write_lockfile(tmp_path)
    data = json.loads(lockfile.read_text())
    data["_meta"]["sources"][0]["url"] = index
    lockfile.write_text(json.dumps(data))
    supplied = {
        resolver_files_key("six", "==1.17.0", "pypi"): _supplied(index_url=index)
    }

    expected = PylockFile.from_lockfile(lockfile).packages
    actual = PylockFile.from_lockfile(lockfile, resolver_files=supplied).packages

    assert len(calls) == 2  # the lookup ran for both, supplied files or not
    assert actual == expected


@pytest.mark.parametrize(
    "size, upload_time",
    [("61000", 1657720800), (True, ["2022-07-13"]), (None, {"t": 1})],
)
def test_wire_metadata_of_the_wrong_type_is_dropped(size, upload_time):
    wire = _supplied()[0].to_json_dict()
    wire.update(size=size, upload_time=upload_time)
    parsed = DistributionFile.from_json_dict(wire)
    assert (parsed.size, parsed.upload_time) == (None, None)
    assert parsed.url == wire["url"]


@pytest.mark.parametrize("upload_time", ["not a time", 1657720800])
def test_an_unparsable_upload_time_still_writes_the_file(
    tmp_path, monkeypatch, upload_time
):
    key = resolver_files_key("six", "==1.17.0", "pypi")
    expected, _ = _packages(tmp_path, monkeypatch, {key: _supplied()})
    bad = _supplied(upload_time=upload_time)
    actual, requests = _packages(tmp_path, monkeypatch, {key: bad})
    assert requests == []

    def without_upload_time(packages):
        def strip(item):
            return {k: v for k, v in item.items() if k != "upload-time"}

        return [
            {
                **package,
                "wheels": [strip(w) for w in package.get("wheels", [])],
                "sdist": strip(package.get("sdist", {})),
            }
            for package in packages
        ]

    assert "upload-time" not in str(actual)
    assert without_upload_time(actual) == without_upload_time(expected)
