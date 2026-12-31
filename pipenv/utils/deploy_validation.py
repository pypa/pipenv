"""Check that a lock being installed under --deploy obeys its Pipfile."""

from collections.abc import Mapping

from pipenv.patched.pip._vendor.packaging.specifiers import InvalidSpecifier, SpecifierSet
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from pipenv.patched.pip._vendor.packaging.version import InvalidVersion, Version
from pipenv.utils.dependencies import get_lockfile_section_using_pipfile_category

_SOURCES = ("file", "path", "git", "hg", "svn", "bzr")


def lock_conflicts_with_manifest(project, lock):
    """Return a reason if direct locked requirements contradict the manifest."""
    if lock.get("_meta", {}).get("sources") != project.lockfile.meta()["sources"]:
        return "lockfile sources differ from the Pipfile"

    for category in project.pipfile.get_package_categories():
        section = get_lockfile_section_using_pipfile_category(category)
        locked = {
            canonicalize_name(name): value
            for name, value in lock.get(section, {}).items()
        }
        for name, requested in project.pipfile.parsed.get(category, {}).items():
            pin = locked.get(canonicalize_name(name))
            if not isinstance(pin, Mapping):
                continue
            wanted = requested if isinstance(requested, Mapping) else {}
            for source in _SOURCES:
                if wanted.get(source) != pin.get(source) and (
                    source in wanted or source in pin
                ):
                    return f"{name} has a different locked source"
            spec = wanted.get("version") if wanted else requested
            version = pin.get("version")
            if not isinstance(spec, str) or spec == "*" or not isinstance(version, str):
                continue
            try:
                constraint = SpecifierSet(
                    spec if spec.startswith(("~", "=", "!", "<", ">")) else f"=={spec}"
                )
                if Version(version.removeprefix("==")) not in constraint:
                    return f"{name} has a locked version outside its Pipfile range"
            except (InvalidSpecifier, InvalidVersion):
                # Marker-excluded requirements may retain a range instead of a pin.
                continue
    return None
