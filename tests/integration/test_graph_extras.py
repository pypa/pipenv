import pytest

from pipenv.project import Project
from pipenv.routines.update import _detect_conflicts, get_reverse_dependencies
from tests.integration.package_fixtures import write_wheel


@pytest.mark.parametrize("bounds", [(">=1", "<3"), ("<3", ">=1")])
def test_update_checks_both_active_extra_bounds(pipenv_instance_pypi, tmp_path, bounds):
    write_wheel(tmp_path, "dep", "2.0")
    write_wheel(
        tmp_path,
        "lib",
        "1.0",
        requires=[f'dep{bound}; extra == "foo"' for bound in bounds],
        extras=["foo"],
    )
    write_wheel(tmp_path, "app", "1.0", requires=["lib[foo]"])
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as project:
        result = project.pipenv(
            f'run python -m pip install --no-index --find-links "{tmp_path}" app'
        )
        assert result.returncode == 0, result.stderr
        dependents = get_reverse_dependencies(Project())
        assert _detect_conflicts(["dep==4"], dependents, {})
        assert _detect_conflicts(["dep==0"], dependents, {})
        assert not _detect_conflicts(["dep==2"], dependents, {})
