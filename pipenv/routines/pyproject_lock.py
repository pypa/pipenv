"""Resolve a static pyproject manifest for the running Python and platform."""

import platform
import subprocess
import sys
import tomllib
from pathlib import Path
from tempfile import NamedTemporaryFile

from pipenv import PIP_ROOT
from pipenv.patched.pip._vendor import tomli_w
from pipenv.patched.pip._vendor.packaging.dependency_groups import DependencyGroupResolver
from pipenv.patched.pip._vendor.packaging.pylock import Pylock
from pipenv.patched.pip._vendor.packaging.requirements import Requirement
from pipenv.patched.pip._vendor.packaging.specifiers import SpecifierSet
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from pipenv.utils.locking import atomic_open_for_write
from pipenv.utils.pylock import PylockFile


def _requirements(data, groups, extras, dev_only):
    project = data.get("project", {})
    if not isinstance(project, dict):
        raise ValueError("Expected a [project] table")
    if "dependencies" in project.get("dynamic", []):
        raise ValueError("Dynamic project dependencies cannot be locked statically")
    requires = project.get("requires-python", "")
    if not SpecifierSet(requires).contains(platform.python_version(), prereleases=True):
        raise ValueError(f"Running Python does not satisfy requires-python {requires}")

    def parse(items):
        if not isinstance(items, list) or not all(isinstance(x, str) for x in items):
            raise ValueError("Dependencies must be an array of requirement strings")
        return [str(Requirement(item)) for item in items]

    requirements = [] if dev_only else parse(project.get("dependencies", []))
    optional = project.get("optional-dependencies", {})
    if not isinstance(optional, dict):
        raise ValueError("Expected a [project.optional-dependencies] table")
    by_name = {canonicalize_name(k): v for k, v in optional.items()}
    for extra in extras:
        key = canonicalize_name(extra)
        if key not in by_name:
            raise ValueError(f"Unknown project extra {extra!r}")
        requirements.extend(parse(by_name[key]))
    resolver = DependencyGroupResolver(data.get("dependency-groups", {}))
    for group in groups:
        requirements.extend(str(req) for req in resolver.resolve(group))
    if not requirements and "dependencies" not in project and not groups:
        raise ValueError(
            "No project dependencies found. Select a group with --categories."
        )
    return requirements


def lock_pyproject(args, state):
    from pipenv.utils.dependencies import parse_categories

    if (
        state.python
        or state.resolver not in (None, "pip")
        or state.installstate.extra_pip_args
    ):
        raise ValueError(
            "Use the current interpreter and bundled pip without --extra-pip-args "
            "for --from-pyproject"
        )
    root = Path.cwd()
    manifest = root / "pyproject.toml"
    data = tomllib.loads(manifest.read_text(encoding="utf-8-sig"))
    groups = list(state.installstate.categories)
    if args.dev or args.dev_only:
        groups.append("dev")
    requirements = _requirements(
        data, groups, parse_categories(args.extras), args.dev_only
    )

    if requirements:
        cmd = [sys.executable, PIP_ROOT, "lock"]
        if state.pypi_mirror:
            cmd.extend(["--index-url", state.pypi_mirror])
        if state.installstate.pre:
            cmd.append("--pre")
        if state.clear:
            cmd.append("--no-cache-dir")
        if state.quiet:
            cmd.append("--quiet")
        # Keep pip's progress output separate from TOML. A sibling file keeps
        # relative artifact paths valid when the final lock replaces the old one.
        with NamedTemporaryFile(
            dir=root, prefix="pylock.", suffix=".toml", delete=False
        ) as staged:
            path = Path(staged.name)
        try:
            result = subprocess.run(
                [*cmd, "--output", str(path), "--", *requirements], check=False
            )
            if result.returncode:
                raise ValueError("Could not resolve pyproject.toml dependencies")
            lock = tomllib.loads(path.read_text(encoding="utf-8"))
        finally:
            path.unlink(missing_ok=True)
    else:
        lock = {"lock-version": "1.0", "packages": []}
    lock["created-by"] = "pipenv"
    lock["requires-python"] = f"=={platform.python_version()}"
    lock["environments"] = [
        (
            f"sys_platform == '{sys.platform}' and platform_machine == '{platform.machine()}' "
            f"and implementation_name == '{sys.implementation.name}'"
        )
    ]
    output = root / "pylock.toml"
    Pylock.from_dict(lock).validate()
    PylockFile(output, lock).validate()
    with atomic_open_for_write(output, encoding="utf-8") as stream:
        stream.write(tomli_w.dumps(lock))
    return output
