"""``pipenv build`` — build distributions with PyPA ``build``.

Delegates to the ``build`` frontend (never vendored, never imported) with the
project's own declared backend. The default is PyPA's default: an isolated
sdist build followed by a wheel built from that sdist. ``--wheel-only`` and
``--sdist-only`` pass ``--wheel``/``--sdist`` through; ``--no-isolation``
asks the backend to build without an isolated environment (build dependencies
must be preinstalled in the calling interpreter).

Built artifacts are staged inside the output directory as
``<outdir>/.pipenv-build-<random>`` (same filesystem, so the final
``os.replace`` is atomic) and moved into ``<outdir>`` only after every
artifact validates and no conflicting pre-existing artifacts are found.
Pre-existing files in the output directory are never touched unless they
are byte-identical replacements for a staged artifact.

The saved "last successful build" selection (see
:mod:`pipenv.utils.build_state`) is invalidated as soon as a build starts;
on any failure the caller is told the saved selection was discarded.

Building never reads the Pipfile, lockfile, or any dependency pins, and a
sibling Pipfile is ignored entirely. The build backend executes project
code; upload credentials (``TWINE_*``) are scrubbed from the build
subprocess environment so they cannot leak into it.
"""

import dataclasses
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from pipenv.utils import err
from pipenv.utils.build_state import invalidate, write_selection
from pipenv.utils.distributions import (
    DistributionError,
    inspect_distribution,
    sha256_file,
    validate_selection,
)
from pipenv.utils.publish_tools import ToolUnavailableError, require_tool

_STAGING_PREFIX = ".pipenv-build-"


def _resolve_project_dir(state) -> Path:
    if state is None:
        return Path.cwd().resolve()
    return Path(state.project.pipfile.project_directory).resolve()


def _resolve_outdir(project_dir: Path, outdir) -> Path:
    outdir = outdir or "dist"
    path = Path(outdir).expanduser()
    if not path.is_absolute():
        path = project_dir / path
    return path.resolve()


def _build_env():
    return {
        key: value for key, value in os.environ.items() if not key.startswith("TWINE_")
    }


def do_build(args, state) -> int:
    project_dir = _resolve_project_dir(state)

    wheel_only = bool(getattr(args, "wheel_only", False))
    sdist_only = bool(getattr(args, "sdist_only", False))
    if wheel_only and sdist_only:
        err.print("[red]--wheel-only and --sdist-only are mutually exclusive.[/red]")
        return 2

    no_isolation = bool(getattr(args, "no_isolation", False))
    json_output = bool(getattr(args, "json", False))
    outdir = _resolve_outdir(project_dir, getattr(args, "outdir", "dist"))

    # PRD: invalidate the previous selection as soon as a build starts.
    try:
        invalidate(project_dir)
    except OSError as exc:
        err.print(f"Cannot discard previous build selection: {exc}", markup=False)
        return 1

    # Pre-flight: the output directory must be creatable before we run
    # anything. The staging directory is a child of ``outdir`` so the final
    # move is an atomic same-filesystem rename.
    try:
        outdir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        err.print(f"[red]Cannot create output directory {outdir}: {exc}[/red]")
        err.print("The previously saved build selection was discarded.")
        return 2
    if not outdir.is_dir():
        err.print(f"[red]Output path {outdir} exists and is not a directory.[/red]")
        err.print("The previously saved build selection was discarded.")
        return 2

    staging = None
    try:
        try:
            staging = Path(tempfile.mkdtemp(prefix=_STAGING_PREFIX, dir=str(outdir)))
        except OSError as exc:
            err.print(f"[red]Cannot create a staging directory in {outdir}: {exc}[/red]")
            err.print("The previously saved build selection was discarded.")
            return 2

        try:
            build_cmd = require_tool("build", "build Python distributions")
        except ToolUnavailableError as exc:
            err.print(f"[red]{exc}[/red]")
            err.print("The previously saved build selection was discarded.")
            return 1

        cmd = list(build_cmd)
        if wheel_only:
            cmd.append("--wheel")
        elif sdist_only:
            cmd.append("--sdist")
        if no_isolation:
            cmd.append("--no-isolation")
        cmd.extend(["--outdir", str(staging)])

        err.print(f"Building distributions for {project_dir} ...")
        try:
            result = subprocess.run(
                cmd,
                cwd=str(project_dir),
                env=_build_env(),
                stdout=sys.stderr,
                check=False,
            )
        except OSError as exc:
            err.print(f"[red]Failed to run {cmd[0]}: {exc}[/red]")
            err.print("The previously saved build selection was discarded.")
            return 1

        if result.returncode != 0:
            err.print(
                f"[red]Build failed ({cmd[0]} exited with code {result.returncode}).[/red]"
            )
            err.print(f"{outdir} was left untouched.")
            err.print("The previously saved build selection was discarded.")
            return 1

        staged = sorted(staging.iterdir())
        if any(p.is_symlink() for p in staged):
            raise DistributionError("Build output contains a symbolic link")
        try:
            infos = validate_selection(staged)
        except DistributionError as exc:
            err.print(f"[red]{exc}[/red]")
            err.print("The previously saved build selection was discarded.")
            return 1

        # Pre-flight conflict check: never overwrite a pre-existing file
        # whose bytes differ. Byte-identical targets are replaced silently.
        conflicts = []
        for info in infos:
            target = outdir / info.filename
            if not target.exists() and not target.is_symlink():
                continue
            if target.is_dir():
                conflicts.append(f"{target}: exists and is a directory")
                continue
            try:
                identical = sha256_file(target) == info.sha256
            except OSError as exc:
                conflicts.append(f"{target}: unreadable ({exc})")
                continue
            if not identical:
                conflicts.append(f"{target}: exists with different contents")
        if conflicts:
            err.print("[red]Refusing to overwrite existing artifacts:[/red]")
            for conflict in conflicts:
                err.print(f"  {conflict}")
            err.print("Nothing was moved or replaced.")
            err.print("The previously saved build selection was discarded.")
            return 1

        for info in infos:
            os.replace(info.path, outdir / info.filename)

        moved = [inspect_distribution(outdir / info.filename) for info in infos]
        normalized = [
            dataclasses.replace(info, name=info.normalized_name) for info in moved
        ]
        write_selection(project_dir, normalized)

        name = moved[0].normalized_name
        version = moved[0].version
        if json_output:
            payload = {
                "project_directory": str(project_dir),
                "outdir": str(outdir),
                "name": name,
                "version": version,
                "files": [
                    {
                        "path": str(info.path),
                        "filename": info.filename,
                        "kind": info.kind,
                        "size": info.size,
                        "sha256": info.sha256,
                    }
                    for info in moved
                ],
            }
            print(json.dumps(payload))
        else:
            print(f"Built {name} {version}:")
            for info in moved:
                print(f"{info.filename}  {info.size}  {info.sha256}")
        return 0
    except (OSError, DistributionError) as exc:
        err.print(f"Could not finalize build: {exc}", markup=False)
        err.print("The previously saved build selection was discarded.")
        return 1
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
