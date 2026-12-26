import json
import os
import sys

import pytest

from pipenv.cmdparse import Script, ScriptEmptyError, ScriptParseError
from pipenv.vendor import tomlkit

# ---------------------------------------------------------------------------
# Single-command parse
# ---------------------------------------------------------------------------


@pytest.mark.run
@pytest.mark.script
def test_parse_string():
    script = Script.parse("python -c \"print('hello')\"")
    assert script.command == "python"
    assert script.args == ["-c", "print('hello')"]
    assert not script.is_sequence


@pytest.mark.run
@pytest.mark.script
def test_parse_error():
    with pytest.raises(ScriptEmptyError) as e:
        Script.parse("")
    assert str(e.value) == "[]"


@pytest.mark.run
@pytest.mark.script
@pytest.mark.parametrize(
    "value, message",
    [
        ('echo "hello', "No closing quotation"),
        (["echo first", 'echo "hello'], "No closing quotation"),
        ("echo \\", "No escaped character"),
    ],
)
def test_parse_malformed_shell_syntax(monkeypatch, value, message):
    # A trailing backslash is only an escape on POSIX; on Windows it is a path.
    if value == "echo \\":
        monkeypatch.setattr(os, "name", "posix")
    with pytest.raises(ScriptParseError, match=message):
        Script.parse(value)


@pytest.mark.run
def test_extend():
    script = Script("python", ["-c", "print('hello')"])
    script.extend(["--verbose"])
    assert script.command == "python"
    assert script.args == ["-c", "print('hello')", "--verbose"], script


# ---------------------------------------------------------------------------
# Sequence (TOML array) parse  — issue #2283
# ---------------------------------------------------------------------------


@pytest.mark.run
@pytest.mark.script
def test_parse_sequence_basic():
    """A TOML array of command strings produces a sequential script."""
    script = Script.parse(["python --version", "python --help"])
    assert script.is_sequence
    assert len(script._sequence) == 2
    assert script._sequence[0].command == "python"
    assert script._sequence[0].args == ["--version"]
    assert script._sequence[1].command == "python"
    assert script._sequence[1].args == ["--help"]


@pytest.mark.run
@pytest.mark.script
def test_parse_sequence_single_item():
    """A one-element TOML array is still a valid (trivial) sequence."""
    script = Script.parse(["pytest -x"])
    assert script.is_sequence
    assert len(script._sequence) == 1
    assert script._sequence[0].command == "pytest"
    assert script._sequence[0].args == ["-x"]


@pytest.mark.run
@pytest.mark.script
def test_parse_sequence_outer_mirrors_first():
    """The outer Script's .command/.args reflect the first step (for logging)."""
    script = Script.parse(["ruff check .", "ruff format --check ."])
    assert script.command == "ruff"
    assert script.args == ["check", "."]


@pytest.mark.run
@pytest.mark.script
def test_parse_sequence_empty_list_raises():
    with pytest.raises(ScriptEmptyError):
        Script.parse([])


@pytest.mark.run
@pytest.mark.script
def test_parse_sequence_blank_element_raises():
    with pytest.raises(ScriptEmptyError):
        Script.parse(["pytest", ""])


@pytest.mark.run
@pytest.mark.script
def test_parse_sequence_non_string_element_raises():
    with pytest.raises(ScriptParseError):
        Script.parse(["pytest", 42])


@pytest.mark.run
@pytest.mark.script
@pytest.mark.parametrize(
    "call",
    [
        "func(\n  42\n)",
        'func("hello world")',
        'func("1+2")',
        'func("")',
        r'func("say \"hello\"")',
        r"func('a\\b')",
    ],
)
def test_parse_callable_preserves_python_arguments(call):
    table = tomlkit.inline_table()
    table["call"] = f"pkg.mod:{call}"

    script = Script.parse(table)

    assert script.is_callable
    assert script.cmd_args == ["python", "-c", f"import pkg.mod as _m; _m.{call}"]


