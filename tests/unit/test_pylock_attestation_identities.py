"""Tests for PEP 751 ``[[packages.attestation-identities]]`` recording (GH-7069)."""

import json
import tomllib

import pytest

from pipenv.cli.command import cmd_pylock
from pipenv.exceptions import PipenvUsageError
from pipenv.patched.pip._vendor.packaging.pylock import Pylock
from pipenv.patched.pip._vendor.requests.exceptions import ConnectionError, HTTPError
from pipenv.project import Project
from pipenv.resolver.schema import DistributionFile
from pipenv.utils.pylock import (
    PylockFile,
    PylockFormatError,
    PylockGenerationError,
    resolver_files_key,
)

WHEEL_HASH = "a" * 64
SDIST_HASH = "b" * 64
WHEEL_HASH_V2 = "c" * 64

INDEX_URL = "https://pypi.org/simple"
SIMPLE_URL = "https://pypi.org/simple/demo/"
WHEEL_NAME = "demo-1.0.0-py3-none-any.whl"
SDIST_NAME = "demo-1.0.0.tar.gz"
WHEEL_PROVENANCE_URL = (
    "https://pypi.org/integrity/demo/1.0.0/demo-1.0.0-py3-none-any.whl/provenance"
)
SDIST_PROVENANCE_URL = (
    "https://pypi.org/integrity/demo/1.0.0/demo-1.0.0.tar.gz/provenance"
)

GITHUB_PUBLISHER = {
    "kind": "GitHub",
    "repository": "pypa/demo",
    "workflow": "release.yml",
    "environment": "pypi",
}

GITLAB_PUBLISHER = {
    "kind": "GitLab",
    "repository": "group/demo",
    "workflow_filepath": ".gitlab-ci.yml",
    "environment": "production",
}

CUSTOM_PUBLISHER = {
    "kind": "Google",
    "email": "release-bot@example.com",
    "custom_claim": "v1",
}


class _Response:
    def __init__(
        self,
        body,
        *,
        url,
        content_type="application/json",
        status_code=200,
    ):
        self.content = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.headers = {"Content-Type": content_type}
        self.encoding = "utf-8"
        self.url = url
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise HTTPError(f"HTTP {self.status_code} for {self.url}")


class _MockSession:
    def __init__(self, responses):
        self.responses = responses
        self.requested_urls = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def get(self, url, **kwargs):
        self.requested_urls.append(url)
        handler = self.responses[url]
        if isinstance(handler, Exception):
            raise handler
        return handler


def _write_lockfile(tmp_path, *, version="==1.0.0", hashes=None):
    lockfile = tmp_path / "Pipfile.lock"
    lockfile.write_text(
        json.dumps(
            {
                "_meta": {
                    "sources": [{"name": "pypi", "url": INDEX_URL, "verify_ssl": True}]
                },
                "default": {
                    "demo": {
                        "version": version,
                        "hashes": hashes
                        or [f"sha256:{WHEEL_HASH}", f"sha256:{SDIST_HASH}"],
                    }
                },
                "develop": {},
            }
        ),
        encoding="utf-8",
    )
    return lockfile


def _simple_page(*, wheel_provenance=WHEEL_PROVENANCE_URL, sdist_provenance=None):
    wheel = {
        "filename": WHEEL_NAME,
        "url": f"https://files.pythonhosted.org/{WHEEL_NAME}",
        "hashes": {"sha256": WHEEL_HASH},
    }
    if wheel_provenance is not None:
        wheel["provenance"] = wheel_provenance
    sdist = {
        "filename": SDIST_NAME,
        "url": f"https://files.pythonhosted.org/{SDIST_NAME}",
        "hashes": {"sha256": SDIST_HASH},
    }
    if sdist_provenance is not None:
        sdist["provenance"] = sdist_provenance
    return _Response(
        {"meta": {"api-version": "1.1"}, "name": "demo", "files": [wheel, sdist]},
        url=SIMPLE_URL,
        content_type="application/vnd.pypi.simple.v1+json",
    )


