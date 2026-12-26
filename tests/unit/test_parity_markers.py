import tomllib
from zipfile import ZipFile

import pytest

from pipenv.patched.pip._vendor.packaging.markers import Marker
from tests.parity.cases_markers import extras, markers
from tests.parity.sources import digest
from tests.parity.targets import TARGETS


@pytest.mark.parametrize("target", TARGETS, ids=lambda t: t.id)
def test_marker_boundaries(tmp_path, target):
    case = markers(tmp_path, target)
    chosen, child = case.pins
    for pin in case.pins:
        assert Marker(pin.markers).evaluate(dict(target.env))
        wheel = next((tmp_path / "local" / pin.name).glob(f"*-{pin.version}-*.whl"))
        assert pin.hashes == (digest(wheel),)
    assert chosen.version == ("1.0" if target.env["python_version"] < "3.13" else "2.0")
    assert child.name == ("winleaf" if target.env["os_name"] == "nt" else "posixleaf")
    assert case.forbidden == (
        ("default", "posixleaf" if child.name == "winleaf" else "winleaf"),
    )


def test_extra_and_default_constraints(tmp_path):
    case = extras(tmp_path)
    manifest = tomllib.loads(case.manifest)
    assert manifest["packages"]["shared"] == "<2"
    assert len(list((tmp_path / "local/shared").glob("*.whl"))) == 2
    wheel = next((tmp_path / "local/rootpkg").glob("*.whl"))
    with ZipFile(wheel) as archive:
        metadata = archive.read("rootpkg-1.0.dist-info/METADATA").decode()
    assert "Requires-Dist: shared; extra == 'feature'" in metadata
    assert "Requires-Dist: unused; extra == 'unused'" in metadata
    for category, table in (
        ("default", "packages"),
        ("develop", "dev-packages"),
        ("docs", "docs"),
    ):
        assert manifest[table]["rootpkg"]["extras"] == ["feature"]
        if category != "default":
            assert "shared" not in manifest[table]
        pins = {p.name: p for p in case.pins if p.category == category}
        assert set(pins) == {"shared", "featureleaf", "rootpkg"}
        assert pins["shared"].version == "1.0"
        assert pins["rootpkg"].extras == ("feature",)
        assert (category, "unused") in case.forbidden
