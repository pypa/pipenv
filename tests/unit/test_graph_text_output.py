"""The tree that ``pipenv graph`` prints matches the dependencies it was given."""

import io
import sys
from unittest import mock

import pytest

from pipenv.patched.pip._vendor.rich.console import Console
from pipenv.routines import graph
from pipenv.routines.graph import do_graph

UNICODE_TREE = """\
tablib==3.10.0
wheel==0.47.0
├── packaging [required: >=24.0, installed: 26.4]
│   └── nested [required: Any, installed: 1.0]
└── other [required: Any, installed: 1.0]
    └── nested [required: Any, installed: 1.0]
zipp==4.0.0
└── wheel [required: Any, installed: 0.47.0]
"""
ASCII_TREE = """\
tablib==3.10.0
wheel==0.47.0
  - packaging [required: >=24.0, installed: 26.4]
    - nested [required: Any, installed: 1.0]
zipp==4.0.0
  - wheel [required: Any, installed: 0.47.0]
"""


def _graph_output(monkeypatch, tree, *, force_terminal=False, **kwargs):
    buffer = io.StringIO()
    console = Console(
        file=buffer,
        width=80,
        highlight=False,
        force_terminal=force_terminal,
        color_system="standard" if force_terminal else None,
    )
    monkeypatch.setattr(graph, "console", console)
    result = mock.MagicMock(stdout=tree, stderr="", returncode=0)
    monkeypatch.setattr(graph, "run_command", lambda *a, **k: result)
    project = mock.MagicMock()
    project.venv_locator.python.return_value = sys.executable
    project.venv_locator.exists = True
    project.s.is_verbose.return_value = False

    with pytest.raises(SystemExit) as excinfo:
        do_graph(project, **kwargs)

    assert excinfo.value.code == 0
    return buffer.getvalue()


@pytest.mark.parametrize(
    ("tree", "branch"), [(UNICODE_TREE, "└── "), (ASCII_TREE, "  - ")]
)
def test_graph_ignores_the_dependencies_of_ignored_packages(monkeypatch, tree, branch):
    assert _graph_output(monkeypatch, tree) == (
        f"tablib==3.10.0\nzipp==4.0.0\n{branch}wheel [required: Any, installed: 0.47.0]\n"
    )


def test_graph_reverse_keeps_ignored_packages(monkeypatch):
    tree = "wheel==0.47.0\n└── zipp==4.0.0 [requires: wheel]\n"

    assert _graph_output(monkeypatch, tree, reverse=True) == tree


def test_graph_does_not_wrap_long_lines(monkeypatch):
    tree = f"root==1.0\n└── {'x' * 60} [required: >=1.0, installed: 1.5]\n"

    assert _graph_output(monkeypatch, tree) == tree


def test_graph_only_top_level_packages_are_bold(monkeypatch):
    output = _graph_output(monkeypatch, UNICODE_TREE, force_terminal=True)
    bold = [line for line in output.splitlines() if "\x1b[1m" in line]

    assert [line[4:].split("==")[0] for line in bold] == ["tablib", "zipp"]
