import sys

import pytest

from pipenv.patched.pip._vendor.rich.console import Console
from pipenv.utils import pylock as pylock_module
from pipenv.utils.pylock import PylockFile, PylockVersionError

PACKAGE = """
[[packages]]
name = 'click'
version = '8.5.0'
"""


def _write(tmp_path, lock_version):
    path = tmp_path / "pylock.toml"
    path.write_text(
        f"lock-version = '{lock_version}'\ncreated-by = 'test-tool'\n{PACKAGE}"
    )
    return path


def test_newer_minor_lock_version_loads_with_a_warning(tmp_path, monkeypatch):
    warnings = []
    monkeypatch.setattr(
        pylock_module.err, "print", lambda message, **kwargs: warnings.append(message)
    )

    path = _write(tmp_path, "1.1")
    pylock = PylockFile.from_path(path)
    PylockFile.from_path(path)

    assert pylock.lock_version == "1.1"
    assert [p["name"] for p in pylock.packages] == ["click"]
    assert len(warnings) == 1
    assert "lock-version 1.1" in warnings[0]


@pytest.mark.parametrize(
    "dirname",
    [
        "proj[dev]",
        "proj[/]",
        pytest.param(
            ":smile:",
            marks=pytest.mark.skipif(
                sys.platform == "win32",
                reason="colons are not valid in Windows paths",
            ),
        ),
    ],
)
def test_newer_minor_warning_prints_bracketed_path_literally(
    tmp_path, monkeypatch, capsys, dirname
):
    monkeypatch.setattr(pylock_module, "err", Console(width=240, stderr=True))

    directory = tmp_path.joinpath(*dirname.split("/"))
    directory.mkdir(parents=True)
    path = _write(directory, "1.1")
    pylock = PylockFile.from_path(path)

    assert pylock.lock_version == "1.1"
    assert str(path) in capsys.readouterr().err


def test_supported_lock_version_loads_without_a_warning(tmp_path, monkeypatch):
    warnings = []
    monkeypatch.setattr(
        pylock_module.err, "print", lambda message, **kwargs: warnings.append(message)
    )

    PylockFile.from_path(_write(tmp_path, "1.0"))

    assert warnings == []


@pytest.mark.parametrize(
    "lock_version, message",
    [
        ("2.0", "Unsupported lock-version"),
        ("0.9", "Unsupported lock-version"),
        ("1", "Invalid lock-version"),
        ("one.0", "Invalid lock-version"),
    ],
)
def test_unsupported_or_invalid_lock_version_raises(tmp_path, lock_version, message):
    with pytest.raises(PylockVersionError, match=message):
        PylockFile.from_path(_write(tmp_path, lock_version))


@pytest.mark.parametrize("lock_version", ["1.0", "1.1", "0", "false"])
def test_lock_version_requires_toml_string(tmp_path, lock_version):
    path = tmp_path / "pylock.toml"
    path.write_text(f"lock-version = {lock_version}\ncreated-by = 'test-tool'\n{PACKAGE}")

    with pytest.raises(PylockVersionError, match="Invalid lock-version"):
        PylockFile.from_path(path)
