import glob
import os
import re
import sys
from pathlib import Path

from pipenv.patched.pip._vendor.platformdirs import user_cache_dir
from pipenv.utils.fileutils import normalize_drive
from pipenv.utils.shell import env_to_bool, is_env_truthy, isatty

# Failure mode: importing this module sets PYTHONDONTWRITEBYTECODE=1 process-wide.
# pipenv's patched resolver (pipenv/resolver.py) imports modules from the target
# environment at resolve time; without this flag, imports can write __pycache__
# bytecode into that environment or pick up stale bytecode compiled for a different
# interpreter, which is how the resolver has historically ended up loading the
# wrong bytecode files. Added in commit 5aeab06b2 ("attempt to fix #1738",
# 2018-03-19); it is applied at import time so it is set before any patched-pip
# module is imported. Documented limitation: the side effect is process-global,
# not scoped to the resolver, and cannot be narrowed without restructuring the
# import-time ordering; removing it is only safe once the resolver no longer
# imports from the target environment during resolution.

os.environ["PYTHONDONTWRITEBYTECODE"] = "1"


def get_from_env(arg, prefix="PIPENV", check_for_negation=True, default=None):
    """
    Check the environment for a variable, returning its truthy or stringified value

    For example, setting ``PIPENV_NO_RESOLVE_VCS=1`` would mean that
    ``get_from_env("RESOLVE_VCS", prefix="PIPENV")`` would return ``False``.

    :param str arg: The name of the variable to look for
    :param str prefix: The prefix to attach to the variable, defaults to "PIPENV"
    :param bool check_for_negation: Whether to check for ``<PREFIX>_NO_<arg>``, defaults
        to True
    :param Optional[Union[str, bool]] default: The value to return if the environment variable does
        not exist, defaults to None
    :return: The value from the environment if available
    :rtype: Optional[Union[str, bool]]
    """
    negative_lookup = f"NO_{arg}"
    positive_lookup = arg
    if prefix:
        positive_lookup = f"{prefix}_{arg}"
        negative_lookup = f"{prefix}_{negative_lookup}"
    if positive_lookup in os.environ:
        value = os.environ[positive_lookup]
        try:
            return env_to_bool(value)
        except ValueError:
            return value
    if check_for_negation and negative_lookup in os.environ:
        value = os.environ[negative_lookup]
        try:
            return not env_to_bool(value)
        except ValueError:
            return value
    return default


def _int_from_env(arg, default, check_for_negation=True):
    """
    Read an integer setting from the environment, falling back to *default*
    when the variable is unset or set to a non-integer value, so a typo like
    ``PIPENV_INSTALL_TIMEOUT=abc`` degrades to the documented default instead
    of crashing every Pipenv command with a raw ``ValueError`` traceback.

    Mirrors the ``PIPENV_RESOLVER_TIMEOUT_S`` handling below.
    """
    value = get_from_env(arg, check_for_negation=check_for_negation, default=default)
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def normalize_pipfile_path(p):
    if p is None:
        return None
    loc = Path(p)
    # Use os.path.abspath instead of Path.resolve() so that symlinks are
    # preserved.  When a Pipfile is symlinked into a directory, the virtualenv
    # should be based on the symlink's location, not the target's.  See #4471.
    try:
        loc = Path(os.path.abspath(loc))
    except OSError:
        loc = loc.absolute()
    # Recase the path properly on Windows. From https://stackoverflow.com/a/35229734/5043728
    if os.name == "nt":
        matches = glob.glob(re.sub(r"([^:/\\])(?=[/\\]|$)", r"[\1]", str(loc)))
        path = Path(matches[0] if matches else str(loc))
    else:
        path = loc
    return normalize_drive(str(path.absolute()))


