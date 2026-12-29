"""Linux tmpfs selection for explicitly disposable virtual environments."""

import os
import stat
import sys
from pathlib import Path

from pipenv.exceptions import VirtualenvException


def _tmpfs_mount():
    """Choose by mount options, never by fluctuating free space.

    A later run (especially --rm) must find the same environment even
    after it has filled the filesystem.
    """
    if sys.platform == "linux":
        try:
            mounts = (
                Path("/proc/self/mountinfo")
                .read_text(encoding="utf-8", errors="surrogateescape")
                .splitlines()
            )
        except OSError as exc:
            raise VirtualenvException("Cannot read Linux mount information.") from exc
        for directory in ("/tmp", "/dev/shm"):
            for line in reversed(mounts):
                fields = line.split()
                if fields[4] != directory:
                    continue
                options = fields[5].split(",")
                if (
                    fields[fields.index("-", 6) + 1] == "tmpfs"
                    and "rw" in options
                    and "noexec" not in options
                ):
                    return Path(directory)
                break
    raise VirtualenvException(
        "PIPENV_VENV_IN_RAM requires a writable, executable Linux tmpfs "
        "mounted at /tmp or /dev/shm."
    )


def ram_venv_path(name):
    """Keep RAM environments in a private per-user directory."""
    if not name or name in (".", "..") or Path(name).name != name:
        raise VirtualenvException(
            "Expected a single directory name for the RAM virtualenv."
        )
    mount = _tmpfs_mount()
    root = mount / f"pipenv-{os.geteuid()}"
    dest = root / name
    try:
        root.mkdir(mode=0o700, exist_ok=True)
        info = root.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
            or dest.is_symlink()
        ):
            raise VirtualenvException("Expected a private RAM virtualenv directory.")
    except OSError as exc:
        raise VirtualenvException(
            f"Cannot access RAM virtualenv directory: {exc}"
        ) from exc
    return dest
