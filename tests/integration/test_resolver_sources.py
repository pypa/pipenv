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
