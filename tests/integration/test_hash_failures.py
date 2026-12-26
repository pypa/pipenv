"""A missing release artifact must not leave a partial lock."""

import hashlib
import shutil
from pathlib import Path

import pytest


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
def test_missing_artifact_aborts_lock(
    pipenv_instance_file_pypi, local_package_server, backend, existing, monkeypatch
):
    root, url = local_package_server
    directory = root / "simple" / "six"
    directory.mkdir(parents=True)
    wheel = (
        Path(__file__).parents[1]
        / "test_artifacts/extra_pypi/six/six-1.16.0-py3-none-any.whl"
    )
    shutil.copy(wheel, directory)
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    page = directory / "index.html"
    valid = f'<a href="{wheel.name}#sha256={digest}">{wheel.name}</a>'
    page.write_text(valid, encoding="utf-8")

    with pipenv_instance_file_pypi() as project:
        project.pipfile_path.write_text(
            f'[[source]]\nname = "local"\nurl = "{url}/simple"\nverify_ssl = false\n'
            '[packages]\nsix = "==1.16.0"\n[pipenv]\nuse_pylock = true\n',
            encoding="utf-8",
        )
        locks = [project.lockfile_path, Path(project.path) / "pylock.toml"]
        if existing:
            result = project.pipenv(f"lock --resolver {backend}")
            assert result.returncode == 0, result.stderr
            before = [lock.read_bytes() for lock in locks]

        # The index changes inside the manifest cache's freshness window.
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(root.parent / "fresh-cache"))
        page.write_text(
            valid + '<a href="six-1.16.0.tar.gz">six-1.16.0.tar.gz</a>',
            encoding="utf-8",
        )
        result = project.pipenv(f"lock --resolver {backend}")
        assert result.returncode != 0
        assert "six-1.16.0.tar.gz" in result.stderr
        assert "404" in result.stderr
        assert "AttributeError" not in result.stderr
        if existing:
            assert [lock.read_bytes() for lock in locks] == before
        else:
            assert not any(lock.exists() for lock in locks)


@pytest.mark.parametrize("backend", ["pip", "pure-python"])
def test_lock_downloads_hashes_for_multiple_requirements(
    pipenv_instance_file_pypi, local_package_server, backend
):
    """Exercise the resolver's worker pool on an index without hash fragments."""
    root, url = local_package_server
    expected = {}
    fixtures = Path(__file__).parents[1] / "test_artifacts/extra_pypi"
    for name in ("six", "tomli"):
        wheel = next((fixtures / name).glob("*.whl"))
        directory = root / "simple" / name
        directory.mkdir(parents=True)
        shutil.copy(wheel, directory)
        (directory / "index.html").write_text(
            f'<a href="{wheel.name}">{wheel.name}</a>', encoding="utf-8"
        )
        expected[name] = "sha256:" + hashlib.sha256(wheel.read_bytes()).hexdigest()

    with pipenv_instance_file_pypi() as project:
        project.pipfile_path.write_text(
            f'[[source]]\nname = "local"\nurl = "{url}/simple"\nverify_ssl = false\n'
            '[packages]\nsix = "==1.16.0"\ntomli = "==2.0.1"\n',
            encoding="utf-8",
        )
        result = project.pipenv(f"lock --resolver {backend}")
        assert result.returncode == 0, result.stderr
        for name, digest in expected.items():
            assert project.lockfile["default"][name]["hashes"] == [digest]
