import json
import os
import re
import sys
from pathlib import Path

import pytest

from pipenv.utils.processes import subprocess_run
from pipenv.utils.shell import normalize_drive, temp_environ
from tests.integration.package_fixtures import write_wheel


@pytest.mark.cli
def test_pipenv_where(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("--where")
        assert c.returncode == 0
        assert normalize_drive(p.path) in c.stdout


@pytest.mark.cli
def test_pipenv_venv(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("install jdcal")
        assert c.returncode == 0
        c = p.pipenv("--venv")
        assert c.returncode == 0
        venv_path = c.stdout.strip()
        assert os.path.isdir(venv_path)


@pytest.mark.cli
def test_pipenv_py(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("--python python")
        assert c.returncode == 0
        c = p.pipenv("--py")
        assert c.returncode == 0
        python = c.stdout.strip()
        assert os.path.basename(python).startswith("python")


@pytest.mark.cli
def test_pipenv_site_packages(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("--python python --site-packages")
        assert c.returncode == 0
        assert "Making site-packages available" in c.stderr

        # no-global-site-packages.txt under stdlib dir should not exist.
        c = p.pipenv(
            "run python -c \"import sysconfig; print(sysconfig.get_path('stdlib'))\""
        )
        assert c.returncode == 0
        stdlib_path = c.stdout.strip()
        assert not os.path.isfile(
            os.path.join(stdlib_path, "no-global-site-packages.txt")
        )


@pytest.mark.cli
def test_pipenv_support(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("--support")
        assert c.returncode == 0
        assert c.stdout


@pytest.mark.cli
def test_pipenv_remove(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("--python python")
        assert c.returncode == 0
        c = p.pipenv("--venv")
        assert c.returncode == 0
        venv_path = c.stdout.strip()
        assert os.path.isdir(venv_path)

        c = p.pipenv("remove")
        assert c.returncode == 0
        assert c.stdout
        assert not os.path.isdir(venv_path)


@pytest.mark.cli
def test_pipenv_rm_deprecated(pipenv_instance_file_pypi):
    """--rm still works but emits a deprecation warning."""
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("--python python")
        assert c.returncode == 0
        c = p.pipenv("--venv")
        assert c.returncode == 0
        venv_path = c.stdout.strip()
        assert os.path.isdir(venv_path)

        c = p.pipenv("--rm")
        assert c.returncode == 0
        assert "deprecated" in c.stderr.lower()
        assert not os.path.isdir(venv_path)


@pytest.fixture()
def graph_project(pipenv_instance_pypi, tmp_path):
    write_wheel(tmp_path, "graphaux", "1.0")
    write_wheel(tmp_path, "graphleaf", "1.0")
    write_wheel(tmp_path, "graphmiddle", "1.0", requires=["graphleaf==1.0"])
    root = write_wheel(
        tmp_path, "graphroot", "1.0", requires=["graphaux==1.0", "graphmiddle==1.0"]
    )
    with pipenv_instance_pypi(index_url=tmp_path.as_uri()) as project:
        result = project.pipenv(
            f'run python -m pip install --no-index --find-links "{tmp_path}" "{root}"'
        )
        assert result.returncode == 0, result.stderr
        yield project


@pytest.mark.cli
def test_pipenv_graph(graph_project):
    graph = graph_project.pipenv("graph")
    assert graph.returncode == 0, graph.stderr
    assert "graphroot==1.0" in graph.stdout
    assert "graphmiddle" in graph.stdout

    graph_json = graph_project.pipenv("graph --json")
    assert graph_json.returncode == 0, graph_json.stderr
    edges = {
        entry["package"]["key"]: [dep["key"] for dep in entry["dependencies"]]
        for entry in json.loads(graph_json.stdout)
    }
    assert set(edges["graphroot"]) == {"graphaux", "graphmiddle"}
    assert edges["graphmiddle"] == ["graphleaf"]

    graph_tree = graph_project.pipenv("graph --json-tree")
    assert graph_tree.returncode == 0, graph_tree.stderr
    root = next(
        node for node in json.loads(graph_tree.stdout) if node["key"] == "graphroot"
    )
    branches = {node["key"]: node["dependencies"] for node in root["dependencies"]}
    assert set(branches) == {"graphaux", "graphmiddle"}
    assert [node["key"] for node in branches["graphmiddle"]] == ["graphleaf"]


@pytest.mark.cli
def test_pipenv_graph_reverse(graph_project):
    text = graph_project.pipenv("graph --reverse")
    assert text.returncode == 0, text.stderr
    assert "graphmiddle==1.0 [requires: graphleaf==1.0]" in text.stdout

    flat = graph_project.pipenv("graph --reverse --json")
    assert flat.returncode == 0, flat.stderr
    edges = {
        entry["package"]["key"]: [dep["key"] for dep in entry["dependencies"]]
        for entry in json.loads(flat.stdout)
    }
    assert edges["graphleaf"] == ["graphmiddle"]
    assert edges["graphmiddle"] == ["graphroot"]
    assert edges["graphroot"] == []

    result = graph_project.pipenv("graph --reverse --json-tree")
    assert result.returncode == 0, result.stderr
    roots = {node["key"]: node["dependencies"] for node in json.loads(result.stdout)}
    assert [node["key"] for node in roots["graphaux"]] == ["graphroot"]
    (middle,) = roots["graphleaf"]
    assert middle["key"] == "graphmiddle"
    assert [dep["key"] for dep in middle["dependencies"]] == ["graphroot"]


@pytest.mark.skip(
    reason="There is a disputed vulnerability about pip 24.0 messing up this test."
)
@pytest.mark.cli
@pytest.mark.needs_internet(reason="required by check")
@pytest.mark.skip("This test will be revisited with the safety changes")
def test_pipenv_check(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("install pyyaml")
        assert c.returncode == 0
        c = p.pipenv("check --use-installed")
        assert c.returncode != 0
        assert "pyyaml" in c.stdout
        c = p.pipenv("uninstall pyyaml")
        assert c.returncode == 0
        c = p.pipenv("install six")
        assert c.returncode == 0
        c = p.pipenv("run python -m pip install --upgrade pip")
        assert c.returncode == 0
        # Note: added
        # 51457: py <=1.11.0 resolved (1.11.0 installed)!
        # this is installed via pytest, and causes a false positive
        # https://github.com/pytest-dev/py/issues/287
        # the issue above is still not resolved.
        # added also 51499
        # https://github.com/pypa/wheel/issues/481
        c = p.pipenv("check --use-installed --ignore 35015 -i 51457 -i 51499")
        assert c.returncode == 0
        assert "Ignoring" in c.stderr


@pytest.mark.cli
@pytest.mark.needs_internet(reason="required by check")
@pytest.mark.parametrize("category", ["CVE", "packages"])
@pytest.mark.skip("This test will be revisited with the safety changes")
def test_pipenv_check_checks_lockfile_categories(pipenv_instance_file_pypi, category):
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv(f"install wheel==0.37.1 --categories={category}")
        assert c.returncode == 0
        c = p.pipenv(f"check --categories={category}")
        # With rich output, the returncode might be different but we still want to ensure
        # the check identifies the vulnerability
        assert "wheel" in c.stdout


@pytest.mark.cli
@pytest.mark.skipif(
    sys.version_info[:2] == (3, 8) and os.name == "nt",
    reason="This test is not working om Windows Python 3. 8",
)
def test_pipenv_clean(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        with open("setup.py", "w") as f:
            f.write('from setuptools import setup; setup(name="empty")')
        c = p.pipenv("install -e .")
        assert c.returncode == 0
        c = p.pipenv(f"run pip install -i {p.index_url} six")
        assert c.returncode == 0
        c = p.pipenv("clean")
        assert c.returncode == 0
        assert "six" in c.stdout, f"{c.stdout} -- STDERR: {c.stderr}"


@pytest.mark.cli
@pytest.mark.clean
def test_pipenv_sync_clean(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("install six")
        assert c.returncode == 0
        c = p.pipenv(f"run pip install -i {p.index_url} jdcal")
        assert c.returncode == 0
        c = p.pipenv("sync")
        assert c.returncode == 0
        assert "jdcal" in p.pipenv("run pip freeze").stdout.lower()
        c = p.pipenv("sync --clean")
        assert c.returncode == 0, f"{c.stdout} -- STDERR: {c.stderr}"
        assert "Uninstalling jdcal" in c.stdout
        freeze = p.pipenv("run pip freeze").stdout.lower()
        assert "jdcal" not in freeze
        assert "six" in freeze


@pytest.mark.cli
def test_venv_envs(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        assert p.pipenv("--envs").stdout


@pytest.mark.cli
def test_bare_output(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        assert p.pipenv("").stdout


@pytest.mark.cli
def test_scripts(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        with open(p.pipfile_path, "w") as f:
            contents = """
[scripts]
pyver = "which python"
            """.strip()
            f.write(contents)
        c = p.pipenv("scripts")
        assert "pyver" in c.stdout
        assert "which python" in c.stdout


@pytest.mark.cli
def test_help(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        assert p.pipenv("--help").stdout


@pytest.mark.cli
@pytest.mark.skipif(os.name == "nt", reason="man is not available on Windows")
def test_man(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi():
        c = subprocess_run(["pipenv", "--man"])
        assert c.returncode == 0, c.stderr


@pytest.mark.cli
def test_install_parse_error(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        # Make sure unparsable packages don't wind up in the pipfile
        # Escape $ for shell input
        with open(p.pipfile_path, "w") as f:
            contents = """
[packages]

[dev-packages]
            """.strip()
            f.write(contents)
        c = p.pipenv("install requests u/\\/p@r\\$34b13+pkg")
        assert c.returncode != 0
        assert "u/\\/p@r$34b13+pkg" not in p.pipfile["packages"]


@pytest.mark.skip(reason="This test clears the cache that other tests may be using.")
@pytest.mark.cli
def test_pipenv_clear(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("--clear")
        assert c.returncode == 0
        assert "Clearing caches" in c.stdout


@pytest.mark.outdated
@pytest.mark.parametrize("backend", ["pip", "pure-python"])
def test_pipenv_outdated_prerelease(pipenv_instance_pypi, tmp_path, monkeypatch, backend):
    from tests.integration.package_fixtures import add_to_index

    monkeypatch.setenv("PIPENV_RESOLVER", backend)
    index = tmp_path / "simple"
    for name in ("pinned", "unpinned"):
        add_to_index(index, name, "1.0")
        add_to_index(index, name, "2.0rc1")

    with pipenv_instance_pypi(index_url=index.as_uri()) as p:
        p._pipfile.install("pinned", "==1.0")
        p._pipfile.install("unpinned", "*")
        result = p.pipenv("install")
        assert result.returncode == 0, result.stderr

        def snapshot():
            installed = p.pipenv("run pip freeze")
            assert installed.returncode == 0, installed.stderr
            return (
                p.pipfile_path.read_bytes(),
                p.lockfile_path.read_bytes(),
                installed.stdout,
            )

        before = snapshot()
        assert "pinned==1.0" in before[2].splitlines()
        assert "unpinned==1.0" in before[2].splitlines()
        for mode in ("--outdated", "--dry-run"):
            result = p.pipenv(f"update {mode}")
            assert result.returncode == 0, result.stderr
            assert "2.0rc1" not in result.stdout + result.stderr
            assert snapshot() == before

        def check_prerelease(command, before):
            result = p.pipenv(command)
            assert result.returncode == 1, result.stderr
            assert (
                "Package 'unpinned' out-of-date: '1.0' installed, '2.0rc1' available"
                in result.stdout
            )
            assert "Skipped Update of Package pinned" in result.stderr
            assert "2.0rc1 available." in " ".join(result.stderr.split())
            assert snapshot() == before

        for mode in ("--outdated", "--dry-run"):
            check_prerelease(f"update {mode} --pre", before)

        with p.pipfile_path.open("a") as pipfile:
            pipfile.write("\n[pipenv]\nallow_prereleases = true\n")
        before = snapshot()
        for mode in ("--outdated", "--dry-run"):
            check_prerelease(f"update {mode}", before)


@pytest.mark.cli
def test_pipenv_verify_without_pipfile(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi(pipfile=False) as p:
        c = p.pipenv("verify")
        assert c.returncode == 1
        assert "No Pipfile present at project home." in c.stderr


@pytest.mark.cli
def test_pipenv_verify_without_pipfile_lock(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("verify")
        assert c.returncode == 1
        assert "Pipfile.lock is out-of-date." in c.stderr


@pytest.mark.cli
def test_pipenv_verify_locked_passing(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        p.pipenv("lock")
        c = p.pipenv("verify")
        assert c.returncode == 0
        assert "Pipfile.lock is up-to-date." in c.stdout


@pytest.mark.cli
def test_pipenv_verify_locked_outdated_failing(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi() as p:
        p.pipenv("lock")

        # modify the Pipfile
        pf = Path(p.path).joinpath("Pipfile")
        pf_data = pf.read_text()
        pf_new = re.sub(r"\[packages\]", '[packages]\nrequests = "*"', pf_data)
        pf.write_text(pf_new)

        c = p.pipenv("verify")
        assert c.returncode == 1
        assert "Pipfile.lock is out-of-date." in c.stderr


@pytest.mark.cli
def test_pipenv_version_envvar_does_not_interfere(pipenv_instance_file_pypi, monkeypatch):
    """Setting PIPENV_VERSION env var should not cause an error (issue #5627)."""
    monkeypatch.setenv("PIPENV_VERSION", "2024.0.2")
    with pipenv_instance_file_pypi() as p:
        c = p.pipenv("--version")
        assert c.returncode == 0
        assert "pipenv, version" in c.stdout


@pytest.mark.cli
def test_directory_with_leading_dash(pipenv_instance_file_pypi):
    with temp_environ(), pipenv_instance_file_pypi() as p:
        c = p.pipenv("run pip freeze")
        assert c.returncode == 0
        c = p.pipenv("--venv")
        assert c.returncode == 0
        venv_path = c.stdout.strip()
        assert os.path.isdir(venv_path)