# Failure mode (bugs.python.org/issue22490): Homebrew-installed Python launches
# through a shim that sets __PYVENV_LAUNCHER__ for the initial process. The
# variable is only meaningful to that launcher; if it leaks into subprocesses
# pipenv spawns (venv creation, pip installs, shells), they inherit a stale
# launcher path and generated scripts/shebangs end up pointing at the wrong or
# non-existent interpreter. Popping it at import time, before any subprocess is
# created, keeps it from leaking. This is an import-time side effect by design;
# do not move it below subprocess creation.
os.environ.pop("__PYVENV_LAUNCHER__", None)
# Internal, to tell whether the command line session is interactive.
SESSION_IS_INTERACTIVE = isatty(sys.stdout)

# TF_BUILD indicates to Azure pipelines it is a build step
PIPENV_IS_CI = get_from_env("CI", prefix="", check_for_negation=False) or is_env_truthy(
    "TF_BUILD"
)


NO_COLOR = bool(os.getenv("NO_COLOR") or os.getenv("PIPENV_COLORBLIND"))

PIPENV_HIDE_EMOJIS = (
    os.environ.get("PIPENV_HIDE_EMOJIS") is None
    and (os.name == "nt" or PIPENV_IS_CI)
    or is_env_truthy("PIPENV_HIDE_EMOJIS")
)
"""Disable emojis in output.

Default is to show emojis. This is automatically set on Windows.
"""


