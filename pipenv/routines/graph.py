import json as simplejson
import sys

from pipenv import exceptions
from pipenv.patched.pip._vendor.rich.markup import escape as rich_escape
from pipenv.utils import console, err
from pipenv.utils.dependencies import BAD_PACKAGES
from pipenv.utils.dependency_tree import graph_command
from pipenv.utils.processes import run_command


def do_graph(project, bare=False, json=False, json_tree=False, reverse=False):
    import json as jsonlib

    # Looking up the interpreter of a missing virtualenv fails, so check first.
    if not project.venv_locator.exists:
        err.print(
            "[bold][red]Warning: No virtualenv has been created for this project yet! Consider "
            "running `pipenv install` first to automatically generate one for you or see "
            "`pipenv install --help` for further instructions.[/red][/bold]",
        )
        sys.exit(1)

    try:
        python_path = project.venv_locator.python()
    except (AttributeError, RuntimeError):
        err.print(
            "[bold][red]Warning: Unable to display currently-installed dependency graph information here. "
            "Please run within a Pipenv project.[/red][/bold]",
        )
        sys.exit(1)

    # Only keep the json + json_tree incompatibility check
    if json and json_tree:
        err.print(
            "[bold][red]Warning: Using both --json and --json-tree together is not supported. "
            "Please select one of the two options.[/red][/bold]",
        )
        sys.exit(1)

    if json or json_tree:
        mode = "json" if json else "json-tree"
    else:
        # run_command forces UTF-8 in the worker, even for a legacy terminal.
        mode = "unicode" if console.encoding in {"utf-8", "utf-16", "utf-32"} else "ascii"
    cmd_args = graph_command(python_path, mode, reverse=reverse)
    c = run_command(cmd_args, is_verbose=project.s.is_verbose())

    # Run dep-tree.
    if not bare:
        if json:
            data = []
            try:
                parsed = simplejson.loads(c.stdout.strip())
            except jsonlib.JSONDecodeError as exc:
                raise exceptions.JSONParseError(c.stdout, c.stderr) from exc
            else:
                data += [d for d in parsed if d["package"]["key"] not in BAD_PACKAGES]
            console.print(
                simplejson.dumps(data, indent=4),
                markup=False,
                highlight=False,
                soft_wrap=True,
            )
            sys.exit(0)
        elif json_tree:

            def traverse(obj):
                if isinstance(obj, list):
                    return [
                        traverse(package)
                        for package in obj
                        if package["key"] not in BAD_PACKAGES
                    ]
                else:
                    obj["dependencies"] = traverse(obj["dependencies"])
                    return obj

            try:
                parsed = simplejson.loads(c.stdout.strip())
            except jsonlib.JSONDecodeError as exc:
                raise exceptions.JSONParseError(c.stdout, c.stderr) from exc
            else:
                data = traverse(parsed)
                console.print(
                    simplejson.dumps(data, indent=4),
                    markup=False,
                    highlight=False,
                    soft_wrap=True,
                )
                sys.exit(0)
        else:
            skip = False
            for line in c.stdout.strip().split("\n"):
                is_top_level = line[:1] not in " │├└"
                if is_top_level:
                    # Ignore bad packages as top level, together with their
                    # dependencies: these would look like part of the tree above.
                    skip = line.split("==")[0] in BAD_PACKAGES and not reverse
                if skip:
                    continue

                # Bold top-level packages.
                # Escape brackets to prevent Rich from interpreting them as markup
                escaped_line = rich_escape(line)
                if is_top_level:
                    escaped_line = f"[bold]{escaped_line}[/bold]"
                console.print(escaped_line, soft_wrap=True)
    else:
        console.print(c.stdout, markup=False, highlight=False, soft_wrap=True)

    if c.returncode != 0:
        err.print(
            f"[bold][red]ERROR: {rich_escape(c.stderr)}[red][/bold]",
        )
    # Return its return code.
    sys.exit(c.returncode)
