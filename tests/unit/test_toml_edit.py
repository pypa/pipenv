"""Unit tests for pipenv.utils.toml_edit."""

import shutil

import pytest

from pipenv.utils.toml_edit import edit_toml, stage, unified_diff
from pipenv.vendor.tomlkit.exceptions import TOMLKitError

ORIGINAL_BYTES = b"original bytes\n"
STAGED_ORIGINAL = b"staged original"
OTHER_ORIGINAL = b"other original"
OTHER_MODIFIED = b"other modified"
MODIFIED = b"modified"
ORIGINAL = b"original"
CRLF = b"\r\n"
LF = b"\n"
ADDED_CRLF = b"[added]\r\n"

BASE_DOC = (
    "# top comment\n"
    "a = 1\n"
    "\n"
    "[keep]\n"
    'b = "keep"  # trailing comment\n'
    "\n"
    "[tool.changes]\n"
    "x = 1\n"
)


def _write(path, text, encoding="utf-8"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding=encoding, newline="")


def test_edit_toml_adds_table_untouched_sections_byte_identical(tmp_path):
    target = tmp_path / "pyproject.toml"
    _write(target, BASE_DOC)

    def mutator(doc):
        doc["added"] = {"k": "v"}

    new_text = edit_toml(target, mutator)

    assert '[added]\nk = "v"' in new_text
    # Untouched sections are byte-identical to the original document.
    assert "# top comment\na = 1\n" in new_text
    assert '[keep]\nb = "keep"  # trailing comment\n' in new_text
    assert "[tool.changes]\nx = 1\n" in new_text
    assert target.read_text(encoding="utf-8") == new_text


def test_edit_toml_round_trip_noop_byte_identical(tmp_path):
    target = tmp_path / "pyproject.toml"
    _write(target, BASE_DOC)

    edit_toml(target, lambda doc: None)

    assert target.read_text(encoding="utf-8") == BASE_DOC


def test_edit_toml_mutator_exception_leaves_file_byte_identical(tmp_path):
    target = tmp_path / "pyproject.toml"
    _write(target, BASE_DOC)

    def mutator(doc):
        doc["added"] = {"k": "v"}
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        edit_toml(target, mutator)

    assert target.read_bytes() == BASE_DOC.encode("utf-8")


def test_edit_toml_corrupt_toml_mutator_never_called(tmp_path):
    target = tmp_path / "pyproject.toml"
    original = "not [valid toml\n"
    _write(target, original)
    called = []

    def mutator(doc):
        called.append(True)

    with pytest.raises(TOMLKitError):
        edit_toml(target, mutator)

    assert called == []
    assert target.read_text(encoding="utf-8") == original


def test_edit_toml_preview_returns_diff_and_writes_nothing(tmp_path):
    target = tmp_path / "pyproject.toml"
    _write(target, BASE_DOC)

    def mutator(doc):
        doc["added"] = {"k": "v"}

    diff = edit_toml(target, mutator, preview=True)

    assert isinstance(diff, str)
    assert "---" in diff
    assert "+++" in diff
    assert "+[added]" in diff
    assert target.read_text(encoding="utf-8") == BASE_DOC


def test_edit_toml_normal_mode_returns_rendered_text(tmp_path):
    target = tmp_path / "pyproject.toml"
    _write(target, BASE_DOC)

    returned = edit_toml(target, lambda doc: doc.update({"added": {"k": "v"}}))

    assert isinstance(returned, str)
    assert "[added]" in returned
    assert target.read_text(encoding="utf-8") == returned


def test_edit_toml_file_ends_with_exactly_one_newline(tmp_path):
    target = tmp_path / "no_trailing.toml"
    _write(target, "a = 1")

    edit_toml(target, lambda doc: None)

    data = target.read_bytes()
    assert data.endswith(LF)
    assert not data.endswith(b"\n\n")

    target.write_bytes(b"a = 1\n\n\n")
    edit_toml(target, lambda doc: None)
    data = target.read_bytes()
    assert data.endswith(LF)
    assert not data.endswith(b"\n\n")


