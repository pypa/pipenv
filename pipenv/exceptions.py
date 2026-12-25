import itertools
import sys
from traceback import format_tb
from typing import NamedTuple

from pipenv.patched.pip._vendor.rich.console import Console
from pipenv.patched.pip._vendor.rich.errors import MarkupError
from pipenv.patched.pip._vendor.rich.markup import escape as rich_escape
from pipenv.patched.pip._vendor.rich.text import Text
from pipenv.utils import err


class _ClickException(Exception):
    """Minimal ClickException replacement during migration from click to argparse."""

    exit_code = 1

    def __init__(self, message):
        super().__init__(message)
        self.message = message

    def format_message(self):
        return self.message

    def show(self, file=None):
        if file is None:
            file = sys.stderr
        print(f"Error: {self.format_message()}", file=file)


class _UsageError(_ClickException):
    """Minimal UsageError replacement."""

    def __init__(self, message, ctx=None):
        super().__init__(message)
        self.ctx = ctx
        self.cmd = None
        self.param = None
        self.param_hint = None


class _FileError(_ClickException):
    """Minimal FileError replacement."""

    def __init__(self, filename, hint=None):
        if hint is None:
            hint = "unknown error"
        super().__init__(hint)
        self.filename = filename
        self.hint = hint
        self.message = hint


def unstyle(text: str) -> str:
    """Remove all styles from the given text."""
    try:
        styled_text = Text.from_markup(text)
        stripped_text = styled_text.strip_styles()
        return stripped_text.plain
    except (AttributeError, MarkupError):
        # Fallback if the expected methods are not available, or the text
        # is not valid markup (e.g. it carries a closing-tag shape).
        return str(text)


class KnownException(NamedTuple):
    exception_name: str | None = None
    match_string: str | None = None
    show_from_string: str | None = None
    prefix: str = ""


KNOWN_EXCEPTIONS = [
    KnownException("PermissionError", prefix="Permission Denied:"),
    KnownException(
        "VirtualenvCreationException",
        match_string="do_create_virtualenv",
        show_from_string=None,
    ),
]


def handle_exception(exc_type, exception, traceback, hook=sys.excepthook):
    from pipenv import environments

    is_verbose = environments.Setting().is_verbose()

    if is_verbose or not issubclass(exc_type, _ClickException):
        hook(exc_type, exception, traceback)
    elif issubclass(exc_type, PipenvException):
        # For PipenvException and subclasses (ResolutionFailure, etc.),
        # just show the clean error message without any traceback.
        # The exception's show() method provides user-friendly output.
        exception.show()
    else:
        # For other ClickExceptions, show a minimal traceback
        tb = format_tb(traceback, limit=-6)
        lines = itertools.chain.from_iterable([frame.splitlines() for frame in tb])
        formatted_lines = []
        for line in lines:
            line = line.strip("'").strip('"').strip("\n").strip()
            if not line.startswith("File"):
                line = f"      {line}"
            else:
                line = f"  {line}"
            line = f"[{exception.__class__.__name__!s}]: {line}"
            formatted_lines.append(line)
        err.print("\n".join(formatted_lines), markup=False, emoji=False)
        exception.show()


sys.excepthook = handle_exception


class _MarkupMessageMixin:
    """``message`` is Rich markup for ``show()``.

    Tracebacks and resolver responses use ``str()`` and need the plain text.
    """

    def __str__(self):
        try:
            return Text.from_markup(self.message, emoji=False).plain
        except MarkupError:
            return self.message


class PipenvException(_MarkupMessageMixin, _ClickException):
    message = "[bold][red]ERROR[/red][/bold]: {}"

    def __init__(self, message=None, _markup=False, **kwargs):
        if not message:
            message = "Pipenv encountered a problem and had to exit."
        extra = kwargs.pop("extra", [])
        if not _markup:
            # Messages are dynamic text (requirement strings, paths,
            # resolver output). Escape them so brackets such as the
            # extras in ``requests[security]`` survive Rich rendering
            # instead of being swallowed or raising MarkupError.
            # Subclasses that embed their own markup escape their
            # dynamic parts themselves and pass ``_markup=True``.
            message = rich_escape(str(message))
        self.message = self.message.format(message)
        self.extra = extra
        super().__init__(self.message)

    def show(self, file=None):
        if file is None:
            file = sys.stderr
        console = Console(file=file, emoji=False)
        if self.extra:
            if isinstance(self.extra, str):
                self.extra = [self.extra]
            for extra in self.extra:
                console.print(extra)
        console.print(f"{self.message}")


