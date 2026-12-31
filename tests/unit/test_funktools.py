import pytest

from pipenv.utils.funktools import _is_iterable, dedup, unnest


def test_unnest():
    nested_iterable = (
        1234,
        (3456, 4398345, (234234)),
        (2396, (928379, 29384, (293759, 2347, (2098, 7987, 27599)))),
    )
    assert list(unnest(nested_iterable)) == [
        1234,
        3456,
        4398345,
        234234,
        2396,
        928379,
        29384,
        293759,
        2347,
        2098,
        7987,
        27599,
    ]


@pytest.mark.parametrize(
    "iterable, result",
    [
        [["abc", "def"], True],
        [("abc", "def"), True],
        ["abcdef", True],
        [None, False],
        [1234, False],
    ],
)
def test_is_iterable(iterable, result):
    assert _is_iterable(iterable) is result


def test_unnest_none():
    assert list(unnest(None)) == [None]


def test_dedup():
    dup_strings = ["abcde", "fghij", "klmno", "pqrst", "abcde", "klmno"]
    assert list(dedup(dup_strings)) == [
        "abcde",
        "fghij",
        "klmno",
        "pqrst",
    ]
    dup_ints = (12345, 56789, 12345, 54321, 98765, 54321)
    assert list(dedup(dup_ints)) == [12345, 56789, 54321, 98765]


def _readonly_handler(monkeypatch):
    import errno

    from pipenv.utils import funktools

    monkeypatch.setattr(funktools, "is_readonly_path", lambda path: True)
    monkeypatch.setattr(funktools, "set_write_bit", lambda path: None)
    return funktools, errno


@pytest.mark.parametrize("legacy", [False, True])
def test_handle_remove_readonly_stops_after_successful_retry(monkeypatch, legacy):
    funktools, errno = _readonly_handler(monkeypatch)
    calls = []
    exc = PermissionError(errno.EACCES, "denied")
    if legacy:
        exc = (PermissionError, exc, None)

    funktools.handle_remove_readonly(calls.append, "example", exc)

    assert calls == ["example"]


def test_handle_remove_readonly_missing_file_on_retry_is_harmless(monkeypatch):
    funktools, errno = _readonly_handler(monkeypatch)
    calls = []

    def remove(path):
        calls.append(path)
        raise FileNotFoundError(errno.ENOENT, "gone")

    funktools.handle_remove_readonly(
        remove, "example", PermissionError(errno.EACCES, "denied")
    )

    assert calls == ["example"]


def test_handle_remove_readonly_propagates_unrelated_retry_error(monkeypatch):
    funktools, errno = _readonly_handler(monkeypatch)
    calls = []

    def remove(path):
        calls.append(path)
        raise OSError(errno.EINVAL, "invalid")

    with pytest.raises(OSError) as excinfo:
        funktools.handle_remove_readonly(
            remove, "example", PermissionError(errno.EACCES, "denied")
        )

    assert excinfo.value.errno == errno.EINVAL
    assert calls == ["example"]


def test_handle_remove_readonly_persistent_failure_one_arg_callback(
    monkeypatch, tmp_path
):
    funktools, errno = _readonly_handler(monkeypatch)
    target = tmp_path / "example"
    target.touch()
    calls = []

    def remove(path):
        calls.append(path)
        raise PermissionError(errno.EACCES, "denied")

    with pytest.warns(ResourceWarning, match="Unable to remove file"):
        funktools.handle_remove_readonly(
            remove, str(target), PermissionError(errno.EACCES, "denied")
        )

    assert calls == [str(target)]


def test_handle_remove_readonly_dir_retry_uses_one_arg_callback(monkeypatch, tmp_path):
    # shutil.rmtree hands the handler os.rmdir for directories, which
    # takes no ignore_errors kwarg; once the contents are cleared the
    # retry must stay one-argument.
    funktools, errno = _readonly_handler(monkeypatch)
    monkeypatch.setattr(funktools, "_wait_for_files", lambda path: None)
    calls = []

    def remove(path):
        calls.append(path)
        if len(calls) == 1:
            raise PermissionError(errno.EACCES, "denied")

    funktools.handle_remove_readonly(
        remove, str(tmp_path), PermissionError(errno.EACCES, "denied")
    )

    assert calls == [str(tmp_path), str(tmp_path)]


def test_handle_remove_readonly_dir_persistent_failure_warns(monkeypatch, tmp_path):
    funktools, errno = _readonly_handler(monkeypatch)
    monkeypatch.setattr(funktools, "_wait_for_files", lambda path: None)
    calls = []

    def remove(path):
        calls.append(path)
        raise PermissionError(errno.EACCES, "denied")

    with pytest.warns(ResourceWarning, match="Unable to remove file"):
        funktools.handle_remove_readonly(
            remove, str(tmp_path), PermissionError(errno.EACCES, "denied")
        )

    assert calls == [str(tmp_path), str(tmp_path)]


def test_wait_for_files_reports_unremovable_contents(monkeypatch, tmp_path):
    # A directory whose contents cannot be unlinked must report them
    # once the shared deadline passes, not loop on the directory.
    import errno
    from pathlib import Path

    from pipenv.utils import funktools

    target = tmp_path / "ro" / "sub" / "f"
    target.parent.mkdir(parents=True)
    target.touch()
    monkeypatch.setattr(funktools, "DIRECTORY_CLEANUP_TIMEOUT", 0.05)

    def deny_unlink(self, missing_ok=False):
        raise PermissionError(errno.EACCES, "denied")

    monkeypatch.setattr(Path, "unlink", deny_unlink)

    assert funktools._wait_for_files(tmp_path / "ro") == [str(target)]


def test_wait_for_files_clears_nested_readonly_dirs(tmp_path):
    import shutil
    import sys

    from pipenv.utils import funktools

    sub = tmp_path / "ro" / "sub"
    sub.mkdir(parents=True)
    (sub / "f").touch()
    sub.chmod(0o555)
    sub.parent.chmod(0o555)
    try:
        key = "onexc" if sys.version_info >= (3, 12) else "onerror"
        shutil.rmtree(tmp_path / "ro", **{key: funktools.handle_remove_readonly})
        assert not (tmp_path / "ro").exists()
    finally:
        for path in (sub, sub.parent):
            if path.exists():
                path.chmod(0o755)
