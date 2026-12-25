"""Run this file explicitly or set PIPENV_PARITY_SUITE for the dedicated job."""

import os
from pathlib import Path

import pytest

from tests.parity.suite import discover, execute


def pytest_generate_tests(metafunc):
    direct = any(
        Path(arg.split("::")[0]).name == Path(__file__).name
        for arg in metafunc.config.args
    )
    suite = os.environ.get("PIPENV_PARITY_SUITE")
    if not direct and not suite:
        pytest.skip("Dedicated resolver parity suite", allow_module_level=True)
    metafunc.parametrize("builder", discover(suite or "core"), ids=lambda b: b.id)


@pytest.mark.lock
def test_resolver_parity(builder, pipenv_instance_file_pypi, tmp_path):
    base = Path(__file__).resolve().parents[2] / "test-reports" / "parity"
    reports = Path(
        os.environ.get("PARITY_REPORT_DIR", base / tmp_path.parent.name)
    ).resolve()
    with pipenv_instance_file_pypi(pipfile=False) as project:
        execute(
            builder,
            Path(project.path),
            reports,
            extended=os.environ.get("PIPENV_PARITY_SUITE") == "extended",
            candidate=os.environ.get("PIPENV_PARITY_CANDIDATE") == "1",
        )
