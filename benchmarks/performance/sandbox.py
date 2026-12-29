"""Disposable project and tool state for a single benchmark arm."""

import os
import re
import shutil
import stat
import sys
from pathlib import Path

_OPERATIONS = {
    "import",
    "lock-cold",
    "lock-warm",
    "install-cold",
    "install-warm",
    "update-cold",
    "update-warm",
    "add-package",
}


def _remove_tree(path):
    # virtualenv keeps its seed images in read-only directories. Never change
    # permissions on individual files (which may be hard links) or follow links.
    for directory, _, _ in os.walk(path, followlinks=False):
        mode = os.stat(directory, follow_symlinks=False).st_mode
        if stat.S_ISDIR(mode) and not mode & stat.S_IWUSR:
            os.chmod(directory, mode | stat.S_IWUSR)
    shutil.rmtree(path)


class Sandbox:
    """Create a new, private trial directory. Never reuse a developer project.

    Supply a fixture directory with the original Pipfile and requirements for
    import, or a populated Pipfile and (except for lock) Pipfile.lock otherwise.
    Prime warm operations in this same sandbox. For updates and add-package,
    save_environment() after syncing, so every reset restores the same seed.
    """

    def __init__(self, root: Path, fixture: Path, backend: str, *, executable_dirs=()):
        if backend not in {"pip", "pure-python", "uv"}:
            raise ValueError("unknown backend")
        if not root.is_absolute() or not fixture.is_absolute():
            raise ValueError("absolute trial and fixture paths required")
        self.fixture = fixture.resolve(strict=True)
        self.root = root.parent.resolve(strict=True) / root.name
        if self.root.is_relative_to(self.fixture):
            raise ValueError("trial directory must be outside the fixture")
        self.backend = backend
        self.project = self.root / "project"
        self.venv = self.project / ".venv"
        self.cache = self.root / "cache"
        self._seed = self.root / "seed"
        self._home = self.root / "home"
        self._tmp = self.root / "tmp"
        self.env = self._environment(executable_dirs or [Path(sys.executable).parent])
        self.root.mkdir(mode=0o700)
        self._identity = self.root.stat()

    def _environment(self, executable_dirs):
        dirs = [Path(d) for d in executable_dirs]
        if not all(d.is_absolute() and d.is_dir() for d in dirs):
            raise ValueError("absolute executable directories required")
        # In particular, do not inherit active venv, index, proxy, backend,
        # user site or PYTHONPATH settings from the driver.
        env = {
            key: os.environ[key]
            for key in ("SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC")
            if key in os.environ
        }
        env.update(
            PATH=os.pathsep.join([*(str(d) for d in dirs), os.defpath]),
            HOME=str(self._home),
            USERPROFILE=str(self._home),
            APPDATA=str(self._home),
            LOCALAPPDATA=str(self._home),
            XDG_CACHE_HOME=str(self.cache),
            XDG_DATA_HOME=str(self._home / "data"),
            XDG_CONFIG_HOME=str(self._home / "config"),
            TMPDIR=str(self._tmp),
            TEMP=str(self._tmp),
            TMP=str(self._tmp),
            PIP_CACHE_DIR=str(self.cache / "pip"),
            PIP_CONFIG_FILE=os.devnull,
            PIP_DISABLE_PIP_VERSION_CHECK="1",
            PIP_NO_INPUT="1",
            PIPENV_CACHE_DIR=str(self.cache / "pipenv"),
            PIPENV_PIPFILE=str(self.project / "Pipfile"),
            PIPENV_VENV_IN_PROJECT="1",
            PIPENV_IGNORE_VIRTUALENVS="1",
            PIPENV_DONT_LOAD_ENV="1",
            PIPENV_DONT_USE_PYENV="1",
            PIPENV_DONT_USE_ASDF="1",
            PIPENV_YES="1",
            PIPENV_NOSPIN="1",
            PIPENV_VERBOSITY="-1",
            UV_CACHE_DIR=str(self.cache / "uv"),
            UV_PYTHON_DOWNLOADS="never",
            VIRTUALENV_OVERRIDE_APP_DATA=str(self.cache / "virtualenv"),
            VIRTUALENV_NO_PERIODIC_UPDATE="1",
            PYTHONNOUSERSITE="1",
            PYTHONUTF8="1",
            GIT_CONFIG_NOSYSTEM="1",
            GIT_TERMINAL_PROMPT="0",
        )
        return env

    def _validate(self):
        if self.root.resolve() != self.root or not os.path.samestat(
            self._identity, self.root.stat()
        ):
            raise ValueError("trial root was replaced")
        for target in (
            self.project,
            self.venv,
            self.cache,
            self._seed,
            self._home,
            self._tmp,
        ):
            if target.is_symlink() or target.resolve() != target:
                raise ValueError("unexpected symlink in trial path")

    def save_environment(self):
        """Save the synced venv for restoration at exactly its original path."""
        self._validate()
        if not (self.venv / "pyvenv.cfg").is_file():
            raise ValueError("missing synced environment")
        shutil.copytree(self.venv, self._seed, symlinks=True)

    def _manifest(self):
        content = (self.fixture / "Pipfile").read_text(encoding="utf-8")
        # Set pip explicitly as well, so a future default flip cannot change
        # the control. Preserve the fixture's replay endpoint and other tables.
        setting = f'resolver_backend = "{self.backend}"\n'
        section = re.search(r"(?m)^\[pipenv\][ \t]*$", content)
        if section is None:
            return content.rstrip() + "\n\n[pipenv]\n" + setting
        head, tail = content[: section.end()], content[section.end() :]
        block, separator, rest = tail.partition("\n[")
        block = re.sub(r"(?m)^[ \t]*resolver_backend[ \t]*=.*$", "", block)
        return head + "\n" + setting + block.lstrip("\n") + separator + rest

    def reset(self, operation: str):
        """Restore fixture inputs and only the requested caches and venv."""
        if operation not in _OPERATIONS:
            raise ValueError("unknown benchmark operation")
        self._validate()
        warm = operation.endswith("-warm") or operation == "add-package"
        restore = operation.startswith("update-") or operation == "add-package"
        if warm and not self.cache.is_dir():
            raise ValueError("warm operation requires a prime")
        if restore and not (self._seed / "pyvenv.cfg").is_file():
            raise ValueError("call save_environment() after syncing the fixture")
        for path in (self.project, self._home, self._tmp, self.cache):
            if path == self.cache and warm:
                continue
            if path.exists():
                _remove_tree(path)
            path.mkdir()
        (self.project / "Pipfile").write_text(self._manifest(), encoding="utf-8")
        if operation == "import":
            shutil.copyfile(
                self.fixture / "requirements.txt", self.project / "requirements.txt"
            )
        elif not operation.startswith("lock-"):
            shutil.copyfile(self.fixture / "Pipfile.lock", self.project / "Pipfile.lock")
        if restore:
            shutil.copytree(self._seed, self.venv, symlinks=True)

    def cleanup(self):
        if not self.root.exists() and not self.root.is_symlink():
            return
        self._validate()
        _remove_tree(self.root)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.cleanup()
