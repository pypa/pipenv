"""Opt-in smoke test for ``pipenv attest`` against the live PyPI.

This test is marked ``needs_internet`` and is skipped whenever the
integration-suite network probe (``tests/integration/conftest.py``) cannot
reach the outside world; it also skips itself if PyPI is unreachable at run
time. No mocking is done: the whole stack (simple index, provenance fetch,
sigstore verifier with the production TUF root) is exercised for real.

It downloads the ``sigstore`` sdist (a package known to publish PEP 740
attestations via PyPI trusted publishing), hashes it locally, and runs
``do_attest`` on it. The assertions are deliberately weak: the test checks
that the command runs, prints a per-file verdict line for the downloaded
file, and exits 0 or 1 -- never 2 (the network/usage-error code). Exit 0
means the attestation verified against the given ``--publisher``; exit 1
means it did not (the publisher identity below is a best-effort guess and
may not match the exact release-workflow URI sigstore used), which is
accepted because precise publisher URIs are version-specific. Verifying the
cryptographic result itself is not the goal here -- the unit tests cover
the verdict logic with mocks; this test only proves the network path
works end to end.
"""

import json
import urllib.request

import pytest

from pipenv.routines.attest import do_attest

SIGSTORE_VERSION = "4.6.0"
SDIST = f"sigstore-{SIGSTORE_VERSION}.tar.gz"
PUBLISHER = (
    "https://github.com/sigstore/sigstore-python/.github/workflows/"
    f"release.yml@refs/tags/v{SIGSTORE_VERSION}"
)
PYPI_SIMPLE_SIGSTORE = "https://pypi.org/simple/sigstore/"
REPOSITORY = "https://pypi.org/simple"


@pytest.mark.needs_internet
def test_attest_real_pypi_smoke(tmp_path, capsys):
    try:
        request = urllib.request.Request(
            PYPI_SIMPLE_SIGSTORE,
            headers={"Accept": "application/vnd.pypi.simple.v1+json"},
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            index = json.loads(response.read())
    except Exception as exc:
        pytest.skip(f"PyPI simple index unreachable: {exc}")

    files = [f for f in index.get("files", []) if f.get("filename") == SDIST]
    if not files:
        pytest.skip(f"{SDIST} is not listed on PyPI")

    dest = tmp_path / SDIST
    try:
        with urllib.request.urlopen(files[0]["url"], timeout=120) as response:
            dest.write_bytes(response.read())
    except Exception as exc:
        pytest.skip(f"could not download {SDIST} from PyPI: {exc}")

    with pytest.raises(SystemExit) as excinfo:
        do_attest([str(dest)], publisher=PUBLISHER, repository=REPOSITORY, strict=False)

    out, err = capsys.readouterr()
    combined = out + err
    assert excinfo.value.code in (0, 1), combined
    assert SDIST in combined
    assert any(word in combined for word in ("verified", "absent", "unverified"))
