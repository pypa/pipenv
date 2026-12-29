"""Inspect controlled benchmark installs outside the timed command."""

import gzip
import hashlib
import io
import json
import os
import re
import subprocess
import tarfile
import zipfile
from pathlib import Path


def make_fixture(directory, source_only=False, fail=False):
    """Build a deterministic, dependency-free demo 1.0 Simple API fixture."""
    directory = Path(directory)
    page = directory / "simple" / "demo"
    artifacts = directory / "packages"
    page.mkdir(parents=True)
    artifacts.mkdir()
    metadata = b"Metadata-Version: 2.2\nName: demo\nVersion: 1.0\n"
    wheel = "demo-1.0-py3-none-any.whl"
    contents = {
        "demo.py": b"",
        "demo-1.0.dist-info/METADATA": metadata,
        "demo-1.0.dist-info/WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        "demo-1.0.dist-info/RECORD": b"",
    }
    if source_only:
        artifact = artifacts / "demo-1.0.tar.gz"
        files = {
            "PKG-INFO": metadata,
            "pyproject.toml": b'[build-system]\nrequires=[]\nbuild-backend="backend"\nbackend-path=["."]\n'
            b'[project]\nname="demo"\nversion="1.0"\n',
            **contents,
            "backend.py": b"""
from pathlib import Path
import shutil
from zipfile import ZipFile, ZipInfo

def prepare_metadata_for_build_wheel(metadata_directory, config_settings=None):
    path = Path(metadata_directory) / "demo-1.0.dist-info"
    path.mkdir()
    shutil.copy("PKG-INFO",path / "METADATA")
    return path.name

def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    name = "demo-1.0-py3-none-any.whl"
    with ZipFile(Path(wheel_directory)/name, "w") as archive:
        for file in ("demo.py","demo-1.0.dist-info/METADATA","demo-1.0.dist-info/WHEEL","demo-1.0.dist-info/RECORD"):
            archive.writestr(ZipInfo(file),Path(file).read_bytes())
    return name
""",
        }
        if fail:
            files["backend.py"] += (
                b"\ndef build_wheel(*args, **kwargs): raise RuntimeError('fixture failure')\n"
            )
        with (
            gzip.GzipFile(filename=str(artifact), mode="wb", mtime=0) as gz,
            tarfile.open(mode="w", fileobj=gz) as archive,
        ):
            for filename, data in files.items():
                entry = tarfile.TarInfo("demo-1.0/" + filename)
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
    else:
        artifact = artifacts / wheel
        with zipfile.ZipFile(artifact, "w") as archive:
            for filename, data in contents.items():
                archive.writestr(zipfile.ZipInfo(filename), data)
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    (page / "index.html").write_text(
        f'<a href="../../packages/{artifact.name}#sha256={digest}">{artifact.name}</a>\n',
        encoding="utf-8",
    )
    return directory


def diagnostic_env(directory):
    """Give just one untimed invocation a private pip report and log."""
    directory = Path(directory)
    directory.mkdir(mode=0o700)
    return {
        "PIP_LOG": str(directory / "pip.log"),
        "PIP_REPORT": str(directory / "report.json"),
    }


def _name(value):
    return re.sub(r"[-_.]+", "-", value).lower()


def inventory(box):
    """Inspect only the disposable venv. Don't let diagnostic pip flags leak."""
    python = box.venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        return {"packages": {}, "check_ok": False}
    env = {k: v for k, v in box.env.items() if k not in ("PIP_REPORT", "PIP_LOG")}

    def run(*args):
        return subprocess.run(
            [str(python), "-I", *args],
            check=False,
            env=env,
            cwd=box.project,
            capture_output=True,
            text=True,
            timeout=60,
        )

    result = run(
        "-c",
        "import importlib.metadata as m, json; print(json.dumps([(d.name,d.version) for d in m.distributions()]))",
    )
    if result.returncode:
        return {"packages": {}, "check_ok": False}
    rows = json.loads(result.stdout)
    packages = {_name(name): version for name, version in rows}
    return {
        "packages": packages,
        "check_ok": len(rows) == len(packages)
        and run("-m", "pip", "check").returncode == 0,
    }


