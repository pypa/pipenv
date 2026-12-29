"""Verify that benchmark setup and cleanup touch only the current trial."""

import os
import tomllib
from pathlib import Path

import pytest

from benchmarks.performance.sandbox import Sandbox


@pytest.fixture
def fixture(tmp_path):
    project = tmp_path / "fixture"
    project.mkdir()
    (project / "Pipfile").write_text(
        '[[source]]\nurl = "http://127.0.0.1:9999/simple/"\n'
        '[pipenv]\nresolver_backend = "pip"\n[packages]\nexample = "*"\n'
    )
    (project / "requirements.txt").write_text("example\n")
    (project / "Pipfile.lock").write_bytes(b'{"default":{}}\n')
    return project


@pytest.mark.parametrize("exception", [RuntimeError, KeyboardInterrupt])
def test_disposable_even_after_interrupt(tmp_path, fixture, monkeypatch, exception):
    developer = tmp_path / "developer"
    developer.mkdir()
    sentinel = developer / "pyvenv.cfg"
    sentinel.touch()
    for name in (
        "VIRTUAL_ENV",
        "PIPENV_ACTIVE",
        "PIP_INDEX_URL",
        "PIPENV_RESOLVER",
        "PYTHONPATH",
        "UV_INDEX_URL",
        "PATH",
    ):
        monkeypatch.setenv(name, str(developer))
    trial = tmp_path / "trial"
    with pytest.raises(exception), Sandbox(trial, fixture, "pure-python") as box:
        box.reset("import")
        assert all(str(developer) not in val for val in box.env.values())
        for key in (
            "HOME",
            "TMP",
            "TEMP",
            "TMPDIR",
            "XDG_CACHE_HOME",
            "XDG_CONFIG_HOME",
            "PIP_CACHE_DIR",
            "PIPENV_CACHE_DIR",
            "UV_CACHE_DIR",
            "VIRTUALENV_OVERRIDE_APP_DATA",
        ):
            assert Path(box.env[key]).is_relative_to(trial)
        assert box.env["PIP_CONFIG_FILE"] == os.devnull
        assert not box.venv.exists()
        assert not (box.project / "Pipfile.lock").exists()
        assert (box.project / "requirements.txt").read_text() == "example\n"
        data = tomllib.loads((box.project / "Pipfile").read_text())
        assert data["source"][0]["url"] == "http://127.0.0.1:9999/simple/"
        assert data["pipenv"]["resolver_backend"] == "pure-python"
        assert data["packages"] == {"example": "*"}
        raise exception
    assert not trial.exists()
    assert sentinel.exists()
    assert 'resolver_backend = "pip"' in (fixture / "Pipfile").read_text()


@pytest.mark.parametrize("kind", ["lock", "install"])
def test_cache_and_lock_reset(tmp_path, fixture, kind):
    with Sandbox(tmp_path / "trial", fixture, "uv") as box:
        with pytest.raises(ValueError, match="prime"):
            box.reset(kind + "-warm")
        box.reset(kind + "-cold")
        lock = box.project / "Pipfile.lock"
        lock.write_text("modified")
        box.venv.mkdir()
        marker = box.cache / "wheel"
        marker.touch()
        box.reset(kind + "-warm")
        assert marker.is_file()
        assert not box.venv.exists()
        if kind == "install":
            assert lock.read_bytes() == (fixture / "Pipfile.lock").read_bytes()
        else:
            assert not lock.exists()
        box.reset(kind + "-cold")
        assert not marker.exists()
    assert not box.root.exists()


def test_arms_and_seeds_are_independent(tmp_path, fixture):
    with (
        Sandbox(tmp_path / "a", fixture, "pip") as a,
        Sandbox(tmp_path / "b", fixture, "uv") as b,
    ):
        a.reset("install-cold")
        b.reset("install-cold")
        for key in ("HOME", "PIPENV_CACHE_DIR", "PIP_CACHE_DIR", "UV_CACHE_DIR"):
            assert a.env[key] != b.env[key]
        with pytest.raises(ValueError, match="save_environment"):
            a.reset("update-cold")
        a.venv.mkdir()
        seed = a.venv / "pyvenv.cfg"
        seed.write_text("seed")
        a.save_environment()
        marker = a.cache / "prime"
        marker.touch()
        for operation in ("add-package", "update-warm", "update-cold"):
            seed.write_text("dirty")
            (a.project / "Pipfile.lock").write_bytes(b"bad")
            a.reset(operation)
            assert seed.read_text() == "seed"
            assert (a.project / "Pipfile.lock").read_bytes() == (
                fixture / "Pipfile.lock"
            ).read_bytes()
            assert marker.exists() == (operation != "update-cold")
            assert not b.venv.exists()


def test_reject_existing_or_nested_root(tmp_path, fixture):
    with pytest.raises(FileExistsError):
        Sandbox(tmp_path, fixture, "uv")
    with pytest.raises(ValueError, match="outside"):
        Sandbox(fixture / "trial", fixture, "uv")


@pytest.mark.parametrize("name", ["venv", "project", "cache", "root"])
def test_refuse_external_target(tmp_path, fixture, name):
    box = Sandbox(tmp_path / "trial", fixture, "pip")
    box.reset("import")
    sentinel = fixture / "sentinel"
    sentinel.touch()
    path = getattr(box, name)
    if path.exists():
        path.rename(tmp_path / "original")
    try:
        path.symlink_to(fixture, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks unavailable")
    with pytest.raises(ValueError):
        box.reset("import")
    with pytest.raises(ValueError):
        box.cleanup()
    assert sentinel.exists()


def test_read_only_virtualenv_seed_cache(tmp_path, fixture):
    with Sandbox(tmp_path / "trial", fixture, "pip") as box:
        box.reset("install-cold")
        seed = Path(box.env["VIRTUALENV_OVERRIDE_APP_DATA"]) / "seed"
        seed.mkdir(parents=True)
        (seed / "INSTALLER").touch()
        seed.chmod(0o555)
        box.reset("install-cold")
        assert not seed.exists()
