from pipenv.project import Project
from pipenv.routines.update import get_reverse_dependencies
from tests.integration.package_fixtures import add_to_index


def test_outdated_reports_direct_requirement_without_losing_transitive_updates(
    pipenv_instance_pypi, tmp_path
):
    add_to_index(tmp_path, "chainroot", "1.0", requires=["chainmiddle"])
    add_to_index(tmp_path, "chainmiddle", "1.0", requires=["chainleaf<3"])
    add_to_index(tmp_path, "chainleaf", "2.0")
    add_to_index(tmp_path, "chainleaf", "3.0")
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as project:
        project._pipfile.install("chainroot", "==1.0")
        project._pipfile.install("chainleaf", "*")
        result = project.pipenv("install")
        assert result.returncode == 0, result.stderr

        result = project.pipenv("update --outdated")
        assert result.returncode == 0, result.stderr
        assert "chainleaf" in result.stderr
        assert "<3 required" in " ".join(result.stderr.split())

        installed = Project()
        assert get_reverse_dependencies(installed)["chainleaf"] == {
            ("chainmiddle", "<3"),
            ("chainroot", "Any"),
        }
        direct = installed.environment.reverse_dependencies()
        assert direct["chainleaf"]["parents"] == {"chainmiddle"}
        assert direct["chainleaf"]["required"] == "<3"
