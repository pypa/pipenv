from pathlib import Path

import pytest

from pipenv.utils.shell import chdir


@pytest.mark.parametrize("path", [None, ""])
def test_chdir_without_path_keeps_working_directory(path):
    original = Path.cwd()
    with chdir(path):
        assert Path.cwd() == original