def _provenance_doc(*publishers):
    return {
        "version": 1,
        "attestation_bundles": [
            {"publisher": publisher, "attestations": []} for publisher in publishers
        ],
    }


def test_record_attestation_identities_writes_valid_pylock(tmp_path, monkeypatch):
    """Fixture package with provenance records [[packages.attestation-identities]]
    and passes both PylockFile.validate() and packaging.pylock.Pylock.from_dict()."""
    # Include a null optional field like PyPI returns for unset environments.
    publisher_with_null = {
        "kind": "GitHub",
        "repository": "pypa/demo",
        "workflow": "release.yml",
        "environment": None,
    }
    session = _MockSession(
        {
            SIMPLE_URL: _simple_page(
                wheel_provenance=WHEEL_PROVENANCE_URL,
                sdist_provenance=SDIST_PROVENANCE_URL,
            ),
            WHEEL_PROVENANCE_URL: _Response(
                _provenance_doc(publisher_with_null), url=WHEEL_PROVENANCE_URL
            ),
            SDIST_PROVENANCE_URL: _Response(
                _provenance_doc(publisher_with_null), url=SDIST_PROVENANCE_URL
            ),
        }
    )
    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session", lambda **kwargs: session
    )
    lockfile = _write_lockfile(tmp_path)

    pylock = PylockFile.from_lockfile(lockfile, record_attestation_identities=True)
    raw_bytes = pylock.write()
    text = raw_bytes.decode("utf-8")

    assert "[[packages.attestation-identities]]" in text
    # Simple API page is fetched only once (reused for files + provenance URLs).
    assert session.requested_urls.count(SIMPLE_URL) == 1

    reloaded = PylockFile.from_path(pylock.path)
    reloaded.validate()
    assert reloaded.packages[0]["attestation-identities"] == [
        {
            "kind": "GitHub",
            "repository": "pypa/demo",
            "workflow": "release.yml",
        }
    ]

    # Also validate against packaging's PEP 751 schema parser.
    parsed = Pylock.from_dict(tomllib.loads(text))
    assert list(parsed.packages[0].attestation_identities or []) == [
        {
            "kind": "GitHub",
            "repository": "pypa/demo",
            "workflow": "release.yml",
        }
    ]


def test_pylock_validate_cli_accepts_attestation_identities(
    tmp_path, monkeypatch, capsys
):
    """``pipenv pylock --validate`` accepts a lock with recorded identities."""
    session = _MockSession(
        {
            SIMPLE_URL: _simple_page(wheel_provenance=WHEEL_PROVENANCE_URL),
            WHEEL_PROVENANCE_URL: _Response(
                _provenance_doc(GITHUB_PUBLISHER), url=WHEEL_PROVENANCE_URL
            ),
        }
    )
    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session", lambda **kwargs: session
    )
    (tmp_path / "Pipfile").write_text(
        f'[[source]]\nurl = "{INDEX_URL}"\nverify_ssl = true\nname = "pypi"\n\n'
        "[pipenv]\nlock_format = 'pylock'\nrecord_attestation_identities = true\n\n"
        "[packages]\ndemo = '==1.0.0'\n",
        encoding="utf-8",
    )
    lockfile = _write_lockfile(tmp_path)
    pylock = PylockFile.from_lockfile(lockfile, record_attestation_identities=True)
    pylock.write()

    monkeypatch.chdir(tmp_path)
    project = Project(chdir=False)

    class _Args:
        dev_groups = "dev"
        generate = False
        from_pyproject = False
        validate = True
        output = None

    class _State:
        pass

    state = _State()
    state.project = project

    cmd_pylock(_Args(), state)
    out = capsys.readouterr().out
    assert "valid" in out.lower()