class Setting:
    """
    Control various settings of pipenv via environment variables.
    """

    def __init__(self) -> None:
        self.USING_DEFAULT_PYTHON = True
        """Use the default Python"""

        #: Location for Pipenv to store its package cache.
        #: Default is to use appdir's user cache directory.
        cache_dir = os.path.expandvars(os.environ.get("PIPENV_CACHE_DIR", ""))
        # pip only accepts an absolute path here. An empty one would become the
        # current directory, which ``--clear`` must not remove.
        self.PIPENV_CACHE_DIR = os.path.abspath(
            os.path.expanduser(cache_dir or user_cache_dir("pipenv"))
        )

        # Tells Pipenv which Python to default to, when none is provided.
        self.PIPENV_DEFAULT_PYTHON_VERSION = get_from_env(
            "DEFAULT_PYTHON_VERSION", check_for_negation=False
        )
        """Use this Python version when creating new virtual environments by default.

        This can be set to a version string, e.g. ``3.9``, or a path. Default is to use
        whatever Python Pipenv is installed under (i.e. ``sys.executable``). Command
        line flags (e.g. ``--python``) are prioritized over
        this configuration.
        """

        self.PIPENV_DEFAULT_CATEGORIES = get_from_env(
            "DEFAULT_CATEGORIES", check_for_negation=False
        )
        """Comma- or space-delimited default dependency categories.

        When set, category-aware commands can use these categories when neither
        ``--categories`` nor ``--dev`` was explicitly provided.
        """

        self.PIPENV_DONT_LOAD_ENV = bool(
            get_from_env("DONT_LOAD_ENV", check_for_negation=False)
        )
        """If set, Pipenv does not load the ``.env`` file.

        Default is to load ``.env`` for ``run`` and ``shell`` commands.
        """

        self.PIPENV_DONT_USE_PYENV = bool(
            get_from_env("DONT_USE_PYENV", check_for_negation=False)
        )
        """If set, Pipenv does not attempt to install Python with pyenv.

        Default is to install Python automatically via pyenv when needed, if possible.
        """

        self.PIPENV_PYENV_ONLY = bool(
            get_from_env("PYENV_ONLY", check_for_negation=False)
        )
        """If set, Pipenv only searches for Python interpreters installed via pyenv.

        This restricts Python discovery to pyenv-managed installations only,
        ignoring system, Homebrew, and other Python interpreters.
        """

        self.PIPENV_DONT_USE_ASDF = bool(
            get_from_env("DONT_USE_ASDF", check_for_negation=False)
        )
        """If set, Pipenv does not attempt to install Python with asdf.

        Default is to install Python automatically via asdf when needed, if possible.
        """

        self.PIPENV_DONT_USE_PYMANAGER = bool(
            get_from_env("DONT_USE_PYMANAGER", check_for_negation=False)
        )
        """If set, Pipenv does not attempt to install Python with the Python Install Manager (pymanager) on Windows.

        Default is to install Python automatically via pymanager when needed on Windows, if possible.
        """

        self.PIPENV_PYENV_AUTO_INSTALL = bool(get_from_env("PYENV_AUTO_INSTALL"))
        """If set, Pipenv automatically installs missing Python versions via pyenv/asdf
        without prompting the user.

        Default is to prompt the user for confirmation before installing Python.
        """

        self.PIPENV_DOTENV_LOCATION = get_from_env(
            "DOTENV_LOCATION", check_for_negation=False
        )
        """If set, Pipenv loads the ``.env`` file at the specified location.

        Default is to load ``.env`` from the project root, if found.
        """

        self.PIPENV_EMULATOR = get_from_env("EMULATOR", default="")
        """If set, the terminal emulator's name for ``pipenv shell`` to use.

        Default is to detect emulators automatically. This should be set if your
        emulator, e.g. Cmder, cannot be detected correctly.
        """

        self.PIPENV_IGNORE_VIRTUALENVS = bool(get_from_env("IGNORE_VIRTUALENVS"))
        """If set, Pipenv will always assign a virtual environment for this project.

        By default, Pipenv tries to detect whether it is run inside a virtual
        environment, and reuses it if possible. This is usually the desired behavior,
        and enables the user to use any user-built environments with Pipenv.
        """

        self.PIPENV_INSTALL_TIMEOUT = _int_from_env("INSTALL_TIMEOUT", default=60 * 15)
        """Max number of seconds to wait for package installation.

        Defaults to 900 (15 minutes), a very long arbitrary time.
        """

        # NOTE: +1 because of a temporary bug in Pipenv.
        self.PIPENV_MAX_DEPTH = _int_from_env("MAX_DEPTH", default=10) + 1
        """Maximum number of directories to recursively search for a Pipfile.

        Default is 3. See also ``PIPENV_NO_INHERIT``.
        """

        self.PIPENV_MAX_RETRIES = (
            _int_from_env("MAX_RETRIES", default=1) if PIPENV_IS_CI else 0
        )
        """Specify how many retries Pipenv should attempt for network requests.

        Default is 0. Automatically set to 1 on CI environments for robust testing.
        """

        self.PIPENV_NO_INHERIT = bool(
            get_from_env("NO_INHERIT", check_for_negation=False)
        )
        """Tell Pipenv not to inherit parent directories.

        This is useful for deployment to avoid using the wrong current directory.
        Overwrites ``PIPENV_MAX_DEPTH``.
        """
        if self.PIPENV_NO_INHERIT:
            self.PIPENV_MAX_DEPTH = 2

        self.PIPENV_NOSPIN = bool(get_from_env("NOSPIN", check_for_negation=False))
        """If set, disable terminal spinner.

        This can make the logs cleaner. Automatically set on Windows, and in CI
        environments.
        """
        if PIPENV_IS_CI:
            self.PIPENV_NOSPIN = True

        if self.PIPENV_NOSPIN:
            from pipenv.patched.pip._vendor.rich import _spinners

            _spinners.SPINNERS[None] = {"interval": 80, "frames": "   "}
            self.PIPENV_SPINNER = None
        else:
            pipenv_spinner = "bouncingBar" if os.name == "nt" else "dots"
            self.PIPENV_SPINNER = get_from_env(
                "SPINNER", check_for_negation=False, default=pipenv_spinner
            )
        """Sets the default spinner type.

        You can see which spinners are available by running::

            $ python -m pipenv.patched.pip._vendor.rich.spinner
        """

        pipenv_pipfile = get_from_env("PIPFILE", check_for_negation=False)
        if pipenv_pipfile:
            if not os.path.isfile(pipenv_pipfile):
                raise RuntimeError("Given PIPENV_PIPFILE is not found!")

            else:
                pipenv_pipfile = normalize_pipfile_path(pipenv_pipfile)
                # Overwrite environment variable so that subprocesses can get the correct path.
                # See https://github.com/pypa/pipenv/issues/3584
                os.environ["PIPENV_PIPFILE"] = pipenv_pipfile
        self.PIPENV_PIPFILE = pipenv_pipfile
        """If set, this specifies a custom Pipfile location.

        When running pipenv from a location other than the same directory where the
        Pipfile is located, instruct pipenv to find the Pipfile in the location
        specified by this environment variable.

        Default is to find Pipfile automatically in the current and parent directories.
        See also ``PIPENV_MAX_DEPTH``.
        """

        self.PIPENV_PYPI_MIRROR = get_from_env("PYPI_MIRROR", check_for_negation=False)
        """If set, tells pipenv to override PyPI index urls with a mirror.

        Default is to not mirror PyPI, i.e. use the real one, pypi.org. The
        ``--pypi-mirror`` command line flag overwrites this.
        """

        self.PIPENV_QUIET = bool(get_from_env("QUIET", check_for_negation=False))
        """If set, makes Pipenv quieter.

        Default is unset, for normal verbosity. ``PIPENV_VERBOSE`` overrides this.
        """

        self.PIPENV_SHELL_EXPLICIT = get_from_env("SHELL", check_for_negation=False)
        """An absolute path to the preferred shell for ``pipenv shell``.

        Default is to detect automatically what shell is currently in use.
        """
        # The user-facing environment variable is PIPENV_SHELL (read via
        # get_from_env("SHELL", ...) above). It is stored internally as
        # PIPENV_SHELL_EXPLICIT because the attribute name ``PIPENV_SHELL`` is
        # used for the auto-detected fallback (from SHELL/PYENV_SHELL/COMSPEC,
        # see below). The split is intentional: explicit user configuration
        # takes precedence over shell detection. The user-facing variable name
        # is part of the public interface and must not be renamed.

        self.PIPENV_SHELL_FANCY = bool(get_from_env("SHELL_FANCY"))
        """If set, always use fancy mode when invoking ``pipenv shell``.

        Default is to use the compatibility shell if possible.
        """

        self.PIPENV_TIMEOUT = _int_from_env(
            "TIMEOUT", default=120, check_for_negation=False
        )
        """Max number of seconds Pipenv will wait for virtualenv creation to complete.

        Default is 120 seconds, an arbitrary number that seems to work.
        """

        self.PIPENV_REQUESTS_TIMEOUT = _int_from_env(
            "REQUESTS_TIMEOUT", default=10, check_for_negation=False
        )
        """Timeout setting for requests.

        Default is 10 seconds.

        For more information on the role of Timeout in Requests, see
        [Requests docs](https://requests.readthedocs.io/en/latest/user/advanced/#timeouts).
        """

        self.PIPENV_VENV_IN_RAM = get_from_env("VENV_IN_RAM", default=False)
        """Use a disposable virtualenv on an existing Linux tmpfs."""

        self.PIPENV_COMPILE_BYTECODE = os.environ.get("PIPENV_COMPILE_BYTECODE")
        """Override the Pipfile compile_bytecode setting (eager or deferred)."""

        self.PIPENV_VENV_IN_PROJECT = get_from_env("VENV_IN_PROJECT")
        """ When set True, will create or use the ``.venv`` in your project directory.
        When Set False, will ignore the .venv in your project directory even if it exists.
        If unset (default), will use the .venv of project directory should it exist, otherwise
        will create new virtual environments in a global location.
        """

        self.PIPENV_VERBOSE = bool(get_from_env("VERBOSE", check_for_negation=False))
        """If set, makes Pipenv more wordy.

        Default is unset, for normal verbosity. This takes precedence over
        ``PIPENV_QUIET``.
        """

        self.PIPENV_YES = bool(get_from_env("YES"))
        """If set, Pipenv automatically assumes "yes" at all prompts.

        Default is to prompt the user for an answer if the current command line session
        if interactive.
        """

        self.PIPENV_SKIP_LOCK = bool(get_from_env("SKIP_LOCK"))
        """If set, Pipenv won't lock dependencies automatically.

        This might be desirable if a project has large number of dependencies,
        because locking is an inherently slow operation.

        Default is to lock dependencies and update ``Pipfile.lock`` on each run.

        Usage: `export PIPENV_SKIP_LOCK=true` OR `export PIPENV_SKIP_LOCK=1` to skip automatic locking

        NOTE: This only affects the ``install`` and ``uninstall`` commands.
        """

        self.PIP_EXISTS_ACTION = get_from_env(
            "EXISTS_ACTION", prefix="PIP", check_for_negation=False, default="w"
        )
        """Specifies the value for pip's --exists-action option

        Defaults to ``(w)ipe``
        """

        self.PIPENV_BREAK_SYSTEM_PACKAGES = bool(
            get_from_env("BREAK_SYSTEM_PACKAGES", check_for_negation=False)
        )
        """If set, passes ``--break-system-packages`` to pip when using ``--system``.

        This is needed on PEP 668 compliant distributions (e.g. Ubuntu 23.04+,
        Debian 12+) where pip refuses to install packages into the system
        site-packages without this flag.

        Default is unset.  Can also be enabled by setting the standard
        ``PIP_BREAK_SYSTEM_PACKAGES=1`` environment variable.
        """

        self.PIPENV_RESOLVE_VCS = bool(get_from_env("RESOLVE_VCS", default=True))
        """Tells Pipenv whether to resolve all VCS dependencies in full.

        As of Pipenv 2018.11.26, only editable VCS dependencies were resolved in full.
        To retain this behavior and avoid handling any conflicts that arise from the new
        approach, you may disable this.
        """

        self.PIPENV_CUSTOM_VENV_NAME = get_from_env(
            "CUSTOM_VENV_NAME", check_for_negation=False
        )
        """Tells Pipenv whether to name the venv something other than the default dir name."""

        self.PIPENV_VIRTUALENV_CREATOR = get_from_env(
            "VIRTUALENV_CREATOR", check_for_negation=False
        )
        """Tells Pipenv to use the virtualenv --creator= argument with the user specified value."""

        self.PIPENV_VIRTUALENV_COPIES = get_from_env(
            "VIRTUALENV_COPIES", check_for_negation=True
        )
        """Tells Pipenv to use the virtualenv --copies to prevent symlinks when specified as Truthy."""

        self.PIPENV_KEYRING_PROVIDER = get_from_env(
            "KEYRING_PROVIDER", check_for_negation=False
        )
        """If set, tells pipenv which keyring provider to use for credentials lookup.

        Accepts: ``auto``, ``disabled``, ``import``, ``subprocess``.
        When set to ``import`` or ``subprocess``, keyring credentials will be
        used even when pip input is disabled (the default).
        Default is unset, which lets pip use its own default (``auto``).
        """

        self.PIPENV_PYUP_API_KEY = get_from_env("PYUP_API_KEY", check_for_negation=False)

        # Internal, support running in a different Python from sys.executable.
        self.PIPENV_PYTHON = get_from_env("PYTHON", check_for_negation=False)

        # Internal, overwrite all index functionality.
        self.PIPENV_TEST_INDEX = get_from_env("TEST_INDEX", check_for_negation=False)

        # Internal, for testing the resolver without using subprocess
        self.PIPENV_RESOLVER_PARENT_PYTHON = get_from_env("RESOLVER_PARENT_PYTHON")

        # T_F.5: pluggable resolver backend selection.
        #
        # ``PIPENV_RESOLVER`` selects which resolver backend pipenv
        # dispatches to.  The precedence chain is:
        #
        #     CLI ``--resolver NAME`` > ``PIPENV_RESOLVER`` env var >
        #     ``[pipenv] resolver`` in Pipfile > default (``"pip"``).
        #
        # T_F.5 in this PR is scaffolding only (see the maintainer
        # sign-off in ``docs/dev/initiative-f-backends-design.md``,
        # 2026-05-12).  The only backend shipped is ``"pip"``; selecting
        # an unknown backend yields a structured ``InternalError``
        # response with a clear message.  Future releases will register
        # additional backends.
        self.PIPENV_RESOLVER = get_from_env("RESOLVER", check_for_negation=False)

        _resolver_timeout_raw = get_from_env(
            "RESOLVER_TIMEOUT_S", check_for_negation=False, default=1800
        )
        try:
            _resolver_timeout = int(_resolver_timeout_raw)
            if _resolver_timeout <= 0:
                _resolver_timeout = 1800
        except (TypeError, ValueError):
            _resolver_timeout = 1800
        self.PIPENV_RESOLVER_TIMEOUT_S = _resolver_timeout
        """Maximum number of seconds Pipenv will wait for the resolver subprocess
        to finish before killing it and surfacing a recoverable error.

        Default is 1800 seconds (30 minutes), which is intentionally generous so
        normal resolutions complete with margin. A stuck/hung mirror or pip
        download that would previously hang forever now fails after this
        interval with a clear error naming this variable so users with
        legitimately large resolutions can extend it.

        If the environment variable is set to a non-positive or non-integer
        value, the default is used.
        """

        # Internal, tells Pipenv about the surrounding environment.
        self.PIPENV_USE_SYSTEM = False
        self.PIPENV_VIRTUALENV = None
        if "PIPENV_ACTIVE" not in os.environ and not self.PIPENV_IGNORE_VIRTUALENVS:
            self.PIPENV_VIRTUALENV = os.environ.get("VIRTUAL_ENV")

        # Internal, tells Pipenv to skip case-checking (slow internet connections).
        # This is currently always set to True for performance reasons.
        self.PIPENV_SKIP_VALIDATION = True

        # Internal, the default shell to use if shell detection fails.
        self.PIPENV_SHELL = (
            os.environ.get("SHELL")
            or os.environ.get("PYENV_SHELL")
            or os.environ.get("COMSPEC")
        )

        # Internal, consolidated verbosity representation as an integer. The default
        # level is 0, increased for wordiness and decreased for terseness.
        try:
            self.PIPENV_VERBOSITY = int(get_from_env("VERBOSITY"))
        except (ValueError, TypeError):
            if self.PIPENV_VERBOSE:
                self.PIPENV_VERBOSITY = 1
            elif self.PIPENV_QUIET:
                self.PIPENV_VERBOSITY = -1
            else:
                self.PIPENV_VERBOSITY = 0
        del self.PIPENV_QUIET
        del self.PIPENV_VERBOSE

    def is_verbose(self, threshold=1):
        return threshold <= self.PIPENV_VERBOSITY

    def is_quiet(self, threshold=-1):
        return threshold >= self.PIPENV_VERBOSITY


def is_in_virtualenv() -> bool:
    """
    Check virtualenv membership dynamically

    :return: True or False depending on whether we are in a regular virtualenv or not
    :rtype: bool
    """
    pipenv_active = is_env_truthy("PIPENV_ACTIVE")
    virtual_env = bool(os.getenv("VIRTUAL_ENV"))
    ignore_virtualenvs = bool(get_from_env("IGNORE_VIRTUALENVS"))
    return virtual_env and not (pipenv_active or ignore_virtualenvs)


PIPENV_SPINNER_FAIL_TEXT = "✘ {0}" if not PIPENV_HIDE_EMOJIS else "{0}"
PIPENV_SPINNER_OK_TEXT = "✔ {0}" if not PIPENV_HIDE_EMOJIS else "{0}"
