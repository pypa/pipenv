import os
import sys
import warnings


def cli():
    """Handle project-independent queries before importing command handlers."""
    if not (os.getenv("_PIPENV_COMPLETE") or os.getenv("_ARGCOMPLETE")):
        if sys.argv[1:] == ["--version"]:
            from pipenv.__version__ import __version__

            print(f"pipenv, version {__version__}")
            return 0
        if sys.argv[1:] in (["-h"], ["--help"]):
            from pipenv.cli.options import build_parser
            from pipenv.utils import console
            from pipenv.utils.display import format_help

            console.print(format_help(build_parser().format_help()))
            return 0

    from pipenv.patched.pip._vendor.urllib3.exceptions import DependencyWarning

    warnings.filterwarnings("ignore", category=DependencyWarning)
    from .command import cli as dispatch

    return dispatch()
