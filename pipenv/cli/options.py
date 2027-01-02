import argparse
import os
import re
from pathlib import Path
from typing import NoReturn

# Use SUPPRESS as default for options shared between the root parser and
# subparsers.  This prevents subparser defaults from overwriting values
# already parsed by the root parser (e.g. ``pipenv --python 3.11 sync``).
_SHARED_DEFAULT = argparse.SUPPRESS


def parse_categories(value):
    from pipenv.utils.dependencies import parse_categories as parse

    return parse(value)


class State:
    def __init__(self, chdir=True):
        from pipenv.project import Project

        self.index = None
        self.verbose = False
        self.quiet = False
        self.pypi_mirror = None
        self.python = None
        self.site_packages = None
        self.clear = False
        self.system = False
        # T_F.5: ``--resolver NAME`` selection.  ``None`` is the
        # "not specified on the CLI" sentinel that lets the dispatcher
        # in ``pipenv.resolver.core`` fall through to PIPENV_RESOLVER /
        # [pipenv] resolver / default.
        self.resolver = None
        # ``run`` must execute in the caller's cwd, so it opts out of
        # chdir'ing into the project directory. Every other command chdirs.
        self.project = Project(chdir=chdir)
        self.installstate = InstallState()
        self.lockoptions = LockOptions()


class InstallState:
    def __init__(self):
        self.dev = False
        self.pre = False
        self.ignore_pipfile = False
        self.code = False
        self.requirementstxt = None
        self.deploy = False
        self.packages = []
        self.editables = []
        self.extra_pip_args = []
        self.config_settings = []
        self.categories = []
        self.extras = None
        self.skip_lock = False
        self.all_categories = False
        self.groups = []
        self.optionals = []
        self.extras = None


class LockOptions:
    def __init__(self):
        self.dev_only = False


def setup_verbosity(state, value):
    if not value:
        return
    state.project.s.PIPENV_VERBOSITY = value


def validate_python_path(value):
    if isinstance(value, (str, bytes)):
        path = Path(value)
        if path.is_absolute() and not path.is_file():
            raise ValueError(f"Expected Python at path {value} does not exist")
    return value


def validate_bool_or_none(value):
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    from pipenv.utils.shell import env_to_bool

    try:
        return env_to_bool(str(value))
    except ValueError:
        return bool(value)


def validate_pypi_mirror(value):
    from pipenv.utils.internet import is_valid_url

    if value and not is_valid_url(value):
        raise ValueError(f"Invalid PyPI mirror URL: {value}")
    return value


# ── Argument-adder functions (argparse) ──────────────────────────────────────

# ── Individual argument-adder functions ──────────────────────────────────────


def _add_index_option(p):
    p.add_argument(
        "-i",
        "--index",
        dest="index",
        default=None,
        metavar="URL",
        help="Specify target package index by url or index name from Pipfile.",
    )


def _add_editable_option(p):
    p.add_argument(
        "-e",
        "--editable",
        dest="editables",
        action="append",
        default=None,
        metavar="PATH",
        help="An editable Python package URL or path.",
    )


def _add_ignore_pipfile_option(p):
    p.add_argument(
        "--ignore-pipfile",
        dest="ignore_pipfile",
        action="store_true",
        default=None,
        help="Ignore Pipfile when installing, using the Pipfile.lock.",
    )


def _add_dev_option(p, help_text="Install both develop and default packages."):
    p.add_argument(
        "--dev", "-d", dest="dev", action="store_true", default=None, help=help_text
    )


def _add_categories_option(p):
    p.add_argument(
        "--categories",
        dest="categories",
        default=None,
        help="Space/comma-separated list of dependency categories.",
    )


def _add_extras_option(p):
    p.add_argument(
        "--extras",
        dest="extras",
        default=None,
        help="Install optional extra categories alongside default packages.",
    )


_EXIT_CODES_HELP = (
    "Exit codes: 0 ok, 1 check failed (violations), "
    "2 usage error or incomplete evaluation."
)