class PipenvCmdError(PipenvException):
    def __init__(self, cmd, out="", err="", exit_code=1):
        self.cmd = cmd
        self.out = out
        self.err = err
        self.exit_code = exit_code
        message = f"Error running command: {cmd}"
        PipenvException.__init__(self, message)

    def show(self, file=None):
        console = Console(stderr=True, file=file, highlight=False, emoji=False)
        console.print(
            f"[red]Error running command:[/red] [bold]$ {rich_escape(self.cmd)}[/bold]"
        )
        if self.out:
            console.print(f"OUTPUT: {rich_escape(self.out)}")
        if self.err:
            console.print(f"STDERR: {rich_escape(self.err)}")


class JSONParseError(PipenvException):
    def __init__(self, contents="", error_text=""):
        self.error_text = error_text
        self.contents = contents
        PipenvException.__init__(self, contents)

    def show(self, file=None):
        console = Console(stderr=True, file=file, highlight=False, emoji=False)
        console.print(
            f"[bold][red]Failed parsing JSON results:[/red][/bold]: {rich_escape(self.contents)}"
        )
        if self.error_text:
            console.print(
                f"[bold][red]ERROR TEXT:[/red][/bold]: {rich_escape(self.error_text)}"
            )


class PipenvUsageError(_MarkupMessageMixin, _UsageError):
    def __init__(self, message=None, ctx=None, **kwargs):
        formatted_message = "{0}: {1}"
        msg_prefix = "[bold red]ERROR:[/bold red]"
        if not message:
            message = "Pipenv encountered a problem and had to exit."
        message = formatted_message.format(
            msg_prefix, f"[bold]{rich_escape(str(message))}[/bold]"
        )
        self.message = message
        _UsageError.__init__(self, message, ctx)

    def show(self, file=None):
        hint = ""
        if self.ctx is not None:
            if self.cmd is not None and self.cmd.get_help_option(self.ctx) is not None:
                hint = f'Try "{self.ctx.command_path} {self.ctx.help_option_names[0]}" for help.\n'
            console = Console(
                stderr=True, file=file, highlight=False, force_terminal=self.ctx.color
            )
            console.print(self.ctx.get_usage() + f"\n{hint}", markup=False, emoji=False)
        console = Console(stderr=True, file=file, highlight=False, emoji=False)
        console.print(self.message)


class RequirementsIndexError(PipenvUsageError):
    """A requirements file contains an invalid index option."""

    exit_code = 2


class PipenvFileError(_MarkupMessageMixin, _FileError):
    formatted_message = "{} {{}} {{}}".format("[bold red]ERROR:[/bold red]")

    def __init__(self, filename, message=None, **kwargs):
        extra = kwargs.pop("extra", [])
        if not message:
            message = "[bold]Please ensure that the file exists![/bold]"
        message = self.formatted_message.format(
            f"[bold]{rich_escape(str(filename))} not found![/bold]", message
        )
        _FileError.__init__(self, filename=filename, hint=message)
        self.extra = extra

    def show(self, file=None):
        console = Console(stderr=True, file=file, highlight=False, emoji=False)
        if self.extra:
            if isinstance(self.extra, str):
                self.extra = [self.extra]
            for extra in self.extra:
                console.print(extra)
        console.print(self.message)


class PipfileNotFound(PipenvFileError):
    def __init__(self, filename="Pipfile", extra=None, **kwargs):
        extra = kwargs.pop("extra", [])
        message = "{} {}".format(
            "[bold red]Aborting![/bold red]",
            "[bold]Please ensure that the file exists and is located in your project root directory.[/bold]",
        )
        super().__init__(filename, message=message, extra=extra, **kwargs)