@pytest.mark.run
@pytest.mark.script
def test_parse_string_and_sequence_are_not_callable():
    assert not Script.parse("python -c 'print(1)'").is_callable
    assert not Script.parse(["pytest -x"]).is_callable


@pytest.mark.run
@pytest.mark.script
def test_parse_empty_inline_table_raises_clean_error():
    """A ``[scripts] name = {}`` entry raises ScriptEmptyError, not IndexError.

    Regression: tomlkit parses ``{}`` as an empty InlineTable, and
    ``_parse_toml_inline_table`` indexed ``keys_list[0]`` without checking,
    so ``pipenv run name`` crashed with a raw IndexError traceback.
    """
    table = tomlkit.inline_table()
    with pytest.raises(ScriptEmptyError):
        Script.parse(table)


@pytest.mark.run
@pytest.mark.script
def test_parse_inline_table_without_call_key_raises_clean_error():
    """An inline table without a recognised callable key raises ScriptParseError."""
    table = tomlkit.inline_table()
    table["cmd"] = "foo"
    with pytest.raises(ScriptParseError):
        Script.parse(table)


@pytest.mark.run
@pytest.mark.script
def test_parse_unsupported_type_raises_clean_error():
    """A non-string/list/table [scripts] entry raises ScriptParseError, not TypeError.

    Regression: ``Script.parse(42)`` (e.g. ``[scripts] name = 42``) raised a
    raw TypeError from item subscripting instead of a clean, catchable error.
    """
    with pytest.raises(ScriptParseError):
        Script.parse(42)


@pytest.mark.run
@pytest.mark.script
def test_extend_sequence_appends_to_last():
    """Extra CLI args are appended to the last command in the sequence."""
    script = Script.parse(["ruff check .", "pytest"])
    script.extend(["-v", "--tb=short"])
    last = script._sequence[-1]
    assert last.command == "pytest"
    assert last.args == ["-v", "--tb=short"]
    # First command must be untouched
    assert script._sequence[0].args == ["check", "."]


@pytest.mark.run
@pytest.mark.script
def test_extend_non_sequence_unchanged():
    """extend() on a plain script still appends to _parts as before."""
    script = Script.parse("pytest -x")
    script.extend(["tests/"])
    assert not script.is_sequence
    assert script.args == ["-x", "tests/"]


@pytest.mark.run
@pytest.mark.script
def test_cmdify():
    script = Script("python", ["-c", "print('hello world')"])
    cmd = script.cmdify()
    assert cmd == "python -c \"print('hello world')\"", script


@pytest.mark.run
@pytest.mark.script
def test_cmdify_complex():
    script = Script.parse(
        " ".join(
            [
                '"C:\\Program Files\\Python36\\python.exe" -c',
                """ "print(\'Double quote: \\\"\')" """.strip(),
            ]
        )
    )
    assert script.cmdify() == " ".join(
        [
            '"C:\\Program Files\\Python36\\python.exe"',
            "-c",
            """ "print(\'Double quote: \\\"\')" """.strip(),
        ]
    ), script


@pytest.mark.run
@pytest.mark.script
def test_cmdify_quote_if_paren_in_command():
    """Ensure ONLY the command is quoted if it contains parentheses."""
    script = Script.parse('"C:\\Python36(x86)\\python.exe" -c print(123)')
    assert script.cmdify() == '"C:\\Python36(x86)\\python.exe" -c print(123)', script


@pytest.mark.run
@pytest.mark.script
@pytest.mark.parametrize(
    "args, expected",
    [
        ([""], 'python ""'),
        (["a b\\\n"], 'python "a b\\\n"'),
        (["a b\\"], 'python "a b\\\\"'),
        (["C:\\Program Files\\"], 'python "C:\\Program Files\\\\"'),
        (['a"b'], 'python "a\\"b"'),
    ],
)
def test_cmdify_preserves_empty_trailing_backslash_and_quote_args(args, expected):
    """cmdify must not drop or mangle these arguments on the Windows shell path.

    An empty argument vanished entirely, a trailing backslash escaped the
    closing quote CreateProcess-style parsing relies on, and an embedded
    double quote was left unquoted to toggle quoting mid-argument.
    """
    assert Script("python", args).cmdify() == expected


