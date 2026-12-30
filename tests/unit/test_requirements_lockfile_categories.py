"""Category selection and merging for ``pipenv requirements``."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from pipenv.exceptions import LockfileNotFound
from pipenv.project import Project
from pipenv.routines.requirements import generate_requirements

SOURCE = {"url": "https://pypi.org/simple", "name": "pypi", "verify_ssl": True}
PIPFILE = (
    '[[source]]\nurl = "https://pypi.org/simple"\nname = "pypi"\nverify_ssl = true\n'
    '\n[packages]\nrequests = "==2.32.3"\n'
    '\n[dev-packages]\npytest = "==8.3.4"\n'
)
LOCK = {
    "_meta": {"sources": [SOURCE], "hash": {"sha256": "0" * 64}, "pipfile-spec": 6},
    "default": {"requests": {"version": "==2.32.3"}, "idna": {"version": "==3.10"}},
    "develop": {"pytest": {"version": "==8.3.4"}, "pluggy": {"version": "==1.5.0"}},
}


@pytest.fixture
def unlocked_project(tmp_path, monkeypatch):
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text(PIPFILE)
    monkeypatch.setenv("PIPENV_PIPFILE", str(pipfile))
    return Project(chdir=False)


def test_generate_requirements_without_lock(unlocked_project, capsys):
    with pytest.raises(LockfileNotFound):
        generate_requirements(unlocked_project)

    assert capsys.readouterr() == ("", "")
    assert not unlocked_project.lockfile.any_exists


def test_generate_requirements_no_lock_without_lock(unlocked_project, capsys):
    with pytest.raises(SystemExit) as exc:
        generate_requirements(unlocked_project, no_lock=True)

    assert exc.value.code == 0
    assert capsys.readouterr().out.splitlines() == [
        "-i https://pypi.org/simple",
        "requests==2.32.3",
    ]
    assert not unlocked_project.lockfile.any_exists


def _requirements(tmp_path, pipfile, lock, *options):
    source = Path(__file__).resolve().parents[2]
    (tmp_path / "Pipfile").write_text(pipfile)
    if lock is not None:
        (tmp_path / "Pipfile.lock").write_text(json.dumps(lock))
    env = os.environ.copy()
    env.update(
        PYTHONPATH=str(source),
        PIPENV_PIPFILE=str(tmp_path / "Pipfile"),
        PIPENV_IGNORE_VIRTUALENVS="1",
        PIPENV_DONT_LOAD_ENV="1",
    )
    args = [sys.executable, "-m", "pipenv", "requirements", *options]
    result = subprocess.run(
        args, cwd=tmp_path, env=env, text=True, capture_output=True, check=False
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


@pytest.mark.parametrize(
    ("groups", "separate_options", "combined_options"),
    [
        (
            ("lint", "docs"),
            ["--categories=lint", "--categories=docs"],
            "--categories=lint,docs",
        ),
        (("default", "dev"), ["--categories=packages", "--dev-only"], "--dev"),
    ],
    ids=["custom", "dev"],
)
def test_requirements_pylock_combined_groups(
    tmp_path, groups, separate_options, combined_options
):
    pipfile = "[pipenv]\nuse_pylock = true\n[packages]\n[dev-packages]\n[lint]\n[docs]\n"
    (tmp_path / "pylock.toml").write_text(f"""
lock-version = "1.0"
created-by = "pipenv"
default-groups = ["default"]
dependency-groups = ["dev", "lint", "docs"]

[[packages]]
name = "demo"
version = "1.0"
marker = "'{groups[0]}' in dependency_groups and '{groups[1]}' in dependency_groups"

