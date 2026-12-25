import hashlib
import subprocess
import tomllib

import pytest

from tests.parity.cases_policy import CASES


@pytest.mark.parametrize(
    "case_id, version, spec, args",
    [
        ("policy_stable", "1.0", "*", ()),
        ("policy_prerelease", "2.0rc1", "*", ("--pre",)),
        ("policy_yanked", "3.0", "==3.0", ()),
    ],
)
def test_policy(tmp_path, case_id, version, spec, args):
    case = next(b for b in CASES if b.id == case_id)(tmp_path)
    directory = tmp_path / "local" / "releasepkg"
    page = (directory / "index.html").read_text()
    assert len(list(directory.glob("*.whl"))) == 3
    assert [
        line.split(">")[1].split("<")[0]
        for line in page.splitlines()
        if "data-yanked" in line
    ] == ["releasepkg-3.0-py3-none-any.whl"]
    assert tomllib.loads(case.manifest)["packages"] == {"releasepkg": spec}
    assert case.args == args
    assert case.install == (("releasepkg", version),)
    (pin,) = case.pins
    assert pin.version == version
    assert pin.index == "local"
    wheel = directory / f"releasepkg-{version}-py3-none-any.whl"
    assert pin.hashes == ("sha256:" + hashlib.sha256(wheel.read_bytes()).hexdigest(),)


@pytest.mark.parametrize(
    "case_id, name",
    [
        ("direct_git", "vcsdemo"),
        ("direct_wheel", "wheeldemo"),
        ("direct_editable", "editdemo"),
    ],
)
def test_direct(tmp_path, case_id, name):
    case = next(b for b in CASES if b.id == case_id)(tmp_path)
    (pin,) = case.pins
    assert pin.name == name
    assert case.install == ((name, "1.0"),)
    package = tomllib.loads(case.manifest)["packages"][name]
    assert pin.editable == package.get("editable", False)
    if case_id == "direct_wheel":
        (wheel,) = tmp_path.glob("downloads/wheeldemo/*.whl")
        assert package["file"] == pin.file == wheel.as_uri()
        assert pin.hashes == ("sha256:" + hashlib.sha256(wheel.read_bytes()).hexdigest(),)
        return
    if case_id == "direct_git":
        repo = tmp_path / "repository"
        revision = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=repo, text=True
        ).strip()
        assert package["git"] == pin.git == repo.as_uri()
        assert package["ref"] == pin.ref == revision
        assert package["subdirectory"] == pin.subdirectory == "src"
        src = repo / "src"
    else:
        src = tmp_path / "editable"
        assert pin.editable
        assert package["path"] == pin.path == src.as_posix()
    data = tomllib.loads((src / "pyproject.toml").read_text())
    assert data["build-system"]["requires"] == []
    assert data["project"]["name"] == name