def _log_evidence(log):
    """Keep structured pip messages only. Missing log evidence stays unknown."""
    from datetime import datetime

    builds = []
    cached = {}
    started = {}
    for line in log.splitlines():
        stamp, _, text = line.partition(" ")
        message = text.strip()
        if match := re.fullmatch(
            r"Building wheel for ([\w.-]+) \([^)]+\): (started|finished with status '[a-z]+')",
            message,
        ):
            name, state = match.groups()
            name = _name(name)
            when = datetime.fromisoformat(stamp)
            if state == "started":
                started[name] = when
            else:
                begin = started.pop(name, None)
                builds.append(
                    {
                        "name": name,
                        "status": "ok" if state.endswith("'done'") else "error",
                        "duration_s": (when - begin).total_seconds()
                        if begin and when >= begin
                        else None,
                    }
                )
        elif match := re.fullmatch(
            r"Created wheel for ([\w.-]+): filename=([\w.+!-]+\.whl) size=\d+ sha256=([0-9a-f]{64})",
            message,
        ):
            name, wheel, digest = match.groups()
            if builds and builds[-1]["name"] == _name(name):
                builds[-1].update(wheel=wheel, digest=digest)
        elif match := re.match(
            r"Using cached ([\w.+!-]+\.(?:whl|tar\.gz|zip))(?: |$)", message
        ):
            file = match[1]
            cached[_name(file.split("-")[0])] = file
    builds.extend(
        {"name": name, "status": "incomplete", "duration_s": None} for name in started
    )
    return builds, cached


def collect(box, directory, requests):
    """Join one pip install report to the corresponding slice of replay events."""
    from urllib.parse import unquote, urlsplit

    observed = inventory(box)
    directory = Path(directory)
    log = directory / "pip.log"
    report = directory / "report.json"
    log_text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
    builds, cached = _log_evidence(log_text)
    try:
        data = json.loads(report.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        data = {}
    artifacts = []
    complete = (
        observed["check_ok"]
        and bool(log_text)
        and data.get("version") == "1"
        and bool(data.get("install"))
    )
    for record in data.get("install", []):
        download = record["download_info"]
        filename = Path(unquote(urlsplit(download["url"]).path)).name
        if not re.fullmatch(r"[\w.+!-]+\.(?:whl|tar\.gz|zip)", filename):
            filename = None
        digest = download.get("archive_info", {}).get("hashes", {}).get("sha256")
        name = _name(record["metadata"]["name"])
        version = record["metadata"]["version"]
        if not re.fullmatch("[0-9a-f]{64}", digest or ""):
            digest = None
        events = [
            r
            for r in requests
            if digest and r["digest"] == digest and r["kind"] == "artifact"
        ]
        matches = [b for b in builds if b["name"] == name]
        wheel = filename if filename and filename.endswith(".whl") else cached.get(name)
        if matches:
            wheel = matches[-1].get("wheel")
        present = observed["packages"].get(name) == version
        if not (filename and digest and present and wheel and wheel.endswith(".whl")):
            complete = False
        artifacts.append(
            {
                "name": name,
                "version": version,
                "filename": filename,
                "digest": digest,
                "tags": wheel[:-4].rsplit("-", 3)[-3:]
                if wheel and wheel.endswith(".whl")
                else None,
                "cached": True if name in cached else False if events else None,
                "request_ids": [r["id"] for r in events],
                "installed": present,
                "build_count": len(matches) if log_text else None,
            }
        )
    complete = complete and all(
        b["status"] == "ok" and b["duration_s"] is not None for b in builds
    )
    return {
        "inventory": observed,
        "artifacts": artifacts,
        "builds": builds,
        "requests": list(requests),
        "complete": complete,
    }
