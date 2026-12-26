"""Lock freshness for ``--group``/``--optional`` manifest edits (T12).

A manifest edit made through ``pipenv install --group`` changes
``project.pipfile.calculate_hash()``; the pylock.toml written by the
previous resolve records the pre-edit hash, so the deploy-style check in
``handle_lockfile`` must fail. Uses the offline file:// index fixture.
"""

from pathlib import Path

import pytest

from pipenv.utils.pylock import PylockFile

PYPROJECT = """\
[project]
name = "demo"
version = "0.1.0"
requires-python = ">=3.8"
dependencies = []

[dependency-groups]
test = []
"""


@pytest.mark.install
@pytest.mark.basic
def test_group_install_makes_pylock_stale(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi(pipfile=False) as p:
        project_dir = Path(p.path)
        (project_dir / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")

        locked = p.pipenv(f"lock --pypi-mirror {p.index_url}")
        assert locked.returncode == 0, locked.stdout + locked.stderr

        pylock_path = project_dir / "pylock.toml"
        assert pylock_path.exists()
        recorded = PylockFile.from_path(pylock_path).pipfile_hash
        assert recorded, "pipenv lock should record a pipfile hash in pylock.toml"

        # Edit the manifest through the --group selector (no re-lock).
        install = p.pipenv(
            f"install --group test six --skip-lock --pypi-mirror {p.index_url}"
        )
        assert install.returncode == 0, install.stdout + install.stderr
        text = (project_dir / "pyproject.toml").read_text(encoding="utf-8")
        assert "six" in text

        # The lock was not refreshed by --skip-lock: the recorded hash is stale.
        assert PylockFile.from_path(pylock_path).pipfile_hash == recorded

        # The deploy check flags the manifest as changed.
        deploy = p.pipenv(f"install --deploy --pypi-mirror {p.index_url}")
        output = " ".join((deploy.stdout + deploy.stderr).split())
        assert deploy.returncode != 0, output
        assert "out of date" in output


@pytest.mark.install
@pytest.mark.parametrize(
    ("manifest", "selector", "group"),
    [(PYPROJECT, "--group test", "test"), ("[dependency-groups]\napp = []\n", "", "app")],
)
def test_group_install_and_upgrade(pipenv_instance_file_pypi, manifest, selector, group):
    with pipenv_instance_file_pypi(pipfile=False) as p:
        root = Path(p.path)
        source = f'[[tool.pipenv.source]]\nname="local"\nurl="{p.index_url}"\nverify_ssl=true\n'
        (root / "pyproject.toml").write_text(manifest + source, encoding="utf-8")
        result = p.pipenv(f"install {selector} six==1.16.0")
        assert result.returncode == 0, result.stdout + result.stderr
        lock = root / "pylock.toml"
        [package] = PylockFile.from_path(lock).packages
        assert package["version"] == "1.16.0"
        assert f"'{group}' in dependency_groups" in package["marker"]
        result = p.pipenv('run python -c "import six; print(six.__version__)"')
        assert result.returncode == 0, result.stdout + result.stderr
        assert "1.16.0" in result.stdout
        result = p.pipenv(f"upgrade {selector} six==1.17.0")
        assert result.returncode == 0, result.stdout + result.stderr
        [package] = PylockFile.from_path(lock).packages
        assert package["version"] == "1.17.0"
        assert f"'{group}' in dependency_groups" in package["marker"]


def test_clean_sync_and_export_application_group(pipenv_instance_file_pypi):
    with pipenv_instance_file_pypi(pipfile=False) as p:
        root = Path(p.path)
        (root / "pyproject.toml").write_text(
            '[dependency-groups]\napp = ["six==1.16.0"]\ntest = ["idna==2.7"]\n'
            f'[[tool.pipenv.source]]\nname="local"\nurl="{p.index_url}"\nverify_ssl=true\n',
            encoding="utf-8",
        )
        result = p.pipenv("lock")
        assert result.returncode == 0, result.stdout + result.stderr
        lock = root / "pylock.toml"
        before = lock.read_bytes()
        pylock = PylockFile.from_path(lock)
        assert "app" in pylock.default_groups
        assert "app" not in pylock.dependency_groups
        assert pylock.groups_for_categories(["app"]) == {"app"}
        for command in ("requirements", "requirements --no-lock"):
            result = p.pipenv(command)
            assert "six==1.16.0" in result.stdout
            assert "idna" not in result.stdout
        result = p.pipenv("sync")
        assert result.returncode == 0, result.stdout + result.stderr
        result = p.pipenv('run python -c "import six; print(six.__version__)"')
        assert "1.16.0" in result.stdout
        assert before == lock.read_bytes()