@pytest.mark.run
@pytest.mark.script
def test_cmdify_quote_if_carets():
    """Ensure arguments are quoted if they contain carets."""
    script = Script("foo^bar", ["baz^rex"])
    assert script.cmdify() == '"foo^bar" "baz^rex"', script


@pytest.mark.run
@pytest.mark.script
@pytest.mark.parametrize(
    "args, expected",
    [
        (["a&b"], 'echo "a&b"'),
        (["a|b"], 'echo "a|b"'),
        (["a>b"], 'echo "a>b"'),
        (["a<b"], 'echo "a<b"'),
        (["x&&y"], 'echo "x&&y"'),
    ],
)
def test_cmdify_quotes_shell_operator_args(args, expected):
    """cmdify must quote shell operators so cmd.exe keeps them as argument text.

    Unquoted, ``echo a&b`` runs ``echo a`` and then tries to run ``b`` as a
    second command on the ``shell=True`` fallback path, instead of passing
    ``a&b`` to echo the way the direct CreateProcess path does.
    """
    assert Script("echo", args).cmdify() == expected


@pytest.mark.run
@pytest.mark.script
def test_cmdify_quotes_shell_operator_command():
    """Ensure the command itself is quoted if it contains shell operators."""
    script = Script("a&b", ["c|d"])
    assert script.cmdify() == '"a&b" "c|d"', script


@pytest.mark.run
@pytest.mark.script
@pytest.mark.skipif(os.name != "nt", reason="Requires cmd.exe")
def test_windows_shell_fallback_preserves_operator_args(tmp_path, monkeypatch):
    from pipenv.routines import shell

    # Force the fallback while still running the real shell and child process.
    monkeypatch.setattr(shell, "system_which", lambda command, path: None)
    monkeypatch.chdir(tmp_path)
    probe = tmp_path / "argv.py"
    probe.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "Path('argv.json').write_text(json.dumps(sys.argv[1:]), encoding='utf-8')\n",
        encoding="utf-8",
    )
    args = ["a&b", "a|b", "a>b", "a<b", "x&&y"]
    script = Script(sys.executable, [probe.name, *args])
    with shell._launch_windows_subprocess(script, os.environ) as child:
        assert child.wait(timeout=30) == 0
    assert json.loads((tmp_path / "argv.json").read_text(encoding="utf-8")) == args


# ---------------------------------------------------------------------------
# Inline env var extraction — issue #6083
# ---------------------------------------------------------------------------


@pytest.mark.run
@pytest.mark.script
def test_no_inline_env_vars_returns_self():
    """Scripts without a leading KEY=value are returned unchanged."""
    script = Script.parse("python -c 'print(1)'")
    new_script, env = script.with_extracted_env_vars()
    assert new_script is script
    assert env == {}


@pytest.mark.run
@pytest.mark.script
def test_single_inline_env_var_no_spaces():
    """A single KEY=value prefix (no spaces in value) is extracted."""
    script = Script.parse("DISABLE_API=1 sphinx-build -b html")
    new_script, env = script.with_extracted_env_vars()
    assert env == {"DISABLE_API": "1"}
    assert new_script.command == "sphinx-build"
    assert new_script.args == ["-b", "html"]


@pytest.mark.run
@pytest.mark.script
def test_multiple_inline_env_vars():
    """Multiple leading KEY=value tokens are all extracted."""
    script = Script.parse("FOO=bar BAZ=qux python script.py")
    new_script, env = script.with_extracted_env_vars()
    assert env == {"FOO": "bar", "BAZ": "qux"}
    assert new_script.command == "python"
    assert new_script.args == ["script.py"]


