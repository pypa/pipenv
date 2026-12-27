"""Verify that source pins govern candidate selection and both lock formats."""

from pathlib import Path

from tests.parity.sources import Index, digest


def test_private_pin_with_extras(pipenv_instance_file_pypi, tmp_path):
    public = Index(tmp_path, "public")
    private = Index(tmp_path, "private")
    public.wheel("shared", "2.0")
    public.wheel("shared", "1.0")
    wheel = private.wheel("shared", "1.0", extras=["feature"])
    with pipenv_instance_file_pypi() as project:
        project.pipfile_path.write_text(
            public.source
            + private.source
            + '[packages]\nshared = {version="*", extras=["feature"], index="private"}\n'
            "[pipenv]\nuse_pylock = true\n",
            encoding="utf-8",
        )
        result = project.pipenv("lock --resolver pure-python")
        assert result.returncode == 0, result.stderr
        entry = project.lockfile["default"]["shared"]
        assert entry["index"] == "private"
        assert entry["version"] == "==1.0"
        assert entry["hashes"] == [digest(wheel)]
        pylock = (Path(project.path) / "pylock.toml").read_text(encoding="utf-8")
        assert wheel.as_uri() in pylock
        assert public.url + "/shared/" not in pylock


def test_archived_project_warns_once_without_changing_lock(
    pipenv_instance_pypi, tmp_path, monkeypatch
):
    index = Index(tmp_path)
    wheel = index.wheel("shared", "1.0")
    other = Index(tmp_path, "other")
    other_page = other.wheel("shared", "1.0").parent / "index.html"
    other_page.write_text(
        '<meta name="pypi:project-status" content="deprecated">\n'
        + other_page.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    with pipenv_instance_pypi() as project:
        project.pipfile_path.write_text(
            index.source
            + other.source
            + '[packages]\nshared = {version="*", index="local"}\n'
            + '[dev-packages]\nshared = {version="*", index="other"}\n',
            encoding="utf-8",
        )
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "plain"))
        baseline = project.pipenv("lock --backend pure-python")
        assert baseline.returncode == 0, baseline.stderr
        # Default constraints overwrite the dev pin, including its source.
        assert project.lockfile["develop"]["shared"]["index"] == "local"
        assert "shared is deprecated" not in baseline.stderr
        lock = Path(project.lockfile_path).read_bytes()

        page = wheel.parent / "index.html"
        page.write_text(
            '<meta name="pypi:project-status" content="archived">\n'
            + page.read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        monkeypatch.setenv("PIPENV_CACHE_DIR", str(tmp_path / "archived"))
        result = project.pipenv("lock --backend pure-python")
        assert result.returncode == 0, result.stderr
        assert result.stderr.count("shared is archived") == 1
        assert "shared is deprecated" not in result.stderr
        assert "archived" not in result.stdout
        assert Path(project.lockfile_path).read_bytes() == lock