def test_recording_off_makes_no_extra_requests(tmp_path, monkeypatch):
    """With recording off, locking makes no provenance requests and skips Simple API
    when resolver_files covers the package."""
    session = _MockSession({SIMPLE_URL: _simple_page()})
    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session", lambda **kwargs: session
    )
    lockfile = _write_lockfile(tmp_path)
    resolver_files = {
        resolver_files_key("demo", "==1.0.0", None): (
            DistributionFile(
                name=WHEEL_NAME,
                url=f"https://files.pythonhosted.org/{WHEEL_NAME}",
                index_url=INDEX_URL,
                hashes=(f"sha256:{WHEEL_HASH}",),
            ),
            DistributionFile(
                name=SDIST_NAME,
                url=f"https://files.pythonhosted.org/{SDIST_NAME}",
                index_url=INDEX_URL,
                hashes=(f"sha256:{SDIST_HASH}",),
            ),
        )
    }

    pylock = PylockFile.from_lockfile(
        lockfile,
        resolver_files=resolver_files,
        record_attestation_identities=False,
    )
    assert session.requested_urls == []
    assert "attestation-identities" not in pylock.packages[0]

    # Even without resolver_files, recording off never fetches provenance URLs.
    pylock2 = PylockFile.from_lockfile(lockfile, record_attestation_identities=False)
    assert session.requested_urls == [SIMPLE_URL]
    assert "attestation-identities" not in pylock2.packages[0]


def test_recording_on_with_resolver_files_fetches_provenance(tmp_path, monkeypatch):
    """When resolver_files avoids file lookup, recording on still fetches provenance."""
    session = _MockSession(
        {
            SIMPLE_URL: _simple_page(wheel_provenance=WHEEL_PROVENANCE_URL),
            WHEEL_PROVENANCE_URL: _Response(
                _provenance_doc(GITLAB_PUBLISHER), url=WHEEL_PROVENANCE_URL
            ),
        }
    )
    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session", lambda **kwargs: session
    )
    lockfile = _write_lockfile(tmp_path)
    resolver_files = {
        resolver_files_key("demo", "==1.0.0", None): (
            DistributionFile(
                name=WHEEL_NAME,
                url=f"https://files.pythonhosted.org/{WHEEL_NAME}",
                index_url=INDEX_URL,
                hashes=(f"sha256:{WHEEL_HASH}",),
            ),
            DistributionFile(
                name=SDIST_NAME,
                url=f"https://files.pythonhosted.org/{SDIST_NAME}",
                index_url=INDEX_URL,
                hashes=(f"sha256:{SDIST_HASH}",),
            ),
        )
    }

    pylock = PylockFile.from_lockfile(
        lockfile,
        resolver_files=resolver_files,
        record_attestation_identities=True,
    )
    assert pylock.packages[0]["attestation-identities"] == [GITLAB_PUBLISHER]


def test_unknown_publisher_kind_recorded_unchanged(tmp_path, monkeypatch):
    """Every publisher kind and its keys are recorded unchanged."""
    session = _MockSession(
        {
            SIMPLE_URL: _simple_page(wheel_provenance=WHEEL_PROVENANCE_URL),
            WHEEL_PROVENANCE_URL: _Response(
                _provenance_doc(CUSTOM_PUBLISHER), url=WHEEL_PROVENANCE_URL
            ),
        }
    )
    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session", lambda **kwargs: session
    )
    lockfile = _write_lockfile(tmp_path)

    pylock = PylockFile.from_lockfile(lockfile, record_attestation_identities=True)
    pylock.write()
    reloaded = PylockFile.from_path(pylock.path)
    reloaded.validate()
    assert reloaded.packages[0]["attestation-identities"] == [CUSTOM_PUBLISHER]


def test_package_without_attestation_stays_valid(tmp_path, monkeypatch):
    """Packages with no provenance field stay valid and omit attestation-identities."""
    session = _MockSession(
        {
            SIMPLE_URL: _simple_page(wheel_provenance=None, sdist_provenance=None),
        }
    )
    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session", lambda **kwargs: session
    )
    lockfile = _write_lockfile(tmp_path)

    pylock = PylockFile.from_lockfile(lockfile, record_attestation_identities=True)
    pylock.write()
    reloaded = PylockFile.from_path(pylock.path)
    reloaded.validate()
    assert "attestation-identities" not in reloaded.packages[0]


