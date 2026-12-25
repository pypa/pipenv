import sys
from unittest.mock import Mock

from pipenv.cli.command import cli
from pipenv.routines import clean


def test_clean_receives_global_pypi_mirror(monkeypatch, tmp_path):
    mirror = "https://mirror.example.org/simple"
    do_clean = Mock()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(clean, "do_clean", do_clean)
    monkeypatch.setattr(
        sys, "argv", ["pipenv", "--pypi-mirror", mirror, "clean", "--dry-run"]
    )

    assert cli() == 0
    do_clean.assert_called_once()
    assert do_clean.call_args.kwargs["pypi_mirror"] == mirror
    assert do_clean.call_args.kwargs["dry_run"] is True