[[packages.wheels]]
url = "https://example.invalid/demo-1.0-py3-none-any.whl"
hashes = {{sha256 = "{"0" * 64}"}}
""")
    for option in separate_options:
        assert _requirements(tmp_path, pipfile, None, "--exclude-index", option) == []
    assert _requirements(
        tmp_path, pipfile, None, "--exclude-index", combined_options
    ) == ["demo==1.0"]


@pytest.mark.parametrize("mode", ["--from-pipfile", "--no-lock"])
@pytest.mark.parametrize(
    ("category", "expected"),
    [
        ("default", "requests==2.32.3"),
        ("packages", "requests==2.32.3"),
        ("develop", "pytest==8.3.4"),
        ("dev-packages", "pytest==8.3.4"),
        ("default\tdevelop", "requests==2.32.3\npytest==8.3.4"),
        ("default\ndevelop", "requests==2.32.3\npytest==8.3.4"),
    ],
)
def test_requirements_categories_lockfile_section_names(
    tmp_path, mode, category, expected
):
    lines = _requirements(tmp_path, PIPFILE, LOCK, "--categories", category, mode)
    assert lines == ["-i https://pypi.org/simple", *expected.splitlines()]


WIN = "six==1.17.0; sys_platform == 'win32'"
LINUX = "six==1.12.0; sys_platform == 'linux'"


@pytest.mark.parametrize(
    "options,expected",
    [
        (["--dev"], [LINUX, WIN]),
        (["--dev", "--no-lock"], [LINUX, WIN]),
        (["--categories", "packages,dev-packages", "--from-pipfile"], [WIN, LINUX]),
        (["--categories", "default,develop,default"], [LINUX, WIN]),
        (["--dev", "--exclude-markers"], ["six==1.17.0"]),
    ],
)
def test_requirements_disjoint_platform_pins(tmp_path, options, expected):
    pipfile = """
[packages]
six = {version = "==1.17.0", sys_platform = "== 'win32'"}

[dev-packages]
six = {version = "==1.12.0", markers = "sys_platform == 'linux'"}
"""
    lock = {
        "_meta": LOCK["_meta"],
        "default": {"six": {"version": "==1.17.0", "markers": "sys_platform == 'win32'"}},
        "develop": {"six": {"version": "==1.12.0", "markers": "sys_platform == 'linux'"}},
    }
    assert _requirements(tmp_path, pipfile, lock, "--exclude-index", *options) == expected


@pytest.mark.parametrize("options", [[], ["--from-pipfile"], ["--no-lock"]])
def test_requirements_quote_editable_path_in_category(tmp_path, options):
    (tmp_path / "local widget").mkdir()
    pipfile = """
[tools]
widget = {path = "./local widget", editable = true, extras = ["cli"]}
"""
    entry = {"path": "./local widget", "editable": True, "extras": ["cli"]}
    lock = {**LOCK, "tools": {"widget": entry}}
    lines = _requirements(
        tmp_path, pipfile, lock, "--exclude-index", "--categories", "tools", *options
    )
    assert lines == ['-e "./local widget[cli]"']


@pytest.mark.parametrize(
    "options,expected",
    [
        (["--dev"], "zope.interface==7.2"),
        (["--dev", "--no-lock"], "Zope.Interface==7.2"),
        (["--categories", "default,develop", "--no-lock"], "zope_interface==7.1"),
    ],
)
def test_requirements_merge_equivalent_project_names(tmp_path, options, expected):
    pipfile = """
[packages]
"Zope.Interface" = "==7.2"

[dev-packages]
zope_interface = "==7.1"
"""
    lock = {
        "_meta": LOCK["_meta"],
        "default": {"zope.interface": {"version": "==7.2"}},
        "develop": {"zope-interface": {"version": "==7.1"}},
    }
    lines = _requirements(tmp_path, pipfile, lock, "--exclude-index", *options)
    assert lines == [expected]


@pytest.mark.parametrize(
    "options",
    [
        ["--no-lock"],
        ["--dev", "--no-lock"],
        ["--dev"],
    ],
)
def test_requirements_keep_marker_alternatives_in_one_category(tmp_path, options):
    pipfile = """
[packages]
SiX = {version = "==1.12.0", markers = "python_version < '3.12'"}
six = {version = "==1.17.0", markers = "python_version >= '3.12'"}