@pytest.mark.parametrize(
    "provenance_response",
    [
        ConnectionError("connection reset"),
        _Response("server error", url=WHEEL_PROVENANCE_URL, status_code=503),
        _Response("not found", url=WHEEL_PROVENANCE_URL, status_code=404),
        _Response(b"not-valid-json", url=WHEEL_PROVENANCE_URL),
        _Response({"version": 1}, url=WHEEL_PROVENANCE_URL),
    ],
)
def test_provenance_fetch_failure_not_confused_with_absent(
    tmp_path, monkeypatch, provenance_response
):
    """Failure to fetch or parse advertised provenance raises instead of returning empty."""
    session = _MockSession(
        {
            SIMPLE_URL: _simple_page(wheel_provenance=WHEEL_PROVENANCE_URL),
            WHEEL_PROVENANCE_URL: provenance_response,
        }
    )
    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session", lambda **kwargs: session
    )
    lockfile = _write_lockfile(tmp_path)

    with pytest.raises(PylockGenerationError, match="provenance"):
        PylockFile.from_lockfile(lockfile, record_attestation_identities=True)


def test_relock_reports_changed_added_and_removed_identities(
    tmp_path, monkeypatch, capsys
):
    """Relocking warns with old and new identities on add, change, and remove."""
    lockfile = _write_lockfile(tmp_path)

    # 1. Initial lock with no provenance.
    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session",
        lambda **kwargs: _MockSession({SIMPLE_URL: _simple_page(wheel_provenance=None)}),
    )
    initial = PylockFile.from_lockfile(lockfile, record_attestation_identities=True)
    initial.write()
    assert "attestation-identities" not in initial.packages[0]

    # 2. Relock when publisher identity is added.
    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session",
        lambda **kwargs: _MockSession(
            {
                SIMPLE_URL: _simple_page(wheel_provenance=WHEEL_PROVENANCE_URL),
                WHEEL_PROVENANCE_URL: _Response(
                    _provenance_doc(GITHUB_PUBLISHER), url=WHEEL_PROVENANCE_URL
                ),
            }
        ),
    )
    added = PylockFile.from_lockfile(lockfile, record_attestation_identities=True)
    added.write()
    stderr = capsys.readouterr().err
    assert "added" in stderr
    assert "pypa/demo" in stderr
    assert "verified" not in stderr.lower()

    # 3. Relock when publisher identity changes to a new owner.
    new_publisher = {
        "kind": "GitHub",
        "repository": "other-org/demo",
        "workflow": "publish.yml",
    }
    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session",
        lambda **kwargs: _MockSession(
            {
                SIMPLE_URL: _simple_page(wheel_provenance=WHEEL_PROVENANCE_URL),
                WHEEL_PROVENANCE_URL: _Response(
                    _provenance_doc(new_publisher), url=WHEEL_PROVENANCE_URL
                ),
            }
        ),
    )
    changed = PylockFile.from_lockfile(lockfile, record_attestation_identities=True)
    changed.write()
    stderr = capsys.readouterr().err
    assert "changed" in stderr
    assert "pypa/demo" in stderr
    assert "other-org/demo" in stderr
    assert "verified" not in stderr.lower()
    assert PylockFile.from_path(changed.path).packages[0]["attestation-identities"] == [
        new_publisher
    ]

    # 4. Relock when publisher identity is removed.
    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session",
        lambda **kwargs: _MockSession({SIMPLE_URL: _simple_page(wheel_provenance=None)}),
    )
    removed = PylockFile.from_lockfile(lockfile, record_attestation_identities=True)
    removed.write()
    stderr = capsys.readouterr().err
    assert "removed" in stderr
    assert "other-org/demo" in stderr
    assert "attestation-identities" not in PylockFile.from_path(removed.path).packages[0]


