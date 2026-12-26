import tomllib
from email.parser import BytesParser
from zipfile import ZipFile

import pytest

from tests.parity.cases_artifacts import CASES
from tests.parity.sources import digest

BUILDERS = {builder.id: builder for builder in CASES}


def test_transitive_pin_excludes_public_bytes(tmp_path):
    case = BUILDERS["private_index"](tmp_path)
    manifest = tomllib.loads(case.manifest)
    assert manifest["packages"]["shared"]["index"] == "private"
    assert "shared" not in manifest["dev-packages"]
    with ZipFile(next((tmp_path / "public/devtool").glob("*.whl"))) as wheel:
        metadata = wheel.read("devtool-1.0.dist-info/METADATA")
        assert BytesParser().parsebytes(metadata)["Requires-Dist"] == "shared"
    public = next((tmp_path / "public/shared").glob("*.whl"))
    private = tmp_path / "private/shared" / public.name
    assert digest(private) != digest(public)
    shared = [p for p in case.pins if p.name == "shared"]
    assert {p.category for p in shared} == {"default", "develop"}
    assert all(p.hashes == (digest(private),) and p.index == "private" for p in shared)


def test_all_distribution_digests(tmp_path):
    case = BUILDERS["artifact_set"](tmp_path)
    package = tmp_path / "local/bundle"
    wheels = list(package.glob("*.whl"))
    sdist = package / "bundle-1.0.tar.gz"
    assert len(wheels) == 2
    expected = {digest(file) for file in [*wheels, sdist]}
    assert len(expected) == 3
    assert set(case.pins[0].hashes) == expected


@pytest.mark.parametrize("state", ["existing", "absent"])
def test_missing_distribution_requires_failed_lock(tmp_path, state):
    case = BUILDERS[f"artifact_{state}"](tmp_path)
    page = tmp_path / "local/bundle/index.html"
    assert 'href="bundle-1.0.tar.gz"' in page.read_text()
    assert not (page.parent / "bundle-1.0.tar.gz").exists()
    assert case.failure == "artifact" and case.packages == ("bundle",)
    assert (case.previous is None) == (state == "absent")