class LockfileNotFound(PipenvFileError):
    def __init__(self, filename="Pipfile.lock", extra=None, **kwargs):
        extra = kwargs.pop("extra", [])
        message = "{} {} {} {} {}".format(
            "[bold]You need to run[/bold]",
            "[bold red]$ pipenv lock[/bold red]",
            "[bold]before you can continue,[/bold]",
            "[bold]or provide a[/bold]",
            "[bold red]pylock.toml[/bold red] [bold]file.[/bold]",
        )
        super().__init__(filename, message=message, extra=extra, **kwargs)


class DeployException(PipenvUsageError):
    def __init__(self, message=None, **kwargs):
        if not message:
            message = "Aborting deploy"
        extra = kwargs.pop("extra", [])
        PipenvUsageError.__init__(self, message=message, extra=extra, **kwargs)


class PipenvOptionsError(PipenvUsageError):
    def __init__(self, option_name, message=None, ctx=None, **kwargs):
        extra = kwargs.pop("extra", [])
        PipenvUsageError.__init__(self, message=message, ctx=ctx, **kwargs)
        self.extra = extra
        self.option_name = option_name


class SystemUsageError(PipenvOptionsError):
    def __init__(self, option_name="system", message=None, ctx=None, **kwargs):
        extra = kwargs.pop("extra", [])
        extra += [
            "{}: --system is intended to be used for Pipfile installation, "
            "not installation of specific packages. Aborting.".format(
                "[bold red]Warning[/bold /red]",
            ),
        ]
        if message is None:
            message = "See also: --deploy flag"
        super().__init__(option_name, message=message, ctx=ctx, extra=extra, **kwargs)


class SetupException(PipenvException):
    def __init__(self, message=None, **kwargs):
        PipenvException.__init__(self, message, **kwargs)


class VirtualenvException(PipenvException):
    def __init__(self, message=None, **kwargs):
        if not message:
            message = (
                "There was an unexpected error while activating your virtualenv. "
                "Continuing anyway..."
            )
        PipenvException.__init__(self, message, **kwargs)


class VirtualenvActivationException(VirtualenvException):
    def __init__(self, message=None, **kwargs):
        if not message:
            message = (
                "activate_this.py not found. Your environment is most certainly "
                "not activated. Continuing anyway..."
            )
        self.message = message
        VirtualenvException.__init__(self, message, **kwargs)


class VirtualenvCreationException(VirtualenvException):
    def __init__(self, message=None, **kwargs):
        if not message:
            message = "Failed to create virtual environment."
        self.message = message
        extra = kwargs.pop("extra", None)
        if extra is not None and isinstance(extra, str):
            extra = unstyle(f"{extra}")
            if "KeyboardInterrupt" in extra:
                extra = "[red]Virtualenv creation interrupted by user[/red]"
            else:
                extra = rich_escape(extra)
            self.extra = extra = [extra]
        VirtualenvException.__init__(self, message, extra=extra)


class UninstallError(PipenvException):
    def __init__(self, package, command, return_values, return_code, **kwargs):
        extra = [
            "{} {}".format(
                "[cyan]Attempting to run command: [/cyan]",
                f"[bold yellow]$ {rich_escape(repr(command))}[/bold yellow]",
            )
        ]
        extra.extend(
            [
                f"[cyan]{rich_escape(line.strip())}[/cyan]"
                for line in return_values.splitlines()
            ]
        )
        if isinstance(package, (tuple, list, set)):
            package = " ".join(package)
        message = "{!s} {!s}...".format(
            "Failed to uninstall package(s)",
            f"[bold yellow]{rich_escape(str(package))}[/bold yellow]",
        )
        self.exit_code = return_code
        PipenvException.__init__(self, message=message, extra=extra, _markup=True)
        self.extra = extra


class InstallError(PipenvException):
    def __init__(self, package, **kwargs):
        # We normalize it into a readable summary so users can immediately see
        # what pipenv was trying to install when pip failed.
        # In short we did friendly messages.
        package_message = ""

        if package:
            pretty = package

            if isinstance(package, (list, tuple, set)):
                items = [str(x) for x in package]
                pretty = ", ".join(items[:10])
                if len(items) > 10:
                    pretty += ", ..."

            elif isinstance(package, dict):
                keys = [str(k) for k in package.keys()]
                pretty = ", ".join(keys[:10])
                if len(keys) > 10:
                    pretty += ", ..."

            package_message = (
                f"Couldn't install package(s): [bold]{rich_escape(str(pretty))}[/bold]\n"
            )
        message = f"{package_message}[yellow]Package installation failed...[/yellow]"
        extra = kwargs.pop("extra", [])

        super().__init__(message=message, extra=extra, _markup=True, **kwargs)