def test_preserves_identities_written_by_another_tool(tmp_path, monkeypatch):
    """Identities already present in a lock written by another tool are preserved
    for unchanged locked releases when recording is off."""
    foreign_pylock = tmp_path / "pylock.toml"
    wheel_url = f"https://files.pythonhosted.org/{WHEEL_NAME}"
    sdist_url = f"https://files.pythonhosted.org/{SDIST_NAME}"
    foreign_pylock.write_text(
        f"""\
lock-version = "1.0"
created-by = "uv"

[[packages]]
name = "demo"
version = "1.0.0"
index = "https://pypi.org/simple/"
wheels = [
    {{name = "{WHEEL_NAME}", url = "{wheel_url}", hashes = {{sha256 = "{WHEEL_HASH}"}}}},
]
sdist = {{name = "{SDIST_NAME}", url = "{sdist_url}", hashes = {{sha256 = "{SDIST_HASH}"}}}}

[[packages.attestation-identities]]
kind = "GitHub"
repository = "upstream/demo"
workflow = "ci.yml"
""",
        encoding="utf-8",
    )

    session = _MockSession({SIMPLE_URL: _simple_page(wheel_provenance=None)})
    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session", lambda **kwargs: session
    )
    lockfile = _write_lockfile(tmp_path)

    # Recording off: preserves foreign identities for the unchanged release without
    # making any provenance request.
    regenerated = PylockFile.from_lockfile(
        lockfile,
        pylock_path=foreign_pylock,
        record_attestation_identities=False,
    )
    regenerated.write()
    reloaded = PylockFile.from_path(foreign_pylock)
    reloaded.validate()
    assert reloaded.packages[0]["attestation-identities"] == [
        {
            "kind": "GitHub",
            "repository": "upstream/demo",
            "workflow": "ci.yml",
        }
    ]


