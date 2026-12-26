"""``pipenv new`` — scaffold a new library or application project.

Fully offline: no network, no subprocesses, no lock file is written.

Behaviour
---------
- ``pipenv new my-library`` (default) renders the setuptools library
  template; ``--backend hatchling`` selects the hatchling library template.
  ``--app`` renders the application template instead.
- ``NAME`` is validated as a distribution name (PEP 503) and the target
  directory is created as ``<cwd>/<NAME>`` with the name exactly as given.
  The import name is derived from ``NAME`` unless ``--import-name`` is
  given (validated as a Python identifier, never a keyword). The derived
  mapping is printed before anything is written.
- The target directory must not exist, or exist and be **completely empty**
  (no entries of any kind — a lone ``.git`` directory counts as non-empty
  and is refused). The parent directory must exist and be writable.
  Any violation lists every problem found and exits 2; nothing is created.
- Interactive (stdin is a tty and ``--yes`` was not passed): prompt for
  ``requires-python`` (default ``>=3.11``), confirm the backend (default
  setuptools; no question when ``--backend`` is given), and confirm before
  creating. ``--yes`` or a non-tty stdin skips all prompts and uses the
  documented defaults; missing or ambiguous input exits 2 listing every
  unresolved input.
- Rendering happens into a staging directory next to the target
  (``<parent>/.pipenv-new-*``), then a rename moves it into place. On any
  failure only the staging tree is discarded. An empty target removed
  for the rename is recreated if the rename fails.
"""

import os
import shutil
import sys
import tempfile
from pathlib import Path

from pipenv.patched.pip._vendor.rich.markup import escape as rich_escape
from pipenv.patched.pip._vendor.rich.prompt import Confirm, Prompt
from pipenv.utils import console, err
from pipenv.utils.package_names import (
    DistributionNameError,
    ImportNameError,
    derive_import_name,
    format_name_mapping,
    validate_distribution_name,
    validate_import_name,
)
from pipenv.utils.templates import render_template

_DEFAULT_VERSION = "0.1.0"
_DEFAULT_REQUIRES_PYTHON = ">=3.11"
_BACKENDS = ("setuptools", "hatchling")


def _windows_stdin_is_console():
    # Windows reports NUL as a tty, but only a console has a console mode.
    import msvcrt
    from ctypes import wintypes

    from pipenv.patched.pip._vendor.rich._win32_console import (
        GetConsoleMode,
        LegacyWindowsError,
    )

    try:
        GetConsoleMode(wintypes.HANDLE(msvcrt.get_osfhandle(sys.stdin.fileno())))
    except LegacyWindowsError:
        return False
    return True


def _interactive(args):
    if getattr(args, "yes", False):
        return False
    try:
        if not sys.stdin.isatty():
            return False
        return sys.platform != "win32" or _windows_stdin_is_console()
    except Exception:
        return False


def _report_problems(problems, headline="Cannot create the project:"):
    err.print(f"[bold red]{rich_escape(headline)}[/bold red]")
    for problem in problems:
        err.print(f"  - {rich_escape(str(problem))}")
    return 2


def _validate_specifier(spec):
    from pipenv.patched.pip._vendor.packaging.specifiers import (
        InvalidSpecifier,
        SpecifierSet,
    )

    try:
        SpecifierSet(spec)
    except (InvalidSpecifier, TypeError) as exc:
        raise ValueError(str(exc)) from exc
    return spec


def _resolve_requires_python(args, interactive, problems):
    raw = getattr(args, "requires_python", None)
    if raw:
        try:
            return _validate_specifier(raw)
        except ValueError as exc:
            problems.append(f"--requires-python {raw!r}: {exc}")
            return None
    if interactive:
        spec = Prompt.ask(
            "requires-python",
            default=_DEFAULT_REQUIRES_PYTHON,
            console=err,
        ).strip()
        try:
            return _validate_specifier(spec)
        except ValueError as exc:
            problems.append(f"--requires-python {spec!r}: {exc}")
            return None
    return _DEFAULT_REQUIRES_PYTHON


def _resolve_import_name(args, name, interactive, problems):
    raw = getattr(args, "import_name", None)
    if raw:
        try:
            return validate_import_name(raw)
        except ImportNameError as exc:
            problems.append(f"--import-name {raw!r}: {exc}")
            return None
    try:
        return derive_import_name(name)
    except ImportNameError as exc:
        if interactive:
            value = Prompt.ask(f"Import name ({exc})", default="", console=err).strip()
            try:
                return validate_import_name(value)
            except ImportNameError as prompt_exc:
                problems.append(f"import-name {value!r}: {prompt_exc}")
                return None
        problems.append(
            f"{name} -> (import name could not be derived: {exc}); pass --import-name"
        )
        return None