class DependencyConflict(PipenvException):
    def __init__(self, message):
        extra = [
            (
                "[bold red]The operation failed...[/bold red] "
                "[red]A dependency conflict was detected and could not be resolved.[/red]"
            )
        ]
        PipenvException.__init__(self, message, extra=extra)


class ResolutionFailure(PipenvException):
    def __init__(self, message, no_version_found=False):
        extra = (
            "Your dependencies could not be resolved. You likely have a "
            "mismatch in your sub-dependencies.\n"
            "You can use [yellow]$ pipenv run pip install <requirement_name>[/yellow]"
            " to bypass this mechanism, then run "
            "[yellow]$ pipenv graph[/yellow] to inspect the versions actually installed in the virtualenv.\n"
            "Hint: try [yellow]$ pipenv lock --pre[/yellow] if it is a pre-release dependency.\n"
            "Hint: try [yellow]$ pipenv lock --verbose[/yellow] to see the full dependency resolution output."
        )
        message_str = str(message)
        message = rich_escape(message_str)
        if "no version found at all" in message_str:
            message += (
                "[cyan]Please check your version specifier and version number. "
                "See PEP440 for more information.[/cyan]"
            )
        # Detect build wheel failures and provide more helpful hints
        # See: https://github.com/pypa/pipenv/issues/6058
        if "getting requirements to build wheel" in message_str.lower():
            extra += (
                "\n\n[cyan]Hint:[/cyan] The error 'Getting requirements to build wheel' often indicates:\n"
                "  • Invalid pyproject.toml syntax or configuration\n"
                "  • Encoding issues in files referenced by pyproject.toml (e.g., README.md with special characters)\n"
                "  • Missing or incompatible build dependencies\n"
                "Try running [yellow]$ pip install . -v[/yellow] for more detailed error output."
            )
        PipenvException.__init__(self, message, extra=extra, _markup=True)


class RequirementError(PipenvException):
    def __init__(self, req=None):
        from pipenv.utils.constants import VCS_LIST

        keys = (
            (
                "name",
                "path",
            )
            + VCS_LIST
            + ("line", "uri", "url", "relpath")
        )
        req_value = None
        if req is not None:
            possible_display_values = [getattr(req, value, None) for value in keys]
            req_value = next(
                iter(val for val in possible_display_values if val is not None), None
            )
            if not req_value:
                getstate_fn = getattr(req, "__getstate__", None)
                slots = getattr(req, "__slots__", None)
                keys_fn = getattr(req, "keys", None)
                if getstate_fn:
                    req_value = getstate_fn()
                elif slots:
                    slot_vals = [
                        (k, getattr(req, k, None)) for k in slots if getattr(req, k, None)
                    ]
                    req_value = "\n".join([f"    {k}: {v}" for k, v in slot_vals])
                elif keys_fn:
                    values = [(k, req.get(k)) for k in keys_fn() if req.get(k)]
                    req_value = "\n".join([f"    {k}: {v}" for k, v in values])
                else:
                    req_value = getattr(req.line_instance, "line", None)
        message = f"Failed creating requirement instance {req_value}"
        extra = [rich_escape(str(req))]
        PipenvException.__init__(self, message, extra=extra)


def prettify_exc(error):
    """Catch known errors and prettify them instead of showing the
    entire traceback, for better UX"""
    errors = []
    for exc in KNOWN_EXCEPTIONS:
        search_string = exc.match_string if exc.match_string else exc.exception_name
        split_string = (
            exc.show_from_string if exc.show_from_string else exc.exception_name
        )
        if search_string in error:
            # for known exceptions with no display rules and no prefix
            # we should simply show nothing
            if not exc.show_from_string and not exc.prefix:
                errors.append("")
                continue
            elif exc.prefix and exc.prefix in error:
                _, error, info = error.rpartition(exc.prefix)
            else:
                _, error, info = error.rpartition(split_string)
            errors.append(f"{error} {info}")
    if not errors:
        return error

    return "\n".join(errors)