@pytest.mark.run
@pytest.mark.script
def test_inline_env_var_value_with_spaces():
    """A value that contained spaces (after shlex quote-stripping) is extracted correctly.

    When a Pipfile [scripts] entry like ``FOO='hello world' python -c ...``
    is parsed by shlex, the quotes are stripped and the token becomes
    ``FOO=hello world``.  with_extracted_env_vars must still recognise this
    as an env var and set FOO to the full value including the space.
    """
    # Simulate what Script.parse does with  FOO='hello world' python -c '...'
    script = Script(
        "FOO=hello world", ["python", "-c", "import os; print(os.getenv('FOO'))"]
    )
    new_script, env = script.with_extracted_env_vars()
    assert env == {"FOO": "hello world"}
    assert new_script.command == "python"
    assert new_script.args == ["-c", "import os; print(os.getenv('FOO'))"]


@pytest.mark.run
@pytest.mark.script
def test_inline_env_var_only_no_command_is_not_extracted():
    """If all tokens are KEY=value with no command left, nothing is extracted."""
    script = Script("FOO=bar")  # only token — can't strip it
    new_script, env = script.with_extracted_env_vars()
    assert new_script is script
    assert env == {}


@pytest.mark.run
@pytest.mark.script
def test_inline_env_var_empty_value():
    """An empty value (KEY=) is a valid env var and is extracted."""
    script = Script.parse("MY_VAR= python script.py")
    new_script, env = script.with_extracted_env_vars()
    assert env == {"MY_VAR": ""}
    assert new_script.command == "python"


@pytest.mark.run
@pytest.mark.script
def test_inline_env_var_not_extracted_from_args():
    """KEY=value tokens that are *not* at the start are left as regular args."""
    script = Script.parse("python script.py FOO=bar")
    new_script, env = script.with_extracted_env_vars()
    assert new_script is script
    assert env == {}
    assert new_script.args == ["script.py", "FOO=bar"]


@pytest.mark.run
@pytest.mark.script
def test_inline_env_var_in_first_sequence_step_keeps_sequence():
    """A sequence keeps every step when its first step starts with KEY=value.

    Each step's inline variables are extracted when that step runs, so the
    first step's variables must not apply to the following steps.
    """
    script = Script.parse(["FOO=1 python -c pass", "python --version"])
    new_script, env = script.with_extracted_env_vars()
    assert new_script is script
    assert env == {}
    assert new_script.is_sequence
    assert [step.cmd_args for step in new_script._sequence] == [
        ["FOO=1", "python", "-c", "pass"],
        ["python", "--version"],
    ]


# ---------------------------------------------------------------------------
# Windows paths in [scripts]
# ---------------------------------------------------------------------------


@pytest.mark.script
@pytest.mark.parametrize(
    "line, expected",
    [
        (r"python scripts\hello.py", ["python", r"scripts\hello.py"]),
        (r"python \\server\share\x.py", ["python", r"\\server\share\x.py"]),
        (r'"C:\Program Files\x.exe" a\b', [r"C:\Program Files\x.exe", r"a\b"]),
        (r'python "C:\\dir\\x.py"', ["python", r"C:\\dir\\x.py"]),
        (r"python 'C:\dir\x.py'", ["python", r"C:\dir\x.py"]),
        (r'python -c "print(\"hi\")"', ["python", "-c", 'print("hi")']),
        ("pytest -x tests/", ["pytest", "-x", "tests/"]),
        ("dir C:\\", ["dir", "C:\\"]),
    ],
)
def test_parse_keeps_windows_backslashes(monkeypatch, line, expected):
    monkeypatch.setattr(os, "name", "nt")
    script = Script.parse(line)
    assert [script.command, *script.args] == expected


@pytest.mark.script
def test_parse_sequence_keeps_windows_backslashes(monkeypatch):
    monkeypatch.setattr(os, "name", "nt")
    script = Script.parse([r"python scripts\a.py", r"python scripts\b.py"])
    assert [s.args for s in script._sequence] == [
        [r"scripts\a.py"],
        [r"scripts\b.py"],
    ]
