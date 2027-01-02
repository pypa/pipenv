import os
import shutil
import sys

from pipenv import environments
from pipenv.exceptions import PipenvUsageError
from pipenv.utils import console
from pipenv.utils.fileutils import extended_length_path
from pipenv.utils.funktools import handle_remove_readonly


def _contains(directory, path):
    """Whether *path* is *directory* itself or lies in it."""
    path = extended_length_path(path).resolve()
    return any(
        os.path.exists(p) and os.path.samefile(p, directory)
        for p in (path, *path.parents)
    )


def _check_cache_dir(project, cache_dir):
    """Refuse to remove a ``PIPENV_CACHE_DIR`` that holds more than a cache."""
    cache_dir = cache_dir.resolve()
    if not cache_dir.exists():
        return
    needed = (
        os.path.expanduser("~"),
        os.getcwd(),
        project.pipfile.project_directory,
    )
    if cache_dir == cache_dir.parent or any(_contains(cache_dir, p) for p in needed):
        raise PipenvUsageError(
            message=f"Refusing to remove {cache_dir}, which holds more than a cache. "
            "Set PIPENV_CACHE_DIR to a directory that nothing else uses."
        )


def do_clear(project):
    from pipenv.patched.pip._internal import locations

    # Validate the same path we remove. On Windows an unprefixed long path
    # can appear missing even when the directory exists.
    cache_dir = extended_length_path(project.s.PIPENV_CACHE_DIR)
    _check_cache_dir(project, cache_dir)
    console.print("Clearing caches...", style="bold")
    try:
        # Use onexc for Python 3.12+ and onerror for earlier versions
        if sys.version_info >= (3, 12):
            shutil.rmtree(cache_dir, onexc=handle_remove_readonly)
            # Other processes may be writing into this directory simultaneously.
            shutil.rmtree(
                locations.USER_CACHE_DIR,
                ignore_errors=environments.PIPENV_IS_CI,
                onexc=handle_remove_readonly,
            )
        else:
            shutil.rmtree(cache_dir, onerror=handle_remove_readonly)
            # Other processes may be writing into this directory simultaneously.
            shutil.rmtree(
                locations.USER_CACHE_DIR,
                ignore_errors=environments.PIPENV_IS_CI,
                onerror=handle_remove_readonly,
            )
    except OSError as e:
        # Ignore FileNotFoundError. This is needed for Python 2.7.
        import errno

        if e.errno == errno.ENOENT:
            pass
        raise