def _resolve_backend(args, interactive, problems):
    flag = getattr(args, "backend", None)
    if flag:
        if flag not in _BACKENDS:
            problems.append(f"--backend {flag!r}: must be one of {', '.join(_BACKENDS)}")
            return None
        return flag
    if interactive:
        choice = (
            Prompt.ask("Build backend", default="setuptools", console=err).strip().lower()
        )
        if choice not in _BACKENDS:
            problems.append(f"backend {choice!r}: must be one of {', '.join(_BACKENDS)}")
            return None
        return choice
    return "setuptools"


def _preflight(parent, target):
    problems = []
    if not parent.is_dir():
        problems.append(f"parent directory {parent} does not exist or is not a directory")
    elif not os.access(parent, os.W_OK):
        problems.append(f"parent directory {parent} is not writable")
    if target.exists():
        if not target.is_dir():
            problems.append(f"{target} exists and is not a directory")
        elif any(target.iterdir()):
            problems.append(
                f"{target} is not empty (a stray file or an existing directory, "
                "including .git, blocks scaffolding); refusing to touch it"
            )
    return problems


def do_new(args, state=None):
    """Entry point for ``pipenv new``."""
    interactive = _interactive(args)
    app = bool(getattr(args, "app", False))
    raw_name = getattr(args, "name", None)

    problems = []
    if not raw_name:
        problems.append(
            "name: missing positional NAME; usage: "
            "pipenv new [--app] [--backend BACKEND] [--import-name NAME] "
            "[--requires-python SPEC] [--yes] NAME"
        )
    if app and getattr(args, "import_name", None):
        problems.append(
            "--import-name cannot be used with --app; the application template has no import package"
        )
    if app and getattr(args, "backend", None):
        problems.append("--backend only applies to library projects; drop it with --app")

    name = None
    if raw_name:
        try:
            name = validate_distribution_name(raw_name)
        except DistributionNameError as exc:
            problems.append(f"name {raw_name!r}: {exc}")

    import_name = None
    if name and not app:
        import_name = _resolve_import_name(args, name, interactive, problems)

    requires_python = _resolve_requires_python(args, interactive, problems)

    backend = None
    if not app:
        backend = _resolve_backend(args, interactive, problems)

    if problems:
        return _report_problems(problems)

    parent = Path.cwd()
    target = parent / raw_name
    existing = target.is_dir()
    preflight = _preflight(parent, target)
    if preflight:
        return _report_problems(preflight)

    template = "application" if app else f"library_{backend}"

    if interactive:
        if not Confirm.ask(f"Create {target} ({template})?", default=True, console=err):
            err.print("Aborted; no changes made.")
            return 2

    if not app:
        print(format_name_mapping(name, import_name))

    staging = None
    try:
        staging = Path(tempfile.mkdtemp(prefix=".pipenv-new-", dir=str(parent)))
    except OSError as exc:
        err.print(
            f"[bold red]Cannot create staging directory in {parent}: {exc}[/bold red]"
        )
        return 1

    try:
        render_template(
            template,
            staging,
            dist_name=name,
            import_name=import_name if import_name else "app",
            requires_python=requires_python,
            version=_DEFAULT_VERSION,
        )
    except Exception as exc:
        shutil.rmtree(staging, ignore_errors=True)
        err.print(f"[bold red]Failed to render template {template}: {exc}[/bold red]")
        return 1

    # Windows cannot rename over an existing directory. rmdir also
    # checks that the target is still empty after rendering.
    removed = False
    try:
        if existing:
            target.rmdir()
            removed = True
        staging.rename(target)
    except OSError as exc:
        shutil.rmtree(staging, ignore_errors=True)
        if removed:
            try:
                target.mkdir(exist_ok=True)
            except OSError as restore_error:
                err.print(f"Could not restore empty directory {target}: {restore_error}")
        err.print(f"[bold red]Failed to create {target}: {exc}[/bold red]")
        return 1

    console.print(
        f"[bold green]Created {rich_escape(str(target))} ({template})[/bold green]"
    )
    if not app:
        console.print(f"  import: {import_name}")
    console.print(f"  requires-python: {rich_escape(str(requires_python))}")
    print(f"Next: cd {target.name} && pipenv install")
    return 0
