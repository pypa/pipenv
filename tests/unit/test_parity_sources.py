import subprocess
import tarfile
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener
from zipfile import ZipFile

import pytest

from tests.parity.sources import Index, digest, git_project, project, serve


def test_index(tmp_path):
    root = tmp_path / "has spaces"
    index = Index(root)
    assert "%20" in index.url
    wheel = index.wheel("leaf", "1", requires_python=">=3.11", yanked="test & check")
    tag = "py3-none-win32"
    other = index.wheel("leaf", "1", tag=tag)
    latest = index.wheel("leaf", "2")
    source = index.sdist("leaf", "1")
    page = (wheel.parent / "index.html").read_text()
    assert 'data-requires-python="&gt;=3.11"' in page
    assert 'data-yanked="test &amp; check"' in page
    for artifact in (wheel, other, latest, source):
        assert artifact.name + "#" + digest(artifact).replace(":", "=") in page
    with ZipFile(other) as archive:
        assert tag.encode() in archive.read("leaf-1.dist-info/WHEEL")
    with tarfile.open(source) as archive:
        assert "leaf-1/PKG-INFO" in archive.getnames()


def test_reproducible_artifacts(tmp_path):
    first = Index(tmp_path / "a")
    second = Index(tmp_path / "b")
    assert digest(first.wheel("leaf", "1")) == digest(second.wheel("leaf", "1"))
    assert digest(first.sdist("leaf", "1")) == digest(second.sdist("leaf", "1"))
    private = Index(tmp_path, "private")
    assert digest(first.wheel("leaf", "2")) != digest(private.wheel("leaf", "2"))


def test_loopback(tmp_path):
    index = Index(tmp_path)
    wheel = index.wheel("leaf", "1")
    missing = index.missing("leaf", "leaf-1.tar.gz")
    assert f'href="{missing.name}"' in (wheel.parent / "index.html").read_text()
    opener = build_opener(ProxyHandler({}))
    with serve(tmp_path) as url:
        with opener.open(url + "/local/leaf/" + wheel.name, timeout=5) as response:
            assert response.read() == wheel.read_bytes()
        with pytest.raises(HTTPError) as exc:
            opener.open(url + "/local/leaf/" + missing.name, timeout=5)
        assert exc.value.code == 404


def test_direct_projects(tmp_path):
    repo = tmp_path / "repo"
    revision = git_project(repo, "demo")
    assert (
        subprocess.check_output(
            ["git", "show", f"{revision}:src/pyproject.toml"], cwd=repo, text=True
        )
        == (repo / "src/pyproject.toml").read_text()
    )
    src = project(tmp_path / "editable source", "example")
    assert "requires=[]" in (src / "pyproject.toml").read_text()