def _add_audit_subparser(subs):
    # ── audit ─────────────────────────────────────────────────────────────────
    p = subs.add_parser(
        "audit",
        add_help=False,
        help="Audit packages for security vulnerabilities using pip-audit.",
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    p.add_argument(
        "--output",
        "-f",
        dest="output",
        choices=["columns", "json", "cyclonedx-json", "cyclonedx-xml", "markdown"],
        default="columns",
    )
    p.add_argument(
        "--vulnerability-service",
        "-s",
        dest="vulnerability_service",
        choices=["pypi", "osv"],
        default="pypi",
    )
    p.add_argument(
        "--ignore",
        "--ignore-vuln",
        "-i",
        dest="ignore",
        action="append",
        help="Ignore an advisory ID or alias (repeatable).",
    )
    p.add_argument(
        "--fix",
        action="store_true",
        help="Fix installed packages, or re-lock and verify the full lock with --locked.",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview remediation without applying it (requires --fix).",
    )
    p.add_argument("--strict", dest="strict", action="store_true", default=False)
    p.add_argument(
        "--skip-editable", dest="skip_editable", action="store_true", default=False
    )
    p.add_argument(
        "--no-deps",
        "--disable-pip",
        dest="no_deps",
        action="store_true",
        help="With --locked, omit hashes unless --require-hashes is set.",
    )
    p.add_argument(
        "--require-hashes",
        action="store_true",
        help="Require hashes for every selected lock entry.",
    )
    p.add_argument(
        "--lockfile",
        dest="lockfile",
        default=None,
        metavar="PATH",
        help=(
            "Audit this lock file (Pipfile.lock or pylock.toml) instead of the "
            "project lock. Works without a project and takes precedence over "
            "--locked; pip-audit is probed with this interpreter and is not "
            "auto-installed; the pipenv audit-ignore config is not read "
            "when no project exists. " + _EXIT_CODES_HELP
        ),
    )
    _add_categories_option(p)
    p.add_argument("--local", dest="local", action="store_true", default=False)
    p.add_argument("--desc", dest="desc", action="store_true", default=False)
    p.add_argument("--aliases", dest="aliases", action="store_true", default=False)
    p.add_argument("--output-file", "-o", dest="output_file", default=None)
    p.add_argument(
        "--locked",
        action="store_true",
        help="Audit all lock categories and project pylock extras, "
        "or only the categories selected by --categories.",
    )
    _add_common_options(p)
    _add_system_option(p)


def _add_verify_subparser(subs):
    p = subs.add_parser(
        "verify", add_help=False, help="Verify the hash in Pipfile.lock is up-to-date."
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    p.add_argument(
        "--artifacts",
        dest="artifacts",
        default=None,
        metavar="DIR",
        help=(
            "Verify the wheelhouse directory DIR (top level only) against the "
            "lock instead of checking the Pipfile.lock hash. Requires --lockfile "
            "outside a project. " + _EXIT_CODES_HELP
        ),
    )
    _add_lock_selection_options(p)
    p.add_argument(
        "--strict",
        dest="strict",
        action="store_true",
        default=False,
        help=(
            "Exit 2 (and report no pass) when any locked entry has "
            "unverifiable evidence; unrelated/invalid wheelhouse files also fail. "
            + _EXIT_CODES_HELP
        ),
    )
    _add_supply_chain_policy_options(p)


def _add_sbom_subparser(subs):
    p = subs.add_parser(
        "sbom",
        add_help=False,
        help="Emit a CycloneDX JSON SBOM of the locked dependencies.",
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    _add_lock_selection_options(p)
    p.add_argument(
        "--output-file",
        dest="output_file",
        default=None,
        metavar="PATH",
        help=(
            "Write the SBOM to PATH atomically instead of stdout; on any "
            "failure no file is created or overwritten. " + _EXIT_CODES_HELP
        ),
    )
    p.add_argument(
        "--strict",
        dest="strict",
        action="store_true",
        default=False,
        help=(
            "Emit nothing and exit 2 when any locked entry has unverifiable "
            "evidence. " + _EXIT_CODES_HELP
        ),
    )
    _add_supply_chain_policy_options(p)


def _add_attest_subparser(subs):
    p = subs.add_parser(
        "attest",
        add_help=False,
        help="Verify PEP 740 attestations for local wheels/sdists against a simple index.",
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    p.add_argument(
        "paths",
        nargs="*",
        metavar="PATH",
        help="Wheel or sdist file(s) to verify.",
    )
    p.add_argument(
        "--publisher",
        dest="publisher",
        default=None,
        metavar="URI",
        help=(
            "Expected signing identity URI, e.g. a GitHub Actions workflow URI "
            "(https://github.com/OWNER/REPO/.github/workflows/release.yml@refs/heads/main) "
            "or a GitLab.com CI URI "
            "(https://gitlab.com/GROUP/PROJECT//.gitlab-ci.yml@refs/tags/v1.0). "
            "Overrides any identity recorded in pylock.toml; if omitted, Pipenv "
            "reads [[packages.attestation-identities]] from pylock.toml. "
            + _EXIT_CODES_HELP
        ),
    )
    p.add_argument(
        "--lockfile",
        dest="lockfile",
        default=None,
        metavar="PATH",
        help=(
            "Path to pylock.toml containing recorded attestation-identities "
            "(used when --publisher is omitted)."
        ),
    )
    p.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit a JSON report on stdout.",
    )
    p.add_argument(
        "--require-attestation",
        action="store_true",
        help="Exit 1 unless every artifact has a verified publisher attestation.",
    )
    p.add_argument(
        "--strict",
        "--require-slsa",
        dest="strict",
        action="store_true",
        default=False,
        help=(
            "Exit 1 when any file is absent or unverified, and require at "
            "least one verified SLSA provenance attestation per file. " + _EXIT_CODES_HELP
        ),
    )
    p.add_argument(
        "--repository",
        dest="repository",
        default="https://pypi.org/simple",
        metavar="URL",
        help=(
            "Simple repository index root to query "
            "(default: https://pypi.org/simple). " + _EXIT_CODES_HELP
        ),
    )


def _add_lock_selection_options(p):
    p.add_argument(
        "--lockfile",
        dest="lockfile",
        default=None,
        metavar="PATH",
        help=(
            "Read this lock file (Pipfile.lock or pylock.toml) instead of the "
            "project lock; works without a project. " + _EXIT_CODES_HELP
        ),
    )
    p.add_argument(
        "--target-python",
        metavar="PATH",
        help="Interpreter for marker and wheel compatibility checks.",
    )
    selection = p.add_mutually_exclusive_group()
    selection.add_argument(
        "--all-groups",
        action="store_true",
        help="Include all dependency groups instead of the lock defaults.",
    )
    selection.add_argument(
        "--categories",
        dest="categories",
        default=None,
        help=("Space/comma-separated list of dependency categories. " + _EXIT_CODES_HELP),
    )
    p.add_argument(
        "--extras",
        dest="extras",
        default=None,
        metavar="EXTRAS",
        help=("Comma/space-separated list of extras to select. " + _EXIT_CODES_HELP),
    )


def _add_supply_chain_policy_options(p):
    p.add_argument(
        "--allow-source",
        dest="allow_source",
        action="append",
        default=None,
        metavar="SOURCE",
        help=(
            "Allow a package source as 'scheme://host' plus an optional "
            "path prefix (repeatable); overrides the configured allow-source list. "
            + _EXIT_CODES_HELP
        ),
    )
    p.add_argument(
        "--require-immutable-refs",
        dest="require_immutable_refs",
        action="store_true",
        default=None,
        help=(
            "Require VCS references to be full commit SHAs; branch and tag "
            "refs are treated as mutable. " + _EXIT_CODES_HELP
        ),
    )
    p.add_argument(
        "--require-hashes",
        dest="require_hashes",
        action="store_true",
        default=None,
        help=(
            "Require a usable recorded digest (sha256/sha384/sha512) for "
            "every recorded artifact. " + _EXIT_CODES_HELP
        ),
    )


def _add_all_categories_option(p):
    p.add_argument(
        "--all",
        dest="all_categories",
        action="store_true",
        default=None,
        help="Install packages from all categories defined in the Pipfile.",
    )


def _add_pre_option(p):
    p.add_argument(
        "--pre",
        dest="pre",
        action="store_true",
        default=None,
        help="Allow pre-releases.",
    )


def _add_package_arg(p):
    p.add_argument("packages", nargs="*", default=[], help="Package(s) to operate on.")


def _add_extra_pip_args(p):
    p.add_argument(
        "--extra-pip-args",
        dest="extra_pip_args",
        default=None,
        help="Additional arguments passed directly to pip.",
    )


def _add_config_settings_option(p):
    p.add_argument(
        "--config-settings",
        dest="config_settings",
        action="append",
        default=None,
        metavar="KEY=VALUE",
        help="Pass a build-backend configuration setting to pip for this package.",
    )


def _add_python_option(p):
    p.add_argument(
        "--python",
        dest="python",
        default=_SHARED_DEFAULT,
        help="Specify which version of Python virtualenv should use.",
    )


def _add_pypi_mirror_option(p):
    p.add_argument(
        "--pypi-mirror",
        dest="pypi_mirror",
        default=_SHARED_DEFAULT,
        help="Specify a PyPI mirror.",
    )


def _add_verbose_option(p):
    p.add_argument(
        "--verbose",
        "-v",
        dest="verbose",
        action="store_true",
        default=_SHARED_DEFAULT,
        help="Verbose mode.",
    )


def _add_quiet_option(p):
    p.add_argument(
        "--quiet",
        "-q",
        dest="quiet",
        action="store_true",
        default=_SHARED_DEFAULT,
        help="Quiet mode.",
    )


def _add_site_packages_option(p):
    grp = p.add_mutually_exclusive_group()
    grp.add_argument(
        "--site-packages",
        dest="site_packages",
        action="store_true",
        default=_SHARED_DEFAULT,
        help="Enable site-packages for the virtualenv.",
    )
    grp.add_argument(
        "--no-site-packages",
        dest="site_packages",
        action="store_false",
        default=_SHARED_DEFAULT,
        help="Disable site-packages for the virtualenv.",
    )


def _add_clear_option(p):
    p.add_argument(
        "--clear",
        dest="clear",
        action="store_true",
        default=_SHARED_DEFAULT,
        help="Clears caches (pipenv, pip).",
    )


def _add_system_option(p):
    p.add_argument(
        "--system",
        dest="system",
        action="store_true",
        default=_SHARED_DEFAULT,
        help="System pip management.",
    )


def _add_requirementstxt_option(p):
    p.add_argument(
        "--requirements",
        "-r",
        dest="requirementstxt",
        default=None,
        metavar="FILE",
        help="Import a requirements.txt file.",
    )


def _add_dev_only_flag(p):
    p.add_argument(
        "--dev-only",
        dest="dev_only",
        action="store_true",
        default=None,
        help="Emit development dependencies *only* (overrides --dev).",
    )


def _add_deploy_option(p):
    p.add_argument(
        "--deploy",
        dest="deploy",
        action="store_true",
        default=None,
        help="Abort if the Pipfile.lock is out-of-date, or Python version is wrong.",
    )


def _add_lock_only_option(p):
    p.add_argument(
        "--lock-only",
        dest="lock_only",
        action="store_true",
        default=None,
        help="Only update lock file (specifiers not added to Pipfile).",
    )


def _add_skip_lock_option(p):
    p.add_argument(
        "--skip-lock",
        dest="skip_lock",
        action="store_true",
        default=None,
        help="Install from Pipfile bypassing lock mechanisms.",
    )


def _add_resolver_option(p):
    p.add_argument(
        "--resolver",
        dest="resolver",
        default=None,
        metavar="NAME",
        help=(
            "Select the resolver backend. Overrides PIPENV_RESOLVER and "
            "the Pipfile's resolver setting."
        ),
    )


def _add_backend_option(p):
    """Select a registered backend on ``pipenv lock``."""
    p.add_argument(
        "--backend",
        dest="backend",
        choices=("pip", "pure-python", "uv"),
        default=None,
        help=(
            "Select the resolver backend. Overrides --resolver, "
            "PIPENV_RESOLVER, and the Pipfile's resolver setting. "
            "The default backend is 'pure-python'."
        ),
    )


# ── Option group composers ────────────────────────────────────────────────────


def _add_common_options(p):
    _add_pypi_mirror_option(p)
    _add_verbose_option(p)
    _add_quiet_option(p)
    _add_clear_option(p)
    _add_python_option(p)


def _add_general_options(p):
    _add_common_options(p)
    _add_site_packages_option(p)


def _add_install_base_options(p):
    _add_common_options(p)
    _add_pre_option(p)
    _add_extra_pip_args(p)
    _add_resolver_option(p)


def _add_sync_options(p):
    _add_install_base_options(p)
    _add_dev_option(p)
    _add_categories_option(p)
    _add_extras_option(p)
    _add_all_categories_option(p)


def _add_group_optional_options(p):
    # ``upgrade``/``update`` compose both the install options and the upgrade
    # options, so make the helper idempotent.
    if "--group" in getattr(p, "_option_string_actions", {}):
        return
    p.add_argument(
        "--group",
        dest="groups",
        action="append",
        default=[],
        metavar="NAME",
        help="Dependency group to operate on (repeatable). Only valid for "
        "pyproject.toml-backed projects; writes to the dependency-groups "
        "table. Mutually exclusive with --optional, --dev and --extras.",
    )
    p.add_argument(
        "--optional",
        dest="optionals",
        action="append",
        default=[],
        metavar="NAME",
        help="Optional dependencies to operate on (repeatable). Only valid for "
        "pyproject.toml-backed projects; writes to the "
        "optional-dependencies table of project. Mutually exclusive with --group "
        "and with --dev/--extras.",
    )


def _add_install_options(p):
    _add_sync_options(p)
    _add_config_settings_option(p)
    _add_index_option(p)
    _add_requirementstxt_option(p)
    _add_ignore_pipfile_option(p)
    _add_editable_option(p)
    _add_package_arg(p)
    _add_skip_lock_option(p)
    _add_group_optional_options(p)


def _add_lock_options(p):
    _add_install_base_options(p)
    _add_dev_option(p, help_text="Generate both develop and default requirements.")
    _add_dev_only_flag(p)
    _add_categories_option(p)
    # T_PLUMBING (Initiative G phase 3): constrained backend selector.
    # ``--backend pure-python`` routes through PurePythonBackend; the
    # default ``--backend pip`` (or no flag at all) preserves
    # byte-identical pre-T_PLUMBING behaviour.
    _add_backend_option(p)


def _add_uninstall_options(p):
    _add_install_base_options(p)
    _add_categories_option(p)
    _add_extras_option(p)
    _add_dev_option(p, help_text="Uninstall packages from dev-packages.")
    _add_editable_option(p)
    _add_package_arg(p)
    _add_skip_lock_option(p)
    _add_group_optional_options(p)


def _add_upgrade_options(p):
    _add_lock_only_option(p)
    _add_group_optional_options(p)


def _add_pylock_subparser(subs):
    p = subs.add_parser(
        "pylock", add_help=False, help="Manage PEP 751 pylock.toml files."
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    p.add_argument("--generate", action="store_true", default=False)
    p.add_argument(
        "--from-pyproject", dest="from_pyproject", action="store_true", default=False
    )
    p.add_argument("--validate", action="store_true", default=False)
    p.add_argument("--output", "-o", dest="output", default=None)
    p.add_argument("--dev-groups", dest="dev_groups", default="dev")
    _add_common_options(p)


def _add_build_subparser(subs):
    """Add the ``build`` subparser (see the ``build`` CLI surface in the plan)."""
    p = subs.add_parser(
        "build",
        add_help=False,
        help="Build source and wheel distributions for the project.",
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    p.add_argument(
        "--wheel-only",
        dest="wheel_only",
        action="store_true",
        default=False,
        help="Build only a wheel (mutually exclusive with --sdist-only).",
    )
    p.add_argument(
        "--sdist-only",
        dest="sdist_only",
        action="store_true",
        default=False,
        help="Build only an sdist (mutually exclusive with --wheel-only).",
    )
    p.add_argument(
        "--outdir",
        dest="outdir",
        default="dist",
        metavar="DIR",
        help="Directory to write built distributions to (default: dist).",
    )
    p.add_argument(
        "--no-isolation",
        dest="no_isolation",
        action="store_true",
        default=False,
        help="Build without isolation (pass --no-isolation to the build backend).",
    )
    p.add_argument(
        "--json",
        dest="json",
        action="store_true",
        default=False,
        help="Emit the result as JSON on stdout.",
    )


def _add_publish_subparser(subs):
    """Add the ``publish`` subparser (see the ``publish`` CLI surface in the plan)."""
    p = subs.add_parser(
        "publish",
        add_help=False,
        help="Upload distributions to a package index.",
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    p.add_argument(
        "paths",
        nargs="*",
        default=[],
        metavar="PATH",
        help="Distribution files to upload. With no paths, the saved build "
        "selection is used.",
    )
    p.add_argument(
        "--repository",
        dest="repository",
        default=None,
        metavar="NAME",
        help="Named repository from the twine configuration (e.g. pypi, "
        "testpypi), or a named section in .pypirc "
        "(mutually exclusive with --repository-url).",
    )
    p.add_argument(
        "--repository-url",
        dest="repository_url",
        default=None,
        metavar="URL",
        help="Direct URL of the repository to upload to "
        "(mutually exclusive with --repository).",
    )
    p.add_argument(
        "--config-file",
        dest="config_file",
        default=None,
        metavar="PATH",
        help="Path to a twine configuration file (default: ~/.pypirc).",
    )
    p.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        default=False,
        help="Check the distributions without uploading them.",
    )
    p.add_argument(
        "--skip-existing",
        dest="skip_existing",
        action="store_true",
        default=False,
        help="Skip files that already exist on the index (PyPI/TestPyPI only).",
    )
    p.add_argument(
        "--non-interactive",
        dest="non_interactive",
        action="store_true",
        default=False,
        help="Never prompt; fail instead of asking for confirmation or credentials.",
    )
    p.add_argument(
        "--build",
        dest="build",
        action="store_true",
        default=False,
        help="Build the project first, then publish the built distributions.",
    )
    p.add_argument(
        "--json",
        dest="json",
        action="store_true",
        default=False,
        help="Emit the result as JSON on stdout.",
    )


# ── PIPENV_ environment variable overlay ─────────────────────────────────────

# Destination names for boolean (store_true) arguments — needed to apply the
# right type conversion when reading PIPENV_* env vars.
_BOOL_DESTS = frozenset(
    {
        "verbose",
        "quiet",
        "clear",
        "system",
        "site_packages",
        "dev",
        "pre",
        "ignore_pipfile",
        "deploy",
        "lock_only",
        "skip_lock",
        "dev_only",
        "all_categories",
    }
)

# Destinations that use a non-standard env var name.
_EXPLICIT_ENV_VARS = {
    "index": "PIP_INDEX_URL",
    "skip_lock": "PIPENV_SKIP_LOCK",
}


def apply_env_vars(namespace):
    """Overlay PIPENV_* environment variables onto a parsed argparse Namespace.

    For each attribute still set to None (not explicitly provided on the CLI),
    check for a corresponding ``PIPENV_<DEST>`` environment variable and apply
    it.  This replicates click's ``auto_envvar_prefix="PIPENV"`` behaviour.
    """
    from pipenv.utils.shell import env_to_bool

    for dest in vars(namespace):
        if getattr(namespace, dest) is not None:
            continue  # CLI value takes precedence

        if dest == "python":
            # PIPENV_PYTHON selects the Python of new virtualenvs, see
            # ensure_python(). Given as --python, it would replace existing ones.
            continue

        env_key = _EXPLICIT_ENV_VARS.get(dest, f"PIPENV_{dest.upper()}")
        raw = os.environ.get(env_key)
        if raw is None:
            continue

        if dest in _BOOL_DESTS:
            try:
                setattr(namespace, dest, env_to_bool(raw))
            except ValueError:
                pass  # Ignore malformed boolean overrides and keep the default.
        else:
            setattr(namespace, dest, raw)


# ── Main parser factory ───────────────────────────────────────────────────────


class _RunCommand(argparse.Action):
    """Keep the command and its arguments together so argparse preserves '--'."""

    def __call__(self, parser, namespace, values, option_string=None):
        # Only a separator before the command belongs to Pipenv.
        if values and values[0] == "--":
            values = values[1:]
        namespace.run_command = values[0] if values else None
        namespace.run_args = values[1:]


class _PipenvArgumentParser(argparse.ArgumentParser):
    """ArgumentParser subclass that appends 'Did you mean …?' suggestions
    when the user types an unrecognised subcommand name."""

    def error(self, message: str) -> NoReturn:
        import difflib

        m = re.search(r"invalid choice: '([^']+)'", message)
        if m:
            attempted = m.group(1)
            # Collect known subcommand names from the registered choices.
            known: list[str] = []
            for action in self._actions:
                if isinstance(action, argparse._SubParsersAction):
                    known = list(action.choices)
                    break
            suggestions = difflib.get_close_matches(attempted, known, n=1, cutoff=0.6)
            if suggestions:
                message += f"  Did you mean '{suggestions[0]}'?"
        super().error(message)


def _add_migrate_parser(subs):
    p = subs.add_parser(
        "migrate",
        add_help=False,
        help="Convert Pipfile projects to pyproject.toml and pylock.toml.",
    )
    p.add_argument("-h", "--help", action="store_true")
    p.add_argument(
        "--dry-run", action="store_true", help="Validate without changing project files."
    )
    p.add_argument(
        "--keep-legacy", action="store_true", help="Leave the original files active."
    )


def _add_scripts_parser(subs):
    p = subs.add_parser(
        "scripts", add_help=False, help="List scripts in current environment config."
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    _add_common_options(p)


def _add_init_package_options(p):
    """Flags for ``pipenv init --package`` (scaffolded package, not a plain manifest)."""
    p.add_argument(
        "--package",
        dest="package",
        action="store_true",
        default=False,
        help="Scaffold this directory as a distributable package instead of "
        "writing a plain pyproject.toml.",
    )
    p.add_argument(
        "--name",
        dest="name",
        default=None,
        help="Name of the package to scaffold (default: prompted or derived).",
    )
    p.add_argument(
        "--import-name",
        dest="import_name",
        default=None,
        metavar="NAME",
        help="Import package name (default: derived from NAME).",
    )
    p.add_argument(
        "--backend",
        dest="backend",
        choices=["setuptools", "hatchling"],
        default=None,
        help="Build backend for the package (default: keep or derive the existing one).",
    )
    p.add_argument(
        "--requires-python",
        dest="requires_python",
        default=None,
        metavar="SPEC",
        help="requires-python specifier for the package (e.g. '>=3.9').",
    )
    p.add_argument(
        "--non-interactive",
        dest="non_interactive",
        action="store_true",
        default=False,
        help="Do not prompt; all inputs must be provided via flags.",
    )


def _add_new_version_subparsers(subs):
    _add_new_subparser(subs)
    _add_version_subparser(subs)


def _add_new_subparser(subs):
    p = subs.add_parser(
        "new",
        add_help=False,
        help="Scaffold a new project (application or library).",
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    p.add_argument(
        "name",
        metavar="NAME",
        nargs="?",
        default=None,
        help="Name of the project to scaffold.",
    )
    p.add_argument(
        "--app",
        dest="app",
        action="store_true",
        default=False,
        help="Scaffold an application (dependency-group based, no distribution metadata)",
    )
    p.add_argument(
        "--backend",
        dest="backend",
        choices=["setuptools", "hatchling"],
        default=None,
        help="Build backend for a library project (default: setuptools when not given).",
    )
    p.add_argument(
        "--import-name",
        dest="import_name",
        default=None,
        metavar="NAME",
        help="Import package name (default: derived from NAME).",
    )
    p.add_argument(
        "--requires-python",
        dest="requires_python",
        default=None,
        metavar="SPEC",
        help="requires-python specifier for the project (e.g. '>=3.9').",
    )
    p.add_argument(
        "--yes",
        dest="yes",
        action="store_true",
        default=False,
        help="Accept all defaults without prompting.",
    )
    return p


def _add_version_subparser(subs):
    p = subs.add_parser(
        "version",
        add_help=False,
        help="Show or set the project version from pyproject.toml.",
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    p.add_argument(
        "kind",
        nargs="?",
        default="",
        metavar="KIND",
        help="'patch', 'minor', 'major', or an explicit version string. "
        "Omit to show the current version.",
    )
    return p


def _add_init_parser(subs):
    p = subs.add_parser(
        "init",
        add_help=False,
        help="Create a pyproject.toml for a new project, prompting for its settings.",
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    p.add_argument(
        "-y",
        "--yes",
        dest="yes",
        action="store_true",
        default=False,
        help="Accept all defaults without prompting.",
    )
    p.add_argument(
        "--install",
        dest="install",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Create the virtualenv and lock after writing the manifest "
        "(default: ask; off with --yes).",
    )
    _add_init_package_options(p)
    _add_common_options(p)


def build_parser():
    """Build and return the top-level ArgumentParser for pipenv.

    This is the argparse replacement for the click ``@group`` + ``@command``
    structure in cli/command.py.  Command implementations are wired up in
    Phase 3.
    """
    from pipenv.__version__ import __version__

    parser = _PipenvArgumentParser(
        prog="pipenv",
        description="Python Development Workflow for Humans.",
        add_help=False,
    )

    # Root-level flags (replaces the cli() group body)
    parser.add_argument(
        "-h",
        "--help",
        dest="help",
        action="store_true",
        default=False,
        help="Show this message and exit.",
    )
    parser.add_argument(
        "--version", action="version", version=f"pipenv, version {__version__}"
    )
    parser.add_argument(
        "--where",
        action="store_true",
        default=False,
        help="Output project home information.",
    )
    parser.add_argument(
        "--venv",
        action="store_true",
        default=False,
        help="Output virtualenv information.",
    )
    parser.add_argument(
        "--py",
        action="store_true",
        default=False,
        help="Output Python interpreter information.",
    )
    parser.add_argument(
        "--envs",
        action="store_true",
        default=False,
        help="Output Environment Variable options.",
    )
    parser.add_argument(
        "--rm",
        action="store_true",
        default=False,
        help="Remove the virtualenv. [deprecated: use `pipenv remove`]",
    )
    parser.add_argument(
        "--bare", action="store_true", default=False, help="Minimal output."
    )
    parser.add_argument(
        "--man", action="store_true", default=False, help="Display manpage."
    )
    parser.add_argument(
        "--support",
        action="store_true",
        default=False,
        help="Output diagnostic information for use in GitHub issues.",
    )
    _add_general_options(parser)

    subs = parser.add_subparsers(dest="command", metavar="COMMAND")

    # ── install ──────────────────────────────────────────────────────────────
    p = subs.add_parser(
        "install",
        add_help=False,
        help="Install provided packages and add them to Pipfile.",
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    _add_system_option(p)
    _add_deploy_option(p)
    _add_site_packages_option(p)
    _add_install_options(p)

    _add_migrate_parser(subs)
    _add_new_version_subparsers(subs)

    _add_init_parser(subs)

    # ── remove ───────────────────────────────────────────────────────────────
    p = subs.add_parser(
        "remove", add_help=False, help="Remove the virtualenv for the current project."
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)

    # ── upgrade ──────────────────────────────────────────────────────────────
    p = subs.add_parser(
        "upgrade",
        add_help=False,
        help="Resolve provided packages and add them to Pipfile.",
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    _add_system_option(p)
    _add_site_packages_option(p)
    _add_install_options(p)
    _add_upgrade_options(p)

    # ── uninstall ─────────────────────────────────────────────────────────────
    p = subs.add_parser(
        "uninstall",
        add_help=False,
        help="Uninstall a provided package and remove it from Pipfile.",
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    p.add_argument(
        "--all-dev",
        dest="all_dev",
        action="store_true",
        default=False,
        help="Uninstall all packages from [dev-packages].",
    )
    p.add_argument(
        "--all",
        dest="all",
        action="store_true",
        default=False,
        help="Purge all packages from virtualenv. Does not edit Pipfile.",
    )
    _add_uninstall_options(p)

    # ── lock ─────────────────────────────────────────────────────────────────
    p = subs.add_parser("lock", add_help=False, help="Generate Pipfile.lock.")
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    _add_lock_options(p)

    # ── shell ─────────────────────────────────────────────────────────────────
    p = subs.add_parser(
        "shell", add_help=False, help="Spawn a shell within the virtualenv."
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    p.add_argument(
        "--fancy", action="store_true", default=False, help="Run shell in fancy mode."
    )
    p.add_argument(
        "--anyway",
        action="store_true",
        default=False,
        help="Always spawn a sub-shell, even if one is already spawned.",
    )
    p.add_argument(
        "--quiet",
        "-q",
        dest="quiet",
        action="store_true",
        default=False,
        help="Quiet standard output.",
    )
    p.add_argument("shell_args", nargs="*", default=[])
    _add_pypi_mirror_option(p)
    _add_python_option(p)

    # ── activate ──────────────────────────────────────────────────────────────
    p = subs.add_parser(
        "activate",
        add_help=False,
        help="Output the activation command for the virtualenv.",
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    _add_pypi_mirror_option(p)
    _add_python_option(p)

    # ── run ───────────────────────────────────────────────────────────────────
    p = subs.add_parser(
        "run",
        add_help=False,
        usage="%(prog)s [-h] [--system] [command]",
        help="Spawn a command installed into the virtualenv.",
    )
    # Only -h/--help and --system are intentionally kept on the run subparser:
    #   -h/--help — needed so ``pipenv run --help`` shows run-specific help.
    #     -h/--help placed *before* run_command triggers help; anything after
    #     the command name is passed through in ``run_args`` so
    #     e.g. ``pipenv run psql -h host`` passes -h through to psql. See #6641.
    #   --system  — pipenv-specific flag used by do_run() to skip venv creation.
    #
    # Do NOT add _add_common_options here.  The run subparser must not
    # recognise flags like --verbose / -v / --quiet / --python because they
    # would be consumed by argparse instead of being passed through to the
    # user's command.  Use ``pipenv --verbose run …`` for pipenv verbosity.
    # See: https://github.com/pypa/pipenv/issues/6626
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    _add_system_option(p)
    #
    # Use dest="run_command" to avoid overwriting the subparser dest ("command").
    # A separate optional command positional would consume a following "--".
    p.add_argument(
        "run_command",
        metavar="command",
        nargs=argparse.REMAINDER,
        action=_RunCommand,
        help="Command to run.",
    )

    # ── check ─────────────────────────────────────────────────────────────────
    p = subs.add_parser(
        "check",
        add_help=False,
        help="[DEPRECATED] Check for PyUp Safety security vulnerabilities.",
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    p.add_argument(
        "--db",
        dest="db",
        default=None,
        help="Path or URL to a PyUp Safety vulnerabilities database.",
    )
    p.add_argument(
        "--ignore",
        "-i",
        dest="ignore",
        action="append",
        default=None,
        help="Ignore specified vulnerability during PyUp Safety checks.",
    )
    p.add_argument(
        "--output",
        dest="output",
        choices=["default", "json", "full-report", "bare", "screen", "text", "minimal"],
        default="default",
        help="Output format.",
    )
    p.add_argument("--key", dest="key", default=None, help="Safety API key from PyUp.io.")
    p.add_argument("--policy-file", dest="policy_file", default="")
    p.add_argument("--exit-code", dest="exit_code", action="store_true", default=True)
    p.add_argument("--continue-on-error", dest="exit_code", action="store_false")
    p.add_argument(
        "--audit-and-monitor",
        dest="audit_and_monitor",
        action="store_true",
        default=True,
    )
    p.add_argument(
        "--disable-audit-and-monitor", dest="audit_and_monitor", action="store_false"
    )
    p.add_argument("--project", dest="project", default=None)
    p.add_argument("--save-json", dest="save_json", default="")
    p.add_argument(
        "--use-installed", dest="use_installed", action="store_true", default=False
    )
    p.add_argument("--categories", dest="categories", default="")
    p.add_argument(
        "--auto-install", dest="auto_install", action="store_true", default=False
    )
    p.add_argument(
        "--scan",
        dest="scan",
        action="store_true",
        default=False,
        help=(
            "Use Safety's scan command instead of the deprecated legacy check "
            "implementation, which will be removed in v2027.0.0."
        ),
    )
    _add_common_options(p)
    _add_system_option(p)

    _add_audit_subparser(subs)

    # ── update ────────────────────────────────────────────────────────────────
    p = subs.add_parser("update", add_help=False, help="Run lock, then sync.")
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    p.add_argument("--bare", dest="bare", action="store_true", default=False)
    p.add_argument("--outdated", dest="outdated", action="store_true", default=False)
    p.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        default=False,
        help="List packages that would be updated without updating.",
    )
    _add_system_option(p)
    _add_install_options(p)
    _add_upgrade_options(p)

    # ── graph ─────────────────────────────────────────────────────────────────
    p = subs.add_parser(
        "graph",
        add_help=False,
        help="Display currently-installed dependency graph information.",
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    p.add_argument("--bare", action="store_true", default=False)
    p.add_argument("--json", action="store_true", default=False)
    p.add_argument("--json-tree", dest="json_tree", action="store_true", default=False)
    p.add_argument("--reverse", action="store_true", default=False)

    # ── open ──────────────────────────────────────────────────────────────────
    # argparse's own ``--help`` also works while the required module is missing.
    p = subs.add_parser("open", help="View a given module in your editor.")
    _add_common_options(p)
    p.add_argument("module", help="Module to open.")

    # ── sync ──────────────────────────────────────────────────────────────────
    p = subs.add_parser(
        "sync", add_help=False, help="Install all packages specified in Pipfile.lock."
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    _add_system_option(p)
    p.add_argument("--bare", action="store_true", default=False)
    p.add_argument(
        "--clean",
        dest="clean",
        action="store_true",
        default=False,
        help="Also uninstall packages not specified in Pipfile.lock "
        "(same as running `pipenv clean` afterwards).",
    )
    _add_sync_options(p)
    _add_site_packages_option(p)

    # ── clean ─────────────────────────────────────────────────────────────────
    p = subs.add_parser(
        "clean",
        add_help=False,
        help="Uninstall all packages not specified in Pipfile.lock.",
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    p.add_argument("--bare", action="store_true", default=False)
    p.add_argument("--dry-run", dest="dry_run", action="store_true", default=False)
    _add_verbose_option(p)
    _add_python_option(p)

    _add_scripts_parser(subs)

    # ── verify ────────────────────────────────────────────────────────────────
    _add_verify_subparser(subs)

    # ── sbom ─────────────────────────────────────────────────────────────────
    _add_sbom_subparser(subs)

    # ── attest ───────────────────────────────────────────────────────────────
    _add_attest_subparser(subs)

    # ── requirements ──────────────────────────────────────────────────────────
    p = subs.add_parser(
        "requirements",
        add_help=False,
        help="Generate a requirements.txt from Pipfile.lock.",
    )
    p.add_argument("-h", "--help", dest="help", action="store_true", default=False)
    p.add_argument("--dev", dest="dev", action="store_true", default=False)
    p.add_argument("--dev-only", dest="dev_only", action="store_true", default=False)
    p.add_argument("--hash", dest="hash", action="store_true", default=False)
    p.add_argument(
        "--exclude-markers", dest="exclude_markers", action="store_true", default=False
    )
    p.add_argument(
        "--exclude-index", dest="exclude_index", action="store_true", default=False
    )
    p.add_argument("--categories", dest="categories", default="")
    p.add_argument(
        "--from-pipfile", dest="from_pipfile", action="store_true", default=False
    )
    p.add_argument("--no-lock", dest="no_lock", action="store_true", default=False)
    _add_pypi_mirror_option(p)

    _add_pylock_subparser(subs)

    # ── build ───────────────────────────────────────────────────────────────
    _add_build_subparser(subs)

    # ── publish ──────────────────────────────────────────────────────────────
    _add_publish_subparser(subs)

    return parser


# ── State builder (argparse Namespace → State) ────────────────────────────────


def build_state(args):
    """Construct a :class:`State` object from a parsed argparse :class:`~argparse.Namespace`.

    Call :func:`apply_env_vars` on *args* before calling this function so that
    ``PIPENV_*`` environment variables are already reflected in the namespace.

    Performs the same validation and verbosity setup that the click callbacks
    formerly handled inline.
    """
    state = State(chdir=getattr(args, "command", None) not in ("run", "attest"))

    # Existing API callers can still explicitly create a Pipfile. Select the
    # new CLI default before choosing a virtualenv, whose name uses this path.
    if getattr(args, "command", None) in ("install", "lock", None):
        from pipenv.utils.project_formats import default_manifest

        manifest = state.project.pipfile
        if not state.project.s.PIPENV_PIPFILE and not manifest.exists:
            manifest._location = str(default_manifest(Path(manifest.project_directory)))

    # ── Global / common fields ───────────────────────────────────────────────
    state.index = getattr(args, "index", None)
    state.pypi_mirror = getattr(args, "pypi_mirror", None)
    state.python = getattr(args, "python", None) or ""
    state.site_packages = getattr(args, "site_packages", None)
    state.clear = bool(getattr(args, "clear", None))
    state.system = bool(getattr(args, "system", None))
    state.verbose = bool(getattr(args, "verbose", None))
    state.quiet = bool(getattr(args, "quiet", None))
    # T_F.5 / T_PLUMBING: resolver-backend selection.  ``None`` means
    # "not specified on the CLI"; the dispatcher then falls through to
    # PIPENV_RESOLVER / [pipenv] resolver_backend / [pipenv] resolver
    # / default.  The constrained ``--backend NAME`` flag (T_PLUMBING,
    # Initiative G phase 3) takes precedence over the free-form
    # ``--resolver NAME`` flag (T_F.5 scaffolding) when both are
    # supplied — ``--backend`` is the documented user-facing surface.
    # ``--backend`` doubles as the resolver selector (lock, constrained to
    # pip/pure-python/uv) and as the build-backend selector for the
    # scaffold commands (``new`` / ``init --package``, constrained to
    # setuptools/hatchling). Only resolver-backend values feed the resolver
    # dispatch; scaffold values are consumed by those routines instead.
    raw_backend = getattr(args, "backend", None)
    if raw_backend not in (None, "pip", "pure-python", "uv"):
        raw_backend = None
    raw_resolver = getattr(args, "resolver", None)
    chosen = raw_backend if raw_backend else raw_resolver
    state.resolver = (
        chosen.strip() if isinstance(chosen, str) and chosen.strip() else None
    )

    # ── Validation ───────────────────────────────────────────────────────────
    if state.python:
        try:
            state.python = validate_python_path(state.python)
        except ValueError as e:
            from pipenv.exceptions import PipenvUsageError

            raise PipenvUsageError(str(e)) from e

    if state.pypi_mirror:
        try:
            state.pypi_mirror = validate_pypi_mirror(state.pypi_mirror)
        except ValueError as e:
            from pipenv.exceptions import PipenvUsageError

            raise PipenvUsageError(str(e)) from e

    # ── Verbosity ────────────────────────────────────────────────────────────
    if state.verbose and state.quiet:
        from pipenv.exceptions import PipenvUsageError

        raise PipenvUsageError(
            "--verbose and --quiet are mutually exclusive! Please choose one!"
        )
    if state.verbose:
        setup_verbosity(state, 1)
    elif state.quiet:
        setup_verbosity(state, -1)

    # ── InstallState ─────────────────────────────────────────────────────────
    state.installstate.dev = bool(getattr(args, "dev", None))
    state.installstate.pre = bool(getattr(args, "pre", None))
    state.installstate.ignore_pipfile = bool(getattr(args, "ignore_pipfile", None))
    state.installstate.deploy = bool(getattr(args, "deploy", None))
    state.installstate.skip_lock = bool(getattr(args, "skip_lock", None))
    state.installstate.lock_only = bool(getattr(args, "lock_only", None))
    state.installstate.all_categories = bool(getattr(args, "all_categories", None))
    state.installstate.requirementstxt = getattr(args, "requirementstxt", None)

    raw_extra_pip_args = getattr(args, "extra_pip_args", None)
    if raw_extra_pip_args:
        state.installstate.extra_pip_args = raw_extra_pip_args.split()

    state.installstate.config_settings = list(
        getattr(args, "config_settings", None) or []
    )

    state.installstate.packages = list(getattr(args, "packages", []))
    state.installstate.editables = list(getattr(args, "editables", None) or [])
    state.installstate.groups = list(getattr(args, "groups", None) or [])
    state.installstate.optionals = list(getattr(args, "optionals", None) or [])
    state.installstate.extras = getattr(args, "extras", None)

    raw_categories = getattr(args, "categories", None)
    if raw_categories:
        state.installstate.categories = parse_categories(raw_categories)
    state.installstate.extras = getattr(args, "extras", None)

    # ── LockOptions ──────────────────────────────────────────────────────────
    state.lockoptions.dev_only = bool(getattr(args, "dev_only", None))

    return state


def _map_dev_group(project, categories):
    """Use ``dev-packages`` for the ``dev`` group of a ``pyproject.toml`` project.

    A Pipfile can have a custom ``[dev]`` category, so its names are kept.
    """
    from pipenv.routines.manifest_routing import is_pyproject_backed

    if "dev" not in map(str.lower, categories) or not is_pyproject_backed(project):
        return categories
    aliases = {"dev", "develop"}
    return list(
        dict.fromkeys(
            "dev-packages" if category.lower() in aliases else category
            for category in categories
        )
    )


def apply_dev_group(args, state):
    """Let ``--categories dev`` select the ``dev`` group of ``pyproject.toml``.

    Runs after ``.env`` is loaded, which can change the manifest. Some commands
    read ``args.categories`` and others the install state, so both are set.
    """
    # A lockfile given by path has its own category names.
    if getattr(args, "lockfile", None):
        return
    categories = _map_dev_group(state.project, state.installstate.categories)
    if categories != state.installstate.categories:
        state.installstate.categories = categories
        args.categories = ",".join(categories)


def apply_extra_categories(args, state):
    """Add the ``--extras`` names to the categories of a Pipfile project.

    A ``pyproject.toml`` or ``pylock.toml`` can define an extra and a
    dependency group with the same name, so ``--extras`` must not select
    groups there.  ``installstate.extras`` keeps the names as given.
    """
    project, installstate = state.project, state.installstate
    extras = parse_categories(installstate.extras)
    if not extras:
        return
    if Path(project.pipfile.location).name == "pyproject.toml":
        return
    if not project.pipfile.exists and project.lockfile.uses_pylock:
        return
    # --extras adds to the default selection. With --dev, install and
    # uninstall write to [dev-packages] only, and do_install itself adds
    # [packages] when it installs. sync and update use this list directly.
    if not installstate.dev:
        selected = ["packages"]
    elif args.command in {"sync", "update"}:
        selected = ["packages", "dev-packages"]
    else:
        selected = ["dev-packages"]
    selected += installstate.categories + extras
    installstate.categories = list(dict.fromkeys(selected))


def apply_default_categories(args, state):
    """Apply ``PIPENV_DEFAULT_CATEGORIES`` when no explicit categories were set.

    Argparse equivalent of ``_apply_default_categories()`` in cli/command.py.
    In the click version, ``ParameterSource`` was used to distinguish explicit
    CLI/env-var values from defaults.  With our sentinel approach (``None``
    means "not provided"), the same distinction is made by checking whether
    ``args.categories`` and ``args.dev`` are still ``None`` *after*
    :func:`apply_env_vars` has run.
    """
    if getattr(args, "categories", None) is not None:
        return  # --categories was explicitly set
    if getattr(args, "dev", None) is not None:
        return  # --dev was explicitly set
    if state.installstate.categories:
        return  # already populated
    default_categories = parse_categories(state.project.s.PIPENV_DEFAULT_CATEGORIES)
    if default_categories:
        state.installstate.categories = _map_dev_group(state.project, default_categories)
