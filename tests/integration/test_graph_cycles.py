import json

from tests.integration.package_fixtures import write_wheel


def test_graph_includes_rootless_cycle(pipenv_instance_pypi, tmp_path):
    write_wheel(tmp_path, "cycleb", "1.0", requires=["cyclea==1.0"])
    write_wheel(tmp_path, "cyclea", "1.0", requires=["cycleb==1.0"])
    write_wheel(tmp_path, "cyclec", "1.0")
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as project:
        result = project.pipenv(
            f'run python -m pip install --no-index --find-links "{tmp_path}" cyclea cyclec'
        )
        assert result.returncode == 0, result.stderr
        for command in ("graph", "graph --reverse"):
            result = project.pipenv(f"{command} --json-tree")
            assert result.returncode == 0, result.stderr
            roots = {row["key"]: row for row in json.loads(result.stdout)}
            assert {"cyclea", "cyclec"} <= roots.keys()
            assert "cycleb" not in roots
            (child,) = roots["cyclea"]["dependencies"]
            assert child["key"] == "cycleb"
            assert child["dependencies"] == []
            text = project.pipenv(command)
            assert text.returncode == 0, text.stderr
            for name in ("cyclea", "cycleb", "cyclec"):
                assert name in text.stdout
