"""Controlled performance workloads. Private fixtures never enter CI artifacts."""

import hashlib
import json
import secrets
import shutil
import subprocess
import sys
import tempfile
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from . import observe, replay
from .sandbox import Sandbox


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _bin(arm):
    return Path(arm) / ".venv" / "bin"


def _arm_digest(arm):
    arm = Path(arm)
    digest = hashlib.sha256()
    extra = {"pyproject.toml", "setup.cfg", "tox.ini", "setup.py"}
    for path in sorted(arm.rglob("*")):
        if not path.is_file():
            continue
        if any(part in {".venv", "vendor", "patched", ".git"} for part in path.parts):
            continue
        if (
            path.suffix != ".py"
            and path.name not in extra
            and path.relative_to(arm)
            not in {
                Path("benchmarks/Pipfile"),
                Path("benchmarks/requirements.txt"),
                Path(".github/workflows/ci.yaml"),
            }
        ):
            continue
        digest.update(str(path.relative_to(arm)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _manifest(args):
    return json.loads(args.manifest.read_text(encoding="utf-8"))


def _fixture_record(path):
    if any(item.is_symlink() for item in path.rglob("*")):
        raise ValueError("fixture symlink")
    return {
        "path": str(path),
        "files": {
            str(p.relative_to(path)): _sha(p) for p in path.rglob("*") if p.is_file()
        },
    }


def _capture(args):
    """Freeze a public reference snapshot and three disposable fixture seeds."""
    if args.output_manifest.exists():
        raise FileExistsError(args.output_manifest)
    root = args.root
    arm = Path(__file__).resolve().parents[2]
    if not (_bin(arm) / "python").is_file():
        raise ValueError("install an editable Python environment in the control arm")
    snapshot = root / "snapshots" / "reference"
    if snapshot.exists():
        raise FileExistsError(snapshot)
    fixture = root / "fixtures" / "reference"
    fixture.mkdir(parents=True)
    shutil.copyfile(arm / "benchmarks" / "requirements.txt", fixture / "requirements.txt")
    source = (arm / "benchmarks" / "Pipfile").read_text(encoding="utf-8")
    captured = []
    with replay.capture(snapshot) as index:
        (fixture / "Pipfile").write_text(
            source.replace("https://pypi.org/simple", index.url).replace(
                "verify_ssl = true", "verify_ssl = false"
            ),
            encoding="utf-8",
        )
        for backend in ("pure-python", "uv", "pip"):
            trial = root / "capture" / backend
            trial.parent.mkdir(exist_ok=True)
            with Sandbox(
                trial,
                fixture,
                backend,
                executable_dirs=(_bin(arm), Path(shutil.which("uv")).parent),
            ) as box:
                box.reset("import")
                box.env["PIP_INDEX_URL"] = index.url
                result = args.run_trial(
                    [
                        str(_bin(arm) / "python"),
                        "-m",
                        "pipenv",
                        "install",
                        "-r",
                        "requirements.txt",
                    ],
                    cwd=box.project,
                    env=box.env,
                )
                if result["returncode"] or result["timed_out"]:
                    raise RuntimeError(f"{backend} capture failed")
                if not (fixture / "Pipfile.lock").exists():
                    shutil.copyfile(
                        box.project / "Pipfile.lock", fixture / "Pipfile.lock"
                    )
                    populated = root / "fixtures" / "populated"
                    populated.mkdir(parents=True)
                    shutil.copyfile(box.project / "Pipfile", populated / "Pipfile")
                    shutil.copyfile(
                        box.project / "Pipfile.lock", populated / "Pipfile.lock"
                    )
                seed = root / "fixtures" / ("seed-" + backend)
                seed.mkdir(parents=True)
                shutil.copyfile(box.project / "Pipfile", seed / "Pipfile")
                shutil.copyfile(box.project / "Pipfile.lock", seed / "Pipfile.lock")
                captured.append(
                    {
                        "backend": backend,
                        "requests": len(index.requests),
                        "installed": len(observe.inventory(box)["packages"]),
                    }
                )
    for kind, source_only in (("small", False), ("source", True)):
        local = root / "fixtures" / kind
        observe.make_fixture(local / "index", source_only=source_only)
        (local / "Pipfile").write_text(
            source.replace("https://pypi.org/simple", index.url).replace(
                "verify_ssl = true", "verify_ssl = false"
            ),
            encoding="utf-8",
        )
        (local / "requirements.txt").write_text("demo==1.0\n", encoding="utf-8")
    data = {
        "version": 1,
        "control": str(arm),
        "control_sha": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=arm, text=True
        ).strip(),
        "python": sys.version.split()[0],
        "uv": subprocess.check_output(["uv", "--version"], text=True).strip(),
        "arms": {str(arm): _arm_digest(arm)},
        "snapshot": {"path": str(snapshot), "digest": replay.snapshot_digest(snapshot)},
        "fixtures": {
            name: _fixture_record(root / "fixtures" / name)
            for name in (
                "reference",
                "populated",
                "small",
                "source",
                "seed-pure-python",
                "seed-uv",
                "seed-pip",
            )
        },
        "capture": captured,
    }
    args.output_manifest.write_text(
        json.dumps(data, sort_keys=True, indent=2), encoding="utf-8"
    )
    return {"manifest": str(args.output_manifest), "capture": captured}


def verify(args):
    """Reject a changed snapshot, fixture, or installed arm before timing."""
    data = _manifest(args)
    if data.get("version") != 1:
        raise ValueError("unsupported run manifest")
    if not args.manifest.is_relative_to(args.root):
        raise ValueError("manifest outside private root")
    for fixture in data["fixtures"].values():
        fixture_path = Path(fixture["path"])
        if not fixture_path.is_relative_to(args.root):
            raise ValueError("fixture outside private root")
        if set(_fixture_record(fixture_path)["files"]) != set(fixture["files"]):
            raise ValueError("fixture file set changed")
        for name, digest in fixture["files"].items():
            if _sha(fixture_path / name) != digest:
                raise ValueError("fixture changed")
    if not Path(data["snapshot"]["path"]).is_relative_to(args.root):
        raise ValueError("snapshot outside private root")
    if replay.snapshot_digest(data["snapshot"]["path"]) != data["snapshot"]["digest"]:
        raise ValueError("snapshot changed")
    for arm in (
        getattr(args, "base", None),
        getattr(args, "candidate", None),
        getattr(args, "arm", None),
    ):
        if arm is None:
            continue
        arm = arm.resolve(strict=True)
        recorded = data["arms"].get(str(arm))
        if recorded is None or recorded != _arm_digest(arm):
            raise ValueError("arm changed or not registered")
        if not (_bin(arm) / "python").is_file():
            raise ValueError("arm Python missing")
        imported = subprocess.check_output(
            [
                str(_bin(arm) / "python"),
                "-I",
                "-c",
                "import pipenv; print(pipenv.__file__)",
            ],
            cwd=arm,
            text=True,
        ).strip()
        if not Path(imported).is_relative_to(arm):
            raise ValueError("arm Python imports another checkout")
    return data


@contextmanager
def session(args):
    data = verify(args)
    if getattr(args, "mode", "replay") == "live":
        with tempfile.TemporaryDirectory(
            dir=args.root, prefix="live-inputs-"
        ) as directory:
            args.live_fixtures = _live_fixtures(data, Path(directory))
            args.index = None
            try:
                yield
            finally:
                args.live_fixtures = None
    else:
        with replay.replay(data["snapshot"]["path"], data["snapshot"]["digest"]) as index:
            args.index = index
            yield


def _live_fixtures(data, directory):
    """Derive public-index inputs from the verified replay fixture for live trials."""
    from pipenv.utils.pipfile import Pipfile

    snapshot = json.loads(
        (Path(data["snapshot"]["path"]) / "index.json").read_text(encoding="utf-8")
    )
    if snapshot["origin"] != "https://pypi.org":
        raise ValueError("live comparison requires the public reference capture")
    old = snapshot["url"]
    new = "https://pypi.org/simple"
    live = {}
    for name in ("reference", "populated", "seed-pure-python", "seed-uv", "seed-pip"):
        source = Path(data["fixtures"][name]["path"])
        target = directory / name
        target.mkdir()
        for filename in data["fixtures"][name]["files"]:
            content = (source / filename).read_bytes().replace(old.encode(), new.encode())
            if filename == "Pipfile":
                content = content.replace(b"verify_ssl = false", b"verify_ssl = true")
            elif filename == "Pipfile.lock":
                content = content.replace(b'"verify_ssl": false', b'"verify_ssl": true')
            (target / filename).write_bytes(content)
        lock_path = target / "Pipfile.lock"
        if lock_path.is_file():
            lock = json.loads(lock_path.read_text(encoding="utf-8"))
            project = SimpleNamespace(
                s=SimpleNamespace(PIPENV_PIPFILE=str(target / "Pipfile"))
            )
            lock["_meta"]["hash"]["sha256"] = Pipfile(project).calculate_hash()
            lock_path.write_text(json.dumps(lock, sort_keys=True), encoding="utf-8")
        live[name] = target
    return live


def _command(operation):
    return {
        "import": ["install", "-r", "requirements.txt"],
        "lock-cold": ["lock"],
        "lock-warm": ["lock"],
        "install-cold": ["sync"],
        "install-warm": ["sync"],
        "update-cold": ["update"],
        "update-warm": ["update"],
        "add-package": ["install", "goodconf"],
    }[operation]


def measure(args, arm, backend, operation, *, fixture_override=None):
    """Run one arm from a fresh sandbox. Validation stays outside the timer."""
    data = verify(args)
    arm = Path(arm).resolve(strict=True)
    if data["arms"].get(str(arm)) != _arm_digest(arm):
        raise ValueError("arm is not frozen")
    if operation == "import":
        fixture_name = "reference"
    elif operation.startswith("update-") or operation == "add-package":
        fixture_name = "seed-" + backend
    else:
        fixture_name = "populated"
    fixture = Path(data["fixtures"][fixture_name]["path"])
    if getattr(args, "live_fixtures", None) is not None:
        fixture = args.live_fixtures[fixture_name]
    if fixture_override is not None:
        fixture = Path(fixture_override).resolve(strict=True)
        if not fixture.is_relative_to(args.root):
            raise ValueError("fixture override outside private root")
    trial = Path(tempfile.mkdtemp(dir=args.root, prefix="trial-"))
    trial.rmdir()
    result = {}
    try:
        misses_before = args.index.misses if getattr(args, "index", None) else None
        with Sandbox(
            trial,
            fixture,
            backend,
            executable_dirs=(_bin(arm), Path(shutil.which("uv")).parent),
        ) as box:
            if getattr(args, "index", None) is not None:
                box.env["PIP_INDEX_URL"] = args.index.url
            if operation in {"update-cold", "update-warm", "add-package"}:
                box.reset("install-cold")
                primed = args.run_trial(
                    [str(_bin(arm) / "python"), "-m", "pipenv", "sync"],
                    cwd=box.project,
                    env=box.env,
                )
                if primed["returncode"]:
                    raise RuntimeError("environment prime failed")
                box.save_environment()
                if operation == "update-warm":
                    box.reset("update-cold")
                    warmed = args.run_trial(
                        [str(_bin(arm) / "python"), "-m", "pipenv", "update"],
                        cwd=box.project,
                        env=box.env,
                    )
                    if warmed["returncode"]:
                        raise RuntimeError("update cache prime failed")
            elif operation.endswith("-warm"):
                box.reset(operation.replace("-warm", "-cold"))
                primed = args.run_trial(
                    [str(_bin(arm) / "python"), "-m", "pipenv", *_command(operation)],
                    cwd=box.project,
                    env=box.env,
                )
                if primed["returncode"]:
                    raise RuntimeError("cache prime failed")
            box.reset(operation)
            lock_path = box.project / "Pipfile.lock"
            lock_before = _sha(lock_path) if lock_path.is_file() else None
            result = args.run_trial(
                [str(_bin(arm) / "python"), "-m", "pipenv", *_command(operation)],
                cwd=box.project,
                env=box.env,
            )
            observed = observe.inventory(box)
            lock_after = _sha(lock_path) if lock_path.is_file() else None
            misses_after = args.index.misses if getattr(args, "index", None) else None
            result["replay_misses"] = (
                misses_after - misses_before if misses_after is not None else None
            )
            result["lock_before"] = lock_before
            result["lock_after"] = lock_after
            reason = None
            if result["timed_out"] or result["returncode"]:
                reason = "failed"
            elif not observed["check_ok"]:
                reason = "dependency check failed"
            elif result["replay_misses"]:
                reason = "replay miss"
            elif operation.startswith("install-") and lock_before != lock_after:
                reason = "sync changed lock"
            result["valid"] = reason is None
            result["reason"] = reason
            result["identity"] = hashlib.sha256(
                json.dumps(observed["packages"], sort_keys=True).encode()
            ).hexdigest()
            result["observed_backend"] = (
                None if operation.startswith("install-") else backend
            )
            if getattr(args, "output", None):
                path = Path(args.output) / (trial.name + ".json")
                path.write_text(
                    json.dumps(
                        {
                            "backend": backend,
                            "operation": operation,
                            "result": {
                                k: v
                                for k, v in result.items()
                                if k not in ("stdout", "stderr")
                            },
                        },
                        sort_keys=True,
                    )
                )
    finally:
        if trial.exists():
            shutil.rmtree(trial)
    return result


def execute(args):
    if args.command == "capture":
        return _capture(args)
    with session(args):
        if args.command == "smoke":
            arm = args.arm or Path(_manifest(args)["control"])
            results = {}
            for backend in ("pure-python", "uv", "pip"):
                result = measure(args, arm, backend, "import")
                results[backend] = {
                    key: result[key]
                    for key in ("valid", "elapsed_s", "identity", "observed_backend")
                }
                if not result["valid"]:
                    raise RuntimeError(f"{backend} smoke failed")
            return {"smoke": results}
        if args.command == "compare":
            if args.experiments == "A,B":
                return _compare_locks(args)
            if args.experiments == "C":
                return _compare_builds(args)
            return _compare_transfers(args)
        if args.command == "profile":
            return _profile(args)
        raise RuntimeError("experiment integration pending")


def _compare_locks(args):
    """Run the common-lock control and preserve one lock per backend."""
    data = verify(args)
    arm = Path(data["control"])
    output = args.root / "ab"
    output.mkdir(exist_ok=True)
    digest_file = output / "manifest.sha256"
    manifest_digest = _sha(args.manifest)
    if digest_file.exists():
        if digest_file.read_text().strip() != manifest_digest:
            raise ValueError("A/B evidence refers to another manifest")
    elif any(output.iterdir()):
        raise ValueError("A/B evidence lacks a manifest digest")
    else:
        digest_file.write_text(manifest_digest + "\n")
    if (output / "locks.json").exists():
        raise FileExistsError(output / "locks.json")
    a_path = output / "A.json"
    rows = json.loads(a_path.read_text()) if a_path.exists() else []
    if rows and (
        len(rows) % 2
        or not all(row["valid"] for row in rows)
        or len({row["lock_before"] for row in rows}) != 1
        or len({row["identity"] for row in rows}) != 1
    ):
        raise RuntimeError("incomplete common-lock evidence; inspect ab/A.json")
    for pair in range(len(rows) // 2, args.pairs):
        order = ("pure-python", "uv") if pair % 2 == 0 else ("uv", "pure-python")
        current = []
        for backend in order:
            result = measure(args, arm, backend, "install-cold")
            row = {
                "pair": pair,
                "backend": backend,
                "valid": result["valid"],
                "reason": result["reason"],
                "elapsed_s": result["elapsed_s"],
                "identity": result["identity"],
                "lock_before": result["lock_before"],
                "lock_after": result["lock_after"],
                "replay_misses": result["replay_misses"],
            }
            current.append(row)
            rows.append(row)
        if current[0]["identity"] != current[1]["identity"]:
            for row in current:
                row.update(valid=False, reason="inventory mismatch")
        a_path.write_text(json.dumps(rows, sort_keys=True))
        if not all(row["valid"] for row in current):
            raise RuntimeError("common-lock contrast failed; inspect ab/A.json")
    locks = {}
    fixture = Path(data["fixtures"]["populated"]["path"])
    for backend in ("pure-python", "uv", "pip"):
        target = output / (backend + ".lock")
        if not target.exists():
            for attempt in range(3):
                trial = output / ("lock-" + backend)
                with Sandbox(
                    trial,
                    fixture,
                    backend,
                    executable_dirs=(_bin(arm), Path(shutil.which("uv")).parent),
                ) as box:
                    box.env["PIP_INDEX_URL"] = args.index.url
                    box.reset("lock-cold")
                    misses = args.index.misses
                    result = args.run_trial(
                        [str(_bin(arm) / "python"), "-m", "pipenv", "lock"],
                        cwd=box.project,
                        env=box.env,
                    )
                    if not result["returncode"] and args.index.misses == misses:
                        shutil.copyfile(box.project / "Pipfile.lock", target)
                        break
                if attempt == 2:
                    raise RuntimeError(f"{backend} lock failed three times")
        locks[backend] = {
            "path": str(target),
            "sha256": _sha(target),
            "contents": json.loads(target.read_text(encoding="utf-8")),
        }
    lock_manifest = {
        "manifest": _sha(args.manifest),
        "locks": {
            backend: {key: value for key, value in record.items() if key != "contents"}
            for backend, record in locks.items()
        },
    }
    (output / "locks.json").write_text(json.dumps(lock_manifest, sort_keys=True))
    from .report import lock_summary

    lock_comparison = {
        backend: lock_summary(record["contents"]) for backend, record in locks.items()
    }
    (output / "lock-comparison.json").write_text(
        json.dumps(lock_comparison, sort_keys=True)
    )
    b_rows = []
    for left, right in (("pure-python", "uv"), ("pip", "uv")):
        fixtures = {}
        for locked in (left, right):
            custom = output / f"fixture-{left}-{locked}"
            custom.mkdir()
            shutil.copyfile(fixture / "Pipfile", custom / "Pipfile")
            shutil.copyfile(locks[locked]["path"], custom / "Pipfile.lock")
            fixtures[locked] = custom
        for pair in range(args.pairs):
            order = (left, right) if pair % 2 == 0 else (right, left)
            current = []
            for locked in order:
                result = measure(
                    args,
                    arm,
                    "pip",
                    "install-cold",
                    fixture_override=fixtures[locked],
                )
                row = {
                    "contrast": f"{left}-vs-{right}",
                    "pair": pair,
                    "lock_backend": locked,
                    "configured_backend": "pip",
                    "valid": result["valid"],
                    "reason": result["reason"],
                    "elapsed_s": result["elapsed_s"],
                    "identity": result["identity"],
                    "lock_before": result["lock_before"],
                    "lock_after": result["lock_after"],
                    "replay_misses": result["replay_misses"],
                }
                current.append(row)
                b_rows.append(row)
            if current[0]["identity"] != current[1]["identity"]:
                for row in current:
                    row.update(valid=False, reason="inventory mismatch")
            (output / "B.json").write_text(json.dumps(b_rows, sort_keys=True))
            if not all(row["valid"] for row in current):
                break
    return {"A": "ab/A.json", "B": "ab/B.json", "locks": "ab/locks.json"}


def _validated_locks(args):
    """Bind diagnostic lock inputs to the frozen fixture and run manifest."""
    path = args.locks.resolve(strict=True)
    if not path.is_relative_to(args.root):
        raise ValueError("lock manifest outside private root")
    data = json.loads(path.read_text(encoding="utf-8"))
    if data["manifest"] != _sha(args.manifest):
        raise ValueError("lock manifest refers to another capture")
    if set(data["locks"]) != {"pure-python", "uv", "pip"}:
        raise ValueError("incomplete lock manifest")
    for record in data["locks"].values():
        lock = Path(record["path"]).resolve(strict=True)
        if not lock.is_relative_to(args.root) or _sha(lock) != record["sha256"]:
            raise ValueError("lock changed")
    return data


def _compare_builds(args):
    """Observe source builds with each fixed lock, outside timing populations."""
    data = verify(args)
    locks = _validated_locks(args)["locks"]
    arm = Path(data["control"])
    source = Path(data["fixtures"]["populated"]["path"]) / "Pipfile"
    output = args.root / "c"
    output.mkdir(exist_ok=True)
    rows = []
    for backend, record in locks.items():
        fixture = output / ("fixture-" + backend)
        fixture.mkdir(exist_ok=True)
        shutil.copyfile(source, fixture / "Pipfile")
        shutil.copyfile(record["path"], fixture / "Pipfile.lock")
        for pair in range(args.pairs):
            trial = output / f"trial-{backend}-{pair}"
            with Sandbox(
                trial,
                fixture,
                "pip",
                executable_dirs=(_bin(arm), Path(shutil.which("uv")).parent),
            ) as box:
                box.env["PIP_INDEX_URL"] = args.index.url
                for state in ("cold", "warm"):
                    box.reset("install-" + state)
                    before = _sha(box.project / "Pipfile.lock")
                    logdir = output / f"diagnostics-{backend}-{pair}-{state}"
                    env = {**box.env, **observe.diagnostic_env(logdir)}
                    offset = len(args.index.requests)
                    misses = args.index.misses
                    result = args.run_trial(
                        [str(_bin(arm) / "python"), "-m", "pipenv", "sync"],
                        cwd=box.project,
                        env=env,
                    )
                    evidence = observe.collect(box, logdir, args.index.requests[offset:])
                    row = {
                        "lock_backend": backend,
                        "pair": pair,
                        "state": state,
                        "diagnostic": True,
                        "returncode": result["returncode"],
                        "elapsed_s": result["elapsed_s"],
                        "child_user_s": result["child_user_s"],
                        "replay_misses": args.index.misses - misses,
                        "lock_unchanged": before == _sha(box.project / "Pipfile.lock"),
                        "evidence": evidence,
                    }
                    row["valid"] = (
                        row["returncode"] == 0
                        and not row["replay_misses"]
                        and row["lock_unchanged"]
                        and evidence["complete"]
                    )
                    rows.append(row)
                    (output / "samples.json").write_text(json.dumps(rows, sort_keys=True))
    return {"C": "c/samples.json", "samples": len(rows)}


def _request_totals(requests, events):
    spans = {
        phase: [
            (event["start_ns"], event["end_ns"])
            for event in events
            if event["phase"] == phase
        ]
        for phase in ("prefetch", "pip")
    }
    totals = defaultdict(lambda: {"count": 0, "bytes": 0})
    artifacts = defaultdict(lambda: defaultdict(lambda: {"count": 0, "bytes": 0}))
    for request in requests:
        instant = request["time_ns"]
        phase = next(
            (
                phase
                for phase in ("prefetch", "pip")
                if any(start <= instant <= end for start, end in spans[phase])
            ),
            "other",
        )
        bucket = totals[(phase, request["kind"])]
        bucket["count"] += 1
        bucket["bytes"] += request["bytes"]
        if request["kind"] == "artifact" and request["digest"]:
            item = artifacts[request["digest"]][phase]
            item["count"] += 1
            item["bytes"] += request["bytes"]
    return {
        "totals": {f"{phase}:{kind}": value for (phase, kind), value in totals.items()},
        "artifacts": {digest: dict(phases) for digest, phases in artifacts.items()},
    }


def _compare_transfers(args):
    """Vary only parsed-manifest coverage with one fixed lock and empty pip cache."""
    from pipenv.resolver.manifest_cache import ParsedManifestCache
    from pipenv.utils.benchmark_events import read_events

    data = verify(args)
    locks = _validated_locks(args)["locks"]
    arm = Path(args.arm or data["control"])
    output = args.root / (f"d-{arm.name}" if args.arm else "d")
    output.mkdir(exist_ok=True)
    fixture = output / "fixture"
    fixture.mkdir(exist_ok=True)
    shutil.copyfile(
        Path(data["fixtures"]["populated"]["path"]) / "Pipfile", fixture / "Pipfile"
    )
    shutil.copyfile(locks["pure-python"]["path"], fixture / "Pipfile.lock")
    lock = json.loads((fixture / "Pipfile.lock").read_text(encoding="utf-8"))
    locked_names = set(lock["default"])
    seed = output / "seed"

    def prime_seed():
        with Sandbox(
            output / "prime",
            fixture,
            "pure-python",
            executable_dirs=(_bin(arm), Path(shutil.which("uv")).parent),
        ) as box:
            box.reset("lock-cold")
            box.env["PIP_INDEX_URL"] = args.index.url
            misses = args.index.misses
            result = args.run_trial(
                [str(_bin(arm) / "python"), "-m", "pipenv", "lock"],
                cwd=box.project,
                env=box.env,
            )
            if result["returncode"] or args.index.misses != misses:
                raise RuntimeError("cannot prime parsed manifests")
            if seed.exists():
                shutil.rmtree(seed)
            shutil.copytree(box.cache / "pipenv" / "pipenv-manifests", seed)
            installed = args.run_trial(
                [str(_bin(arm) / "python"), "-m", "pipenv", "sync"],
                cwd=box.project,
                env=box.env,
            )
            inventory = observe.inventory(box)
            if (
                installed["returncode"]
                or not inventory["check_ok"]
                or args.index.misses != misses
            ):
                raise RuntimeError("cannot identify eligible installed targets")
            return sorted(locked_names & set(inventory["packages"]))

    targets = prime_seed()
    cache = ParsedManifestCache(seed)
    coverage = {name: cache.get(args.index.url, name) is not None for name in targets}
    (output / "coverage.json").write_text(json.dumps(coverage, sort_keys=True))
    if not all(coverage.values()):
        raise RuntimeError("incomplete parsed-manifest coverage; inspect d/coverage.json")
    absent = "celery" if "celery" in targets else targets[len(targets) // 2]
    rows = []
    for pair in range(args.pairs):
        cache = ParsedManifestCache(seed)
        if not all(cache.get(args.index.url, name) is not None for name in targets):
            if prime_seed() != targets:
                raise RuntimeError("eligible target set changed during D")
        for variant in ("all-fresh", "one-absent", "all-absent"):
            trial = output / f"trial-{pair}-{variant}"
            with Sandbox(
                trial,
                fixture,
                "pure-python",
                executable_dirs=(_bin(arm), Path(shutil.which("uv")).parent),
            ) as box:
                box.reset("install-cold")
                box.env["PIP_INDEX_URL"] = args.index.url
                if variant != "all-absent":
                    target = box.cache / "pipenv" / "pipenv-manifests"
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copytree(seed, target)
                    if variant == "one-absent":
                        ParsedManifestCache(target)._path_for(
                            args.index.url, absent
                        ).unlink()
                events_dir = trial / "events"
                events_dir.mkdir(mode=0o700)
                box.env["PIPENV_BENCH_DIR"] = str(events_dir)
                box.env["PIPENV_BENCH_TRIAL"] = secrets.token_hex(12)
                offset = len(args.index.requests)
                misses = args.index.misses
                before = _sha(box.project / "Pipfile.lock")
                result = args.run_trial(
                    [str(_bin(arm) / "python"), "-m", "pipenv", "sync"],
                    cwd=box.project,
                    env=box.env,
                )
                events = read_events(events_dir)
                requests = args.index.requests[offset:]
                observed = observe.inventory(box)
                prefetch = [
                    {key: event.get(key) for key in ("status", "reason", "count")}
                    for event in events
                    if event["phase"] == "prefetch"
                ]
                row = {
                    "pair": pair,
                    "variant": variant,
                    "diagnostic": True,
                    "absent_name": absent if variant == "one-absent" else None,
                    "returncode": result["returncode"],
                    "elapsed_s": result["elapsed_s"],
                    "child_user_s": result["child_user_s"],
                    "replay_misses": args.index.misses - misses,
                    "lock_unchanged": before == _sha(box.project / "Pipfile.lock"),
                    "check_ok": observed["check_ok"],
                    "prefetch": prefetch,
                    "transfers": _request_totals(requests, events),
                }
                row["valid"] = (
                    row["returncode"] == 0
                    and row["replay_misses"] == 0
                    and row["lock_unchanged"]
                    and row["check_ok"]
                    and bool(prefetch)
                )
                rows.append(row)
                (output / "samples.json").write_text(json.dumps(rows, sort_keys=True))
    return {
        "D": f"{output.name}/samples.json",
        "coverage": f"{output.name}/coverage.json",
        "samples": len(rows),
    }


def _profile(args):
    """Keep attribution profiles separate from timing samples."""
    data = verify(args)
    arm = args.arm or Path(data["control"])
    fixture = Path(data["fixtures"]["populated"]["path"])
    output = args.root / (f"e-{Path(arm).name}" if args.arm else "e")
    output.mkdir(exist_ok=True)
    samples = []
    for operation in ("lock-cold", "lock-warm"):
        trial = output / ("trial-" + operation)
        with Sandbox(
            trial,
            fixture,
            "pure-python",
            executable_dirs=(_bin(arm), Path(shutil.which("uv")).parent),
        ) as box:
            box.env["PIP_INDEX_URL"] = args.index.url
            if operation.endswith("warm"):
                box.reset("lock-cold")
                prime = args.run_trial(
                    [str(_bin(arm) / "python"), "-m", "pipenv", "lock"],
                    cwd=box.project,
                    env=box.env,
                )
                if prime["returncode"]:
                    raise RuntimeError("profile prime failed")
            box.reset(operation)
            path = output / (operation + ".prof")
            env = dict(box.env, PIPENV_RESOLVER_PARENT_PYTHON="1")
            result = args.run_trial(
                [
                    str(_bin(arm) / "python"),
                    "-m",
                    "cProfile",
                    "-o",
                    str(path),
                    "-m",
                    "pipenv",
                    "lock",
                ],
                cwd=box.project,
                env=env,
            )
            samples.append(
                {
                    "operation": operation,
                    "returncode": result["returncode"],
                    "elapsed_s": result["elapsed_s"],
                    "child_user_s": result["child_user_s"],
                    "profile": path.name,
                }
            )
    (output / "summary.json").write_text(json.dumps(samples, sort_keys=True))
    return {"profile": f"{output.name}/summary.json", "samples": samples}