[dev-packages]
SIX = "==1.11.0"
"""
    lock = {
        "_meta": LOCK["_meta"],
        "default": {
            "SiX": {"version": "==1.12.0", "markers": "python_version < '3.12'"},
            "six": {"version": "==1.17.0", "markers": "python_version >= '3.12'"},
        },
        "develop": {"SIX": {"version": "==1.11.0"}},
    }
    lines = _requirements(tmp_path, pipfile, lock, "--exclude-index", *options)
    assert lines == [
        "SiX==1.12.0; python_version < '3.12'",
        "six==1.17.0; python_version >= '3.12'",
    ]


@pytest.mark.parametrize("mode", [[], ["--no-lock"]])
@pytest.mark.parametrize(
    "dev_bound,options,keep_dev",
    [
        ("< '3.12'", [], True),
        ("<= '3.12'", [], False),
        ("< '3.12'", ["--exclude-markers"], False),
    ],
)
def test_requirements_python_version_across_categories(
    tmp_path, mode, dev_bound, options, keep_dev
):
    default_marker = "python_version >= '3.12'"
    dev_marker = f"python_version {dev_bound}"
    pipfile = f"""
[packages]
six = {{version = "==1.17.0", markers = "{default_marker}"}}

[dev-packages]
SiX = {{version = "==1.12.0", markers = "{dev_marker}"}}
"""
    lock = {
        "_meta": LOCK["_meta"],
        "default": {"six": {"version": "==1.17.0", "markers": default_marker}},
        "develop": {"SiX": {"version": "==1.12.0", "markers": dev_marker}},
    }
    lines = _requirements(
        tmp_path, pipfile, lock, "--dev", "--exclude-index", *mode, *options
    )
    expected = ["six==1.17.0" if options else f"six==1.17.0; {default_marker}"]
    if keep_dev:
        expected.insert(0, f"SiX==1.12.0; {dev_marker}")
    assert lines == expected


@pytest.mark.parametrize("mode", [[], ["--no-lock"]])
@pytest.mark.parametrize(
    "default_marker,dev_marker,keep_both",
    [
        (
            "python_version >= '3.12' and sys_platform == 'win32'",
            "python_version < '3.12' and sys_platform == 'win32'",
            True,
        ),
        (
            "python_full_version >= '3.12'",
            "python_full_version < '3.12'",
            True,
        ),
        (
            "python_version >= '3.12' and python_version < '3.14'",
            "python_version < '3.12'",
            True,
        ),
        (
            "python_version >= '3.12'",
            "python_version < '3.12' or sys_platform == 'win32'",
            False,
        ),
        (
            "python_version >= '3.12' and sys_platform == 'win32'",
            "python_version <= '3.12' and sys_platform == 'win32'",
            False,
        ),
        (
            # Flipped ~= is not semantics-preserving; unanalyzable, so
            # category precedence applies instead of a disjointness claim.
            "python_version >= '3.13'",
            "'3.12' ~= python_version",
            False,
        ),
    ],
)
def test_requirements_compound_python_markers_across_categories(
    tmp_path, mode, default_marker, dev_marker, keep_both
):
    pipfile = f"""
[packages]
six = {{version = "==1.17.0", markers = "{default_marker}"}}

[dev-packages]
SiX = {{version = "==1.12.0", markers = "{dev_marker}"}}
"""
    lock = {
        "_meta": LOCK["_meta"],
        "default": {"six": {"version": "==1.17.0", "markers": default_marker}},
        "develop": {"SiX": {"version": "==1.12.0", "markers": dev_marker}},
    }
    lines = _requirements(tmp_path, pipfile, lock, "--dev", "--exclude-index", *mode)
    expected = [f"six==1.17.0; {default_marker}"]
    if keep_both:
        expected.insert(0, f"SiX==1.12.0; {dev_marker}")
    assert lines == expected


@pytest.mark.parametrize("mode", [[], ["--no-lock"]])
@pytest.mark.parametrize(
    "default_marker,dev_marker,keep_both",
    [
        (
            "sys_platform == 'win32' and python_version < '3.12'",
            "sys_platform == 'linux'",
            True,
        ),
        (
            "sys_platform != 'win32'",
            "sys_platform == 'win32' and python_version >= '3.9'",
            True,
        ),
        (
            # An ``or`` branch can hold on the other platform too, so the
            # markers are not provably disjoint and precedence applies.
            "sys_platform == 'win32' or python_version < '3.12'",
            "sys_platform == 'linux'",
            False,
        ),
    ],
)
def test_requirements_compound_platform_markers_across_categories(
    tmp_path, mode, default_marker, dev_marker, keep_both
):
    pipfile = f"""
