"""Build a single local artifact snapshot for every resolver in a case."""

import gzip
import hashlib
import os
import subprocess
import tarfile
from contextlib import contextmanager
from functools import partial
from html import escape
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from zipfile import ZipFile, ZipInfo

from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from tests.integration.package_fixtures import write_wheel


def digest(path):
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _wheel(
    path,
    name,
    version,
    *,
    requires=(),
    extras=(),
    requires_python=None,
    tag="py3-none-any",
    origin="local",
):
    wheel = write_wheel(path, name, version, requires=requires, extras=extras)
    with ZipFile(wheel) as archive:
        files = {key: archive.read(key) for key in archive.namelist()}
    wheel.unlink()
    wheel = path / wheel.name.replace("py3-none-any.whl", f"{tag}.whl")
    with ZipFile(wheel, "w") as archive:
        for key, data in files.items():
            if key.endswith(".py"):
                data = f"ORIGIN = {origin!r}\n".encode()
            elif key.endswith("/WHEEL"):
                data = data.replace(b"py3-none-any", tag.encode())
            elif key.endswith("/METADATA") and requires_python:
                data += f"Requires-Python: {requires_python}\n".encode()
            # ZipInfo removes wall-clock timestamps from fixture digests.
            archive.writestr(ZipInfo(key), data)
    return wheel


class Index:
    def __init__(self, root, name="local"):
        self.path = root / name
        self.path.mkdir(parents=True, exist_ok=True)
        self.url = self.path.as_uri()
        self.source = f'[[source]]\nname="{name}"\nurl="{self.url}"\nverify_ssl=true\n'
        self.name = name

    def _link(self, path, *, missing=False, requires_python=None, yanked=None):
        fragment = "" if missing else "#" + digest(path).replace(":", "=")
        attrs = ""
        if requires_python is not None:
            attrs += f' data-requires-python="{escape(requires_python)}"'
        if yanked is not None:
            attrs += f' data-yanked="{escape(yanked)}"'
        path.parent.mkdir(parents=True, exist_ok=True)
        with (path.parent / "index.html").open("a", encoding="utf-8") as page:
            page.write(f'<a href="{path.name}{fragment}"{attrs}>{path.name}</a>\n')
        return path

    def wheel(
        self,
        name,
        version,
        *,
        requires=(),
        extras=(),
        requires_python=None,
        yanked=None,
        tag="py3-none-any",
    ):
        # write_wheel always creates a py3-none-any wheel. Build in isolation
        # so a second platform variant cannot overwrite the first one.
        directory = self.path / canonicalize_name(name)
        directory.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=self.path) as tmp:
            wheel = _wheel(
                Path(tmp),
                name,
                version,
                requires=requires,
                extras=extras,
                requires_python=requires_python,
                tag=tag,
                origin=self.name,
            )
            path = wheel.replace(directory / wheel.name)
        return self._link(path, requires_python=requires_python, yanked=yanked)

    def missing(self, name, filename):
        return self._link(self.path / canonicalize_name(name) / filename, missing=True)

    def sdist(self, name, version):
        directory = self.path / canonicalize_name(name)
        directory.mkdir(exist_ok=True)
        stem = f"{name}-{version}"
        path = directory / f"{stem}.tar.gz"
        with TemporaryDirectory(dir=self.path) as tmp:
            src = project(Path(tmp), name, version)
            (src / "PKG-INFO").write_text(
                f"Metadata-Version: 2.2\nName: {name}\nVersion: {version}\n",
                encoding="utf-8",
            )
            with (
                gzip.GzipFile(path, mode="wb", mtime=0) as gz,
                tarfile.open(fileobj=gz, mode="w") as tar,
            ):
                for item in sorted(src.iterdir()):
                    info = tarfile.TarInfo(f"{stem}/{item.name}")
                    info.size = item.stat().st_size
                    with item.open("rb") as f:
                        tar.addfile(info, f)
        return self._link(path)


# No build isolation downloads. Editable wheels point at the real source tree.
_BACKEND = """
import shutil
from pathlib import Path
from zipfile import ZipFile

def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    wheel = next(Path(__file__).parent.glob("*.whl"))
    shutil.copyfile(wheel, Path(wheel_directory) / wheel.name)
    return wheel.name

def build_editable(wheel_directory, config_settings=None, metadata_directory=None):
    wheel = next(Path(__file__).parent.glob("*.whl"))
    with ZipFile(wheel) as src, ZipFile(Path(wheel_directory) / wheel.name, "w") as dest:
        for key in src.namelist():
            if key.endswith(".py"):
                dest.writestr(key[:-3] + ".pth", str(wheel.parent.resolve()) + "\\n")
            else:
                dest.writestr(key, src.read(key))
    return wheel.name
"""


def project(path, name, version="1.0"):
    path.mkdir(parents=True, exist_ok=True)
    (path / "pyproject.toml").write_text(
        '[build-system]\nrequires=[]\nbuild-backend="backend"\nbackend-path=["."]\n'
        f'[project]\nname="{name}"\nversion="{version}"\ndependencies=[]\n',
        encoding="utf-8",
    )
    (path / "backend.py").write_text(_BACKEND, encoding="utf-8")
    (path / (name.replace("-", "_") + ".py")).touch()
    _wheel(path, name, version)
    return path


def git_project(path, name, version="1.0", subdirectory="src"):
    project(path / subdirectory, name, version)
    env = os.environ.copy()
    for role in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{role}_NAME"] = "fixture"
        env[f"GIT_{role}_EMAIL"] = "fixture@example.org"
        env[f"GIT_{role}_DATE"] = "2000-01-01T00:00:00Z"

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "commit.gpgsign=false", *args], cwd=path, env=env, text=True
        ).strip()

    git("init", "-q", "-b", "main")
    git("add", "-f", ".")
    git("commit", "-qm", "fixture")
    return git("rev-parse", "HEAD")


@contextmanager
def serve(root):
    """Serve local indexes over loopback for cases that need real HTTP errors."""

    class QuietHandler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    handler = partial(QuietHandler, directory=str(root))
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()