def test_edit_toml_crlf_file_round_trips_with_crlf(tmp_path):
    target = tmp_path / "crlf.toml"
    crlf_doc = BASE_DOC.replace("\n", "\r\n")
    target.write_bytes(crlf_doc.encode("utf-8"))

    def mutator(doc):
        doc["added"] = {"k": "v"}

    edit_toml(target, mutator)

    data = target.read_bytes()
    assert CRLF in data
    assert LF not in data.replace(CRLF, b"")
    assert ADDED_CRLF in data


def test_unified_diff_helper():
    diff = unified_diff("a = 1\n", "a = 2\n", "from.toml", "to.toml")
    assert "--- from.toml" in diff
    assert "+++ to.toml" in diff
    assert "-a = 1" in diff
    assert "+a = 2" in diff


def test_stage_rollback_mixed_create_and_overwrite(tmp_path):
    existing = tmp_path / "existing.toml"
    existing.write_bytes(ORIGINAL_BYTES)
    new_one = tmp_path / "new_one.toml"
    nested_dir = tmp_path / "nested" / "deeper"
    new_two = nested_dir / "new_two.toml"

    staged = stage([existing, new_one, new_two])

    existing.write_bytes(b"overwritten\n")
    new_one.write_text("new one\n")
    nested_dir.mkdir(parents=True)
    new_two.write_text("new two\n")

    staged.rollback()

    assert existing.read_bytes() == ORIGINAL_BYTES
    assert not new_one.exists()
    assert not new_two.exists()
    # Directories created by the operation are removed when empty.
    assert not nested_dir.exists()
    assert not (tmp_path / "nested").exists()


def test_stage_rollback_preserves_preexisting_empty_dir(tmp_path):
    preexisting = tmp_path / "keepdir"
    preexisting.mkdir()
    target = preexisting / "file.toml"

    staged = stage([target])
    target.write_text("data\n")
    staged.rollback()

    assert not target.exists()
    assert preexisting.exists()


def test_stage_rollback_only_touches_staged_targets(tmp_path):
    staged_target = tmp_path / "staged.toml"
    other = tmp_path / "other.toml"
    staged_target.write_bytes(STAGED_ORIGINAL)
    other.write_bytes(OTHER_ORIGINAL)

    staged = stage([staged_target])
    staged_target.write_bytes(b"staged modified")
    other.write_bytes(OTHER_MODIFIED)

    staged.rollback()

    assert staged_target.read_bytes() == STAGED_ORIGINAL
    assert other.read_bytes() == OTHER_MODIFIED


def test_stage_commit_clears_markers_and_rollback_after_commit_raises(tmp_path):
    target = tmp_path / "file.toml"
    target.write_bytes(ORIGINAL)

    staged = stage([target])
    target.write_bytes(MODIFIED)
    staged.commit()

    assert target.read_bytes() == MODIFIED
    with pytest.raises(RuntimeError):
        staged.rollback()
    assert target.read_bytes() == MODIFIED


def test_stage_rollback_is_idempotent(tmp_path):
    target = tmp_path / "file.toml"
    target.write_bytes(ORIGINAL)

    staged = stage([target])
    target.write_bytes(MODIFIED)
    staged.rollback()
    staged.rollback()

    assert target.read_bytes() == ORIGINAL


def test_stage_rolls_back_overwritten_file_when_parent_missing(tmp_path):
    target = tmp_path / "sub" / "file.toml"
    target.parent.mkdir()
    target.write_bytes(ORIGINAL)

    staged = stage([target])
    target.write_bytes(MODIFIED)
    shutil.rmtree(target.parent)

    staged.rollback()

    assert target.read_bytes() == ORIGINAL


def test_stage_accepts_pathlike_and_str(tmp_path):
    a = tmp_path / "a.toml"
    b = tmp_path / "b.toml"
    staged = stage([str(a), b])
    a.write_text("a\n")
    b.write_text("b\n")
    staged.rollback()
    assert not a.exists()
    assert not b.exists()


def test_stage_snapshots_missing_files(tmp_path):
    target = tmp_path / "missing.toml"
    staged = stage([target])
    target.write_text("created\n")
    staged.rollback()
    assert not target.exists()
