"""Exercise install policies against the local wheel index."""

import sys
from pathlib import Path

import pytest

from pipenv.exceptions import VirtualenvException
from pipenv.utils.ram_venv import _tmpfs_mount


@pytest.mark.sync
@pytest.mark.parametrize("ram", [False, True])
def test_deferred_sync(pipenv_instance_file_pypi, monkeypatch, ram):
    if ram:
        try:
            mount = _tmpfs_mount()
        except VirtualenvException:
            pytest.skip("Requires an executable Linux tmpfs")
    monkeypatch.setenv("PIPENV_VENV_IN_RAM", str(int(ram)))
    monkeypatch.setenv("PIPENV_IGNORE_VIRTUALENVS", "1")
    monkeypatch.delenv("PIPENV_COMPILE_BYTECODE", raising=False)
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    monkeypatch.delenv("PYTHONPYCACHEPREFIX", raising=False)
    with pipenv_instance_file_pypi() as p:
        p.pipfile_path.write_text(
            f'[[source]]\nname = "local"\nurl = "{p.index_url}"\nverify_ssl = false\n'
            '[packages]\nsix = "==1.12.0"\n[pipenv]\ncompile_bytecode = "deferred"\n'
        )
        result = p.pipenv(f'lock --python "{sys.executable}"')
        assert result.returncode == 0, result.stderr
        lock = Path(p.path) / "Pipfile.lock"
        before = lock.read_bytes()
        result = p.pipenv("sync")
        assert result.returncode == 0, result.stderr
        assert lock.read_bytes() == before
        venv = Path(p.pipenv("--venv").stdout.strip())
        if ram:
            assert venv.is_relative_to(mount)
            assert not (Path(p.path) / ".venv").exists()
        module = next(venv.rglob("site-packages/six.py"))
        cache = module.parent / "__pycache__"
        assert not list(cache.glob("six.*.pyc"))
        result = p.pipenv('run python -I -c "import six; print(six.__version__)"')
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "1.12.0"
        assert list(cache.glob("six.*.pyc"))
        if ram:
            # A project .env must not redirect cleanup to the disk environment.
            disk = Path(p.path) / ".venv"
            (disk / "bin").mkdir(parents=True)
            (disk / "bin/activate").touch()
            monkeypatch.setenv("PIPENV_DONT_LOAD_ENV", "0")
            (Path(p.path) / ".env").write_text("PIPENV_VENV_IN_RAM=0\n")
        assert p.pipenv("remove").returncode == 0
        if ram:
            assert (disk / "bin/activate").exists()
        assert not venv.exists()