def test_settings_record_attestation_identities(tmp_path, monkeypatch):
    """Opt-in setting supports [pipenv] and [tool.pipenv], Pipfile wins, no env var."""
    pipfile = tmp_path / "Pipfile"
    pyproject = tmp_path / "pyproject.toml"
    pipfile.write_text(
        f'[[source]]\nurl = "{INDEX_URL}"\nverify_ssl = true\nname = "pypi"\n\n[packages]\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    # Default is False, and env vars have no effect.
    monkeypatch.setenv("PIPENV_RECORD_ATTESTATION_IDENTITIES", "1")
    project = Project(chdir=False)
    assert project.settings.record_attestation_identities is False

    # Enabled via pyproject.toml [tool.pipenv].
    pyproject.write_text(
        "[tool.pipenv]\nrecord_attestation_identities = true\n",
        encoding="utf-8",
    )
    assert project.settings.record_attestation_identities is True

    # Explicit false in Pipfile [pipenv] overrides pyproject.toml.
    pipfile.write_text(
        f'[[source]]\nurl = "{INDEX_URL}"\nverify_ssl = true\nname = "pypi"\n\n'
        "[pipenv]\nrecord_attestation_identities = false\n\n[packages]\n",
        encoding="utf-8",
    )
    project = Project(chdir=False)
    assert project.settings.record_attestation_identities is False

    # Non-boolean value raises PipenvUsageError.
    pipfile.write_text(
        f'[[source]]\nurl = "{INDEX_URL}"\nverify_ssl = true\nname = "pypi"\n\n'
        '[pipenv]\nrecord_attestation_identities = "yes"\n\n[packages]\n',
        encoding="utf-8",
    )
    project = Project(chdir=False)
    with pytest.raises(PipenvUsageError, match="record_attestation_identities"):
        _ = project.settings.record_attestation_identities


def test_validation_rejects_malformed_attestation_identities(tmp_path):
    """PylockFile.validate() rejects invalid attestation-identities shapes."""
    base_pkg = {
        "name": "demo",
        "version": "1.0.0",
        "index": "https://pypi.org/simple/",
        "sdist": {
            "name": SDIST_NAME,
            "url": f"https://files.pythonhosted.org/{SDIST_NAME}",
            "hashes": {"sha256": SDIST_HASH},
        },
    }

    bad_cases = [
        ("not-a-list", "must be an array of tables"),
        (["not-a-table"], "must be a table"),
        ([{"repository": "pypa/demo"}], "kind must be a non-empty string"),
        ([{"kind": ""}], "kind must be a non-empty string"),
    ]
    for bad_value, expected_msg in bad_cases:
        pylock = PylockFile(
            path=tmp_path / "pylock.toml",
            data={
                "lock-version": "1.0",
                "created-by": "pipenv",
                "packages": [{**base_pkg, "attestation-identities": bad_value}],
            },
        )
        with pytest.raises(PylockFormatError, match=expected_msg):
            pylock.validate()


def test_write_with_both_attestation_identities_and_tool_hashes(tmp_path):
    """Writing a package with wheels, sdist, attestation-identities, and tool.pipenv
    produces valid TOML parseable by tomllib and packaging.pylock."""
    pylock = PylockFile(
        path=tmp_path / "pylock.toml",
        data={
            "lock-version": "1.0",
            "created-by": "pipenv",
            "packages": [
                {
                    "name": "demo",
                    "version": "1.0.0",
                    "index": "https://pypi.org/simple/",
                    "wheels": [
                        {
                            "name": WHEEL_NAME,
                            "url": f"https://files.pythonhosted.org/{WHEEL_NAME}",
                            "hashes": {"sha256": WHEEL_HASH},
                        }
                    ],
                    "sdist": {
                        "name": SDIST_NAME,
                        "url": f"https://files.pythonhosted.org/{SDIST_NAME}",
                        "hashes": {"sha256": SDIST_HASH},
                    },
                    "attestation-identities": [GITHUB_PUBLISHER, CUSTOM_PUBLISHER],
                    "tool": {"pipenv": {"hashes": [f"sha256:{WHEEL_HASH_V2}"]}},
                },
                {
                    "name": "second",
                    "version": "2.0.0",
                    "index": "https://pypi.org/simple/",
                    "sdist": {
                        "name": "second-2.0.0.tar.gz",
                        "url": "https://files.pythonhosted.org/second-2.0.0.tar.gz",
                        "hashes": {"sha256": WHEEL_HASH_V2},
                    },
                },
            ],
        },
    )
    raw = pylock.write().decode("utf-8")
    parsed = Pylock.from_dict(tomllib.loads(raw))
    assert len(parsed.packages) == 2
    assert list(parsed.packages[0].attestation_identities or []) == [
        GITHUB_PUBLISHER,
        CUSTOM_PUBLISHER,
    ]
    assert parsed.packages[0].tool == {"pipenv": {"hashes": [f"sha256:{WHEEL_HASH_V2}"]}}
    assert parsed.packages[1].name == "second"


def test_lockfile_write_both_formats_records_identities_only_in_pylock(
    tmp_path, monkeypatch
):
    """``Lockfile.write()`` writes attestation identities only to pylock.toml,
    never to Pipfile.lock, and respects ``[pipenv] record_attestation_identities``."""
    session = _MockSession(
        {
            SIMPLE_URL: _simple_page(wheel_provenance=WHEEL_PROVENANCE_URL),
            WHEEL_PROVENANCE_URL: _Response(
                _provenance_doc(GITHUB_PUBLISHER), url=WHEEL_PROVENANCE_URL
            ),
        }
    )
    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session", lambda **kwargs: session
    )
    (tmp_path / "Pipfile").write_text(
        f'[[source]]\nurl = "{INDEX_URL}"\nverify_ssl = true\nname = "pypi"\n\n'
        '[pipenv]\nlock_format = "both"\nrecord_attestation_identities = true\n\n'
        '[packages]\ndemo = "==1.0.0"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    project = Project(chdir=False)
    lock_content = {
        "_meta": {
            "hash": {"sha256": project.pipfile.calculate_hash()},
            "pipfile-spec": 6,
            "requires": {},
            "sources": [{"name": "pypi", "url": INDEX_URL, "verify_ssl": True}],
        },
        "default": {
            "demo": {
                "version": "==1.0.0",
                "hashes": [f"sha256:{WHEEL_HASH}", f"sha256:{SDIST_HASH}"],
            }
        },
        "develop": {},
    }

    project.lockfile.write(lock_content)

    pipfile_lock = json.loads((tmp_path / "Pipfile.lock").read_text(encoding="utf-8"))
    assert "attestation-identities" not in pipfile_lock["default"]["demo"]
    assert "attestation_identities" not in pipfile_lock["default"]["demo"]

    pylock = PylockFile.from_path(tmp_path / "pylock.toml")
    pylock.validate()
    assert pylock.packages[0]["attestation-identities"] == [GITHUB_PUBLISHER]


class _RedirectResponse(_Response):
    def __init__(self, *, url, location=None, status_code=302):
        super().__init__(b"", url=url, content_type="text/plain", status_code=status_code)
        if location is not None:
            self.headers["Location"] = location


class _RecordingSession(_MockSession):
    def __init__(self, responses):
        super().__init__(responses)
        self.call_kwargs = []

    def get(self, url, **kwargs):
        self.call_kwargs.append(kwargs)
        return super().get(url, **kwargs)


@pytest.mark.parametrize(
    "bad_provenance_url",
    [
        "http://pypi.org/integrity/demo/1.0.0/demo-1.0.0-py3-none-any.whl/provenance",
        "http://localhost:8000/provenance",
        "file:///etc/passwd",
        "ftp://pypi.org/provenance",
        "/integrity/demo/1.0.0/demo-1.0.0-py3-none-any.whl/provenance",
        "demo-1.0.0-py3-none-any.whl.provenance",
        "//pypi.org/integrity/demo/provenance",
        "https:///missing-host/provenance",
        "https://pypi.org:notaport/provenance",
        "https://pypi.org:70000/provenance",
        "https://[::1/provenance",
        "https://pypi.org/provenance\nX-Injected: 1",
    ],
)
def test_rejects_insecure_or_malformed_provenance_urls(
    tmp_path, monkeypatch, bad_provenance_url
):
    """Simple API provenance locations must be fully qualified HTTPS URLs per PEP 740
    and must be rejected before issuing any provenance request."""
    session = _MockSession(
        {SIMPLE_URL: _simple_page(wheel_provenance=bad_provenance_url)}
    )
    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session", lambda **kwargs: session
    )
    lockfile = _write_lockfile(tmp_path)

    with pytest.raises(PylockGenerationError, match="provenance|Provenance"):
        PylockFile.from_lockfile(
            lockfile_path=lockfile,
            pylock_path=tmp_path / "pylock.toml",
            record_attestation_identities=True,
        )

    assert session.requested_urls == [SIMPLE_URL]


