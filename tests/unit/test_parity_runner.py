import json
import sys

import pytest

from tests.integration.package_fixtures import add_to_index
from tests.parity import runner
from tests.parity.contract import BACKENDS, Case, Pin, example


@pytest.mark.parametrize("in_process", [False, True])
def test_dispatch(tmp_path, monkeypatch, in_process):
    index = tmp_path / "index"
    add_to_index(index, "leaf", "1.0")
    case = Case(
        "backtracking",
        "backtracking",
        f'[[source]]\nname="local"\nurl="{index.as_uri()}"\nverify_ssl=true\n'
        '[packages]\nleaf="==1.0"\n',
        (Pin("leaf", "1.0"),),
    )
    monkeypatch.setenv("PIPENV_RESOLVER", "wrong")
    monkeypatch.setenv("PIP_NO_INDEX", "1")
    monkeypatch.setenv("PIPENV_PYPI_MIRROR", "https://invalid.example")
    for backend in BACKENDS:
        root = tmp_path / backend
        root.mkdir()
        (root / ".env").write_text("PIP_NO_INDEX=1\n")
        outcome = runner.run(case, backend, root, in_process=in_process)
        assert outcome.failure is None
        assert outcome.dispatched == (backend,)
        assert json.loads(outcome.lock)["default"]["leaf"]["version"] == "==1.0"
        assert (root / ".venv").is_dir()


@pytest.mark.parametrize(
    "trace", ["", "child pure-python\n", "parent pip\n", "child pip\nchild pure-python\n"]
)
def test_bad_dispatch(tmp_path, monkeypatch, trace):
    def fake(root, *args, **kwargs):
        (root / ".dispatch").write_text(trace)
        return 0, ""

    monkeypatch.setattr(runner, "command", fake)
    assert runner.run(example()[0], "pip", tmp_path).failure == "dispatch"


def test_timeout(tmp_path):
    assert runner.run(example()[0], "pip", tmp_path, timeout=0.001).failure == "timeout"


def test_network_and_output_limit(tmp_path):
    code, text = runner.command(
        tmp_path,
        [
            sys.executable,
            "-c",
            "import socket; print('x'*100000,flush=True); socket.getaddrinfo('example.invalid', 80)",
        ],
    )
    assert code and "nonlocal parity request" in text
    assert len(text) == 65536


def test_crash_cannot_count_as_expected_conflict():
    output = "conflicting dependencies\nTraceback (most recent call last):"
    assert runner._failure(1, output) == "crash"