[packages]
six = {{version = "==1.17.0", markers = "{default_marker}"}}

[dev-packages]
SiX = {{version = "==1.12.0", markers = "{dev_marker}"}}
"""
    lock = {
        "_meta": LOCK["_meta"],
        "default": {"six": {"version": "==1.17.0", "markers": default_marker}},
        "develop": {"SiX": {"version": "==1.12.0", "markers": dev_marker}},
    }
    lines = _requirements(tmp_path, pipfile, lock, "--dev", "--exclude-index", *mode)
    expected = [f"six==1.17.0; {default_marker}"]
    if keep_both:
        expected.insert(0, f"SiX==1.12.0; {dev_marker}")
    assert lines == expected


@pytest.mark.parametrize("mode", [[], ["--no-lock"]])
@pytest.mark.parametrize(
    "default_marker,dev_marker,keep_both",
    [
        ("platform_machine == 'arm64'", "platform_machine == 'x86_64'", True),
        ("os_name == 'nt'", "os_name == 'posix'", True),
        (
            "platform_system == 'Windows' and python_version < '3.12'",
            "platform_system == 'Linux'",
            True,
        ),
        ("implementation_name != 'cpython'", "implementation_name == 'cpython'", True),
        # Same value on both sides is not disjoint; precedence applies.
        ("platform_machine == 'arm64'", "platform_machine == 'arm64'", False),
        # Different fields can hold at the same time; precedence applies.
        ("platform_machine == 'arm64'", "os_name == 'nt'", False),
        # An ``or`` branch can hold on the other machine too.
        (
            "platform_machine == 'arm64' or python_version < '3.12'",
            "platform_machine == 'x86_64'",
            False,
        ),
        # An unsupported comparison beside a decisive equality must not
        # discard the pin: the sys_platform clauses alone are disjoint.
        (
            "sys_platform == 'win32'",
            "sys_platform == 'linux' and platform_machine in 'x86_64,aarch64'",
            True,
        ),
        # Stripping the extra clause must not turn an OR branch into a
        # bare equality: both markers hold on x86_64 with no extra.
        (
            "platform_machine == 'arm64' or extra != 'fast'",
            "platform_machine == 'x86_64'",
            False,
        ),
    ],
)
def test_requirements_disjoint_equality_markers_across_categories(
    tmp_path, mode, default_marker, dev_marker, keep_both
):
    pipfile = f"""
[packages]
six = {{version = "==1.17.0", markers = "{default_marker}"}}

[dev-packages]
SiX = {{version = "==1.12.0", markers = "{dev_marker}"}}
"""
    lock = {
        "_meta": LOCK["_meta"],
        "default": {"six": {"version": "==1.17.0", "markers": default_marker}},
        "develop": {"SiX": {"version": "==1.12.0", "markers": dev_marker}},
    }
    lines = _requirements(tmp_path, pipfile, lock, "--dev", "--exclude-index", *mode)
    expected = [f"six==1.17.0; {default_marker}"]
    if keep_both:
        expected.insert(0, f"SiX==1.12.0; {dev_marker}")
    assert lines == expected


@pytest.mark.parametrize("mode", [[], ["--no-lock"]])
def test_requirements_os_name_shorthand_split_keeps_both_pins(tmp_path, mode):
    # The os_name shorthand flows into the markers via translate_markers;
    # guard the disjoint check on that path.
    pipfile = """
[packages]
six = {version = "==1.17.0", os_name = "== 'nt'"}

[dev-packages]
SiX = {version = "==1.12.0", os_name = "== 'posix'"}
"""
    lock = {
        "_meta": LOCK["_meta"],
        "default": {"six": {"version": "==1.17.0", "markers": "os_name == 'nt'"}},
        "develop": {"SiX": {"version": "==1.12.0", "markers": "os_name == 'posix'"}},
    }
    lines = _requirements(tmp_path, pipfile, lock, "--dev", "--exclude-index", *mode)
    assert lines == ["SiX==1.12.0; os_name == 'posix'", "six==1.17.0; os_name == 'nt'"]
