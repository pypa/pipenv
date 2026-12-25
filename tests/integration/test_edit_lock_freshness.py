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
