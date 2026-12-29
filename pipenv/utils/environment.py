import os
from pathlib import Path

from pipenv import environments
from pipenv.patched.pip._vendor.rich.markup import escape as rich_escape
from pipenv.utils import err
from pipenv.vendor import dotenv


def load_dot_env(project, as_dict=False, quiet=False):
    """Loads .env file into sys.environ."""
    if not project.s.PIPENV_DONT_LOAD_ENV:
        # If the project doesn't exist yet, check current directory for a .env file
        project_directory = project.pipfile.project_directory or "."

        # Determine the .env file path
        if project.s.PIPENV_DOTENV_LOCATION:
            dotenv_file = Path(project.s.PIPENV_DOTENV_LOCATION)
        else:
            dotenv_file = Path(project_directory) / ".env"

        if not dotenv_file.is_file() and project.s.PIPENV_DOTENV_LOCATION:
            err.print(
                f"[bold][red]WARNING[/red]: "
                f"file PIPENV_DOTENV_LOCATION={rich_escape(str(project.s.PIPENV_DOTENV_LOCATION))} "
                "does not exist! "
                "[red]Not loading environment variables.[/red][/bold]"
            )

        if as_dict:
            return dotenv.dotenv_values(str(dotenv_file))
        elif dotenv_file.is_file():
            # Skip message if already in a pipenv environment (nested invocation)
            if (
                not quiet
                and not project.s.is_quiet()
                and not os.environ.get("PIPENV_ACTIVE")
            ):
                err.print("[bold]Loading .env environment variables...[/bold]")

            # Keep explicit environment selection stable across commands,
            # especially removal. Preserve normal dotenv precedence elsewhere.
            ram_keys = ("PIPENV_VENV_IN_RAM", "PIPENV_NO_VENV_IN_RAM")
            explicit = {key: os.environ[key] for key in ram_keys if key in os.environ}
            dotenv.load_dotenv(str(dotenv_file), override=True)
            if explicit:
                for key in ram_keys:
                    os.environ.pop(key, None)
                os.environ.update(explicit)
            project.s = environments.Setting()
    return None


def ensure_environment():
    # Skip this on Windows...
    if os.name != "nt" and "LANG" not in os.environ:
        err.print(
            "[red]Warning[/red]: the environment variable [bold]LANG[/bold] "
            "is not set!\nWe recommend setting this in "
            "[green]~/.profile[/green] (or equivalent) for "
            "proper expected behavior."
        )
