"""Run each resolver against an isolated project and keep only structured evidence."""

import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from threading import Thread

from tests.parity.contract import BACKENDS, Case, Outcome


def environment(root: Path) -> dict[str, str]:
    """Create the same isolated environment for lock and subsequent sync."""
    root = root.resolve()
    home = root / ".home"
    home.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(Path(__file__).with_name("probe.py"), home / "sitecustomize.py")
    env = {
        k: os.environ[k]
        for k in (
            "PATH",
            "SYSTEMROOT",
            "WINDIR",
            "PATHEXT",
            "COMSPEC",
            "TEMP",
            "TMP",
            "TMPDIR",
        )
        if k in os.environ
    }
    env.update(
        HOME=str(home),
        USERPROFILE=str(home),
        APPDATA=str(home),
        LOCALAPPDATA=str(home),
        XDG_CACHE_HOME=str(home / "cache"),
        PIPENV_CACHE_DIR=str(home / "pipenv-cache"),
        PIP_CONFIG_FILE=os.devnull,
        PIP_DISABLE_PIP_VERSION_CHECK="1",
        PIP_NO_INPUT="1",
        PIPENV_DONT_LOAD_ENV="1",
        PIPENV_IGNORE_VIRTUALENVS="1",
        PIPENV_VENV_IN_PROJECT="1",
        PIPENV_NOSPIN="1",
        PIPENV_YES="1",
        PIPENV_PIPFILE=str(root / "Pipfile"),
        PIPENV_DONT_USE_PYENV="1",
        PIPENV_DONT_USE_ASDF="1",
        PYTHONPATH=os.pathsep.join((str(home), str(Path(__file__).resolve().parents[2]))),
        PYTHONNOUSERSITE="1",
        PYTHONUTF8="1",
        VIRTUALENV_NO_PERIODIC_UPDATE="1",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_ALLOW_PROTOCOL="file",
        NO_PROXY="localhost,127.0.0.1,::1",
        HTTP_PROXY="http://127.0.0.1:1",
        HTTPS_PROXY="http://127.0.0.1:1",
        CI="1",
    )
    return env


def command(root, args, *, timeout=120, extra=None):
    """Drain both streams continuously, retaining only the last 64 KiB in memory."""
    output = bytearray()

    def drain(stream):
        for block in iter(lambda: stream.read(8192), b""):
            output.extend(block)
            del output[:-65536]

    with subprocess.Popen(
        args,
        cwd=root,
        env={**environment(root), **(extra or {})},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=os.name != "nt",
    ) as child:
        reader = Thread(target=drain, args=(child.stdout,), daemon=True)
        reader.start()
        try:
            child.wait(timeout=timeout)
        except BaseException:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(child.pid)],
                    check=False,
                    capture_output=True,
                )
            else:
                os.killpg(child.pid, signal.SIGKILL)
            child.kill()
            raise
        finally:
            reader.join(timeout=5)
        return child.returncode, output.decode("utf-8", "replace")


def _failure(code, output):
    if code == 0:
        return None
    if code != 1 or "Traceback (most recent call last)" in output:
        return "crash"
    if re.search(r"HTTP 404|no such file or directory.*\.(whl|tar\.gz)", output, re.I):
        return "artifact"
    if re.search(
        r"conflicting (constraints|dependencies)|conflict is caused by", output, re.I
    ):
        return "conflict"
    return "error"


def run(
    case: Case, backend: str, root: Path, *, implicit=False, in_process=False, timeout=120
):
    """Root is reused only for warm repeats of this case and backend."""
    if backend not in BACKENDS:
        raise ValueError("invalid backend")
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    lock = root / "Pipfile.lock"
    manifest = root / "Pipfile"
    if not manifest.exists() and case.previous is not None:
        lock.write_bytes(case.previous)
    manifest.write_text(case.manifest, encoding="utf-8")
    trace = root / ".dispatch"
    trace.unlink(missing_ok=True)
    args = [sys.executable, "-m", "pipenv", "lock", *case.args]
    if not implicit:
        args.extend(["--backend", backend])
    extra = {"PARITY_TRACE": str(trace)}
    if in_process:
        extra["PIPENV_RESOLVER_PARENT_PYTHON"] = "1"
    packages = ()
    try:
        code, output = command(root, args, timeout=timeout, extra=extra)
    except subprocess.TimeoutExpired:
        failure = "timeout"
    except OSError:
        failure = "crash"
    else:
        failure = _failure(code, output)
        if failure in ("artifact", "conflict"):
            packages = tuple(
                name
                for name in case.packages
                if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w])", output, re.I)
            )
    entries = trace.read_text().splitlines() if trace.exists() else []
    names = tuple(line.partition(" ")[2] for line in entries)
    mode = "parent" if in_process else "child"
    if failure not in ("timeout", "crash") and set(entries) != {f"{mode} {backend}"}:
        failure = "dispatch"
    return Outcome(
        backend,
        lock.read_bytes() if lock.exists() else None,
        failure,
        packages,
        names,
        str(root),
    )
