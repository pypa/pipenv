"""Probing helpers for external packaging tools (``build`` and ``twine``).

Pipenv never installs these tools automatically. Instead it probes for them
and tells the user how to install what is missing. Both tools are probed in
two ways: first as a module of the running interpreter (``python -I -m <module>``)
and, failing that, as an entry-point script on ``PATH`` (e.g. a standalone
``twine``). Either probe succeeding is enough; the command prefix used for
the successful probe is returned so callers can invoke the tool later.
"""

import os
import shutil
import subprocess
import sys

__all__ = ["ToolUnavailableError", "require_tool"]


class ToolUnavailableError(Exception):
    """Raised when a required external tool (``build``/``twine``) is missing."""


def _probe(command):
    """Return True if *command* exits 0, False on any failure."""
    try:
        result = subprocess.run(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
            env={k: v for k, v in os.environ.items() if not k.startswith("TWINE_")},
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        # Includes FileNotFoundError (missing executable) and TimeoutExpired.
        return False
    return result.returncode == 0


def require_tool(module: str, purpose: str):
    """Probe for the ``module`` tool and return the command prefix to invoke it.

    ``module`` is the importable module name (``"build"`` or ``"twine"``).
    ``purpose`` is a short human-readable phrase used in the error message
    (e.g. ``"build distributions"``).

    Probes ``sys.executable -I -m <module> --version`` first; if that fails,
    falls back to a ``shutil.which(module)`` entry-point probe with
    ``--version``. Never installs anything.

    Returns the command prefix as a list of strings, e.g.
    ``[sys.executable, "-I", "-m", "build"]`` or ``["/usr/bin/twine"]``.

    Raises :class:`ToolUnavailableError` with an actionable install hint when
    neither probe succeeds.
    """
    # Exclude the project directory from module lookup, even during a dry run.
    module_cmd = [sys.executable, "-I", "-m", module]
    if _probe([*module_cmd, "--version"]):
        return module_cmd
    entry_point = shutil.which(module)
    if entry_point and _probe([entry_point, "--version"]):
        return [entry_point]
    raise ToolUnavailableError(
        f"The '{module}' package is required to {purpose}, but it is not "
        f"installed (or failed to run).\n"
        f"Install it with: python -m pip install {module}"
    )