def test_fetch_provenance_rejects_insecure_url_before_opening_session(monkeypatch):
    """Direct calls to ``_fetch_provenance_document_identities`` reject non-HTTPS URLs
    before opening a requests session configured for the package index."""
    from pipenv.utils.pylock import _fetch_provenance_document_identities

    called = False

    def fail_session(**kwargs):
        nonlocal called
        called = True
        raise AssertionError("session should not be opened for insecure provenance URL")

    monkeypatch.setattr("pipenv.utils.internet.get_requests_session", fail_session)

    with pytest.raises(PylockGenerationError, match="HTTPS"):
        _fetch_provenance_document_identities(
            "http://private.example/integrity/demo/provenance",
            package_name="demo",
            filename=WHEEL_NAME,
            index_url="https://user:secret@private.example/simple",
            source={"name": "private", "url": "https://private.example/simple"},
            provenance_cache={},
        )

    assert called is False


@pytest.mark.parametrize(
    "redirect_location",
    [
        "http://pypi.org/integrity/demo/provenance",
        "file:///etc/passwd",
        "https://pypi.org:badport/provenance",
    ],
)
def test_fetch_provenance_rejects_redirect_to_insecure_or_malformed_url(
    tmp_path, monkeypatch, redirect_location
):
    """Redirects to non-HTTPS or malformed URLs are rejected before following them."""
    session = _RecordingSession(
        {
            SIMPLE_URL: _simple_page(wheel_provenance=WHEEL_PROVENANCE_URL),
            WHEEL_PROVENANCE_URL: _RedirectResponse(
                url=WHEEL_PROVENANCE_URL, location=redirect_location
            ),
        }
    )
    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session", lambda **kwargs: session
    )
    lockfile = _write_lockfile(tmp_path)

    with pytest.raises(PylockGenerationError, match="provenance|Provenance"):
        PylockFile.from_lockfile(
            lockfile_path=lockfile,
            pylock_path=tmp_path / "pylock.toml",
            record_attestation_identities=True,
        )

    assert session.requested_urls == [SIMPLE_URL, WHEEL_PROVENANCE_URL]
    assert session.call_kwargs[-1]["allow_redirects"] is False


def test_fetch_provenance_follows_https_redirect_and_checks_final_url(
    tmp_path, monkeypatch
):
    """Relative or absolute HTTPS redirects succeed; an insecure final response URL fails."""
    redirected_url = "https://pypi.org/v2/integrity/demo/provenance"
    ok_session = _RecordingSession(
        {
            SIMPLE_URL: _simple_page(wheel_provenance=WHEEL_PROVENANCE_URL),
            WHEEL_PROVENANCE_URL: _RedirectResponse(
                url=WHEEL_PROVENANCE_URL, location="/v2/integrity/demo/provenance"
            ),
            redirected_url: _Response(
                _provenance_doc(GITHUB_PUBLISHER), url=redirected_url
            ),
        }
    )
    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session", lambda **kwargs: ok_session
    )
    lockfile = _write_lockfile(tmp_path)

    pylock = PylockFile.from_lockfile(
        lockfile_path=lockfile,
        pylock_path=tmp_path / "pylock.toml",
        record_attestation_identities=True,
    )
    assert pylock.packages[0]["attestation-identities"] == [GITHUB_PUBLISHER]
    assert ok_session.requested_urls == [
        SIMPLE_URL,
        WHEEL_PROVENANCE_URL,
        redirected_url,
    ]

    # Even if a transport followed a redirect internally to HTTP, final response.url is rejected.
    downgraded_session = _MockSession(
        {
            SIMPLE_URL: _simple_page(wheel_provenance=WHEEL_PROVENANCE_URL),
            WHEEL_PROVENANCE_URL: _Response(
                _provenance_doc(GITHUB_PUBLISHER),
                url="http://evil.example/integrity/demo/provenance",
            ),
        }
    )
    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session", lambda **kwargs: downgraded_session
    )
    with pytest.raises(PylockGenerationError, match="HTTPS"):
        PylockFile.from_lockfile(
            lockfile_path=lockfile,
            pylock_path=tmp_path / "pylock.toml",
            record_attestation_identities=True,
        )


def test_fetch_provenance_rejects_excessive_redirects(tmp_path, monkeypatch):
    """Redirect loops on provenance endpoints fail with PylockGenerationError."""
    session = _MockSession(
        {
            SIMPLE_URL: _simple_page(wheel_provenance=WHEEL_PROVENANCE_URL),
            WHEEL_PROVENANCE_URL: _RedirectResponse(
                url=WHEEL_PROVENANCE_URL, location=WHEEL_PROVENANCE_URL
            ),
        }
    )
    monkeypatch.setattr(
        "pipenv.utils.internet.get_requests_session", lambda **kwargs: session
    )
    lockfile = _write_lockfile(tmp_path)

    with pytest.raises(PylockGenerationError, match="Too many redirects"):
        PylockFile.from_lockfile(
            lockfile_path=lockfile,
            pylock_path=tmp_path / "pylock.toml",
            record_attestation_identities=True,
        )
