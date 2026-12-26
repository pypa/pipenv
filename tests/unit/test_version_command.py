"""Tests for ``pipenv version`` (``pipenv.routines.version``)."""

import argparse

import pytest

from pipenv.routines.version import do_version

STATIC = """\
[project]
name = "example"
version = "1.2.3"
requires-python = ">=3.9"

[tool.black]
line-length = 100
"""

DYNAMIC_SETUPTOOLS = """\
[project]
name = "example"
dynamic = ["version"]
requires-python = ">=3.9"

[tool.setuptools.dynamic]
version = {attr = "example.__version__"}

[tool.black]
line-length = 100
"""

DYNAMIC_UNKNOWN = """\
[project]
name = "example"
dynamic = ["version"]
"""


def _args(kind=""):
    return argparse.Namespace(kind=kind)


def _write(tmp_path, text):
    path = tmp_path / "pyproject.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _run(tmp_path, monkeypatch, capsys, kind=""):
    monkeypatch.chdir(tmp_path)
    code = do_version(_args(kind), None)
    out, err = capsys.readouterr()
    return code, out, err


class TestShow:
    def test_static_version_printed(self, tmp_path, monkeypatch, capsys):
        _write(tmp_path, STATIC)
        code, out, _ = _run(tmp_path, monkeypatch, capsys)
        assert code == 0
        assert out.strip() == "1.2.3"

    def test_dynamic_setuptools_attr(self, tmp_path, monkeypatch, capsys):
        _write(tmp_path, DYNAMIC_SETUPTOOLS)
        code, out, _ = _run(tmp_path, monkeypatch, capsys)
        assert code == 0
        assert out.strip() == "version: dynamic (provider: setuptools)"

    def test_dynamic_unknown_provider(self, tmp_path, monkeypatch, capsys):
        _write(tmp_path, DYNAMIC_UNKNOWN)
        code, out, _ = _run(tmp_path, monkeypatch, capsys)
        assert code == 0
        assert out.strip() == "version: dynamic (provider: unknown)"


class TestBump:
    @pytest.mark.parametrize(
        "kind, expected",
        [("patch", "1.2.4"), ("minor", "1.3.0"), ("major", "2.0.0")],
    )
    def test_bump_writes_file(self, tmp_path, monkeypatch, capsys, kind, expected):
        path = _write(tmp_path, STATIC)
        code, out, _ = _run(tmp_path, monkeypatch, capsys, kind)
        assert code == 0
        assert out.strip() == f"1.2.3 -> {expected}"
        text = path.read_text(encoding="utf-8")
        assert f'version = "{expected}"' in text
        # Other [project] keys and unrelated tables are untouched.
        assert 'name = "example"' in text
        assert 'requires-python = ">=3.9"' in text
        assert "[tool.black]\nline-length = 100\n" in text

    def test_bump_refused_on_prerelease(self, tmp_path, monkeypatch, capsys):
        source = STATIC.replace('version = "1.2.3"', 'version = "1.2.3rc1"')
        path = _write(tmp_path, source)
        code, _, err = _run(tmp_path, monkeypatch, capsys, "patch")
        assert code == 2
        assert "explicit" in err.lower()
        assert path.read_text(encoding="utf-8") == source

    def test_bump_refused_on_post_and_epoch(self, tmp_path, monkeypatch, capsys):
        for bad in ("1.2.3.post1", "1!1.2.3"):
            source = STATIC.replace('version = "1.2.3"', f'version = "{bad}"')
            path = _write(tmp_path, source)
            code, _, _ = _run(tmp_path, monkeypatch, capsys, "minor")
            assert code == 2
            assert path.read_text(encoding="utf-8") == source

    def test_explicit_accepted_on_prerelease(self, tmp_path, monkeypatch, capsys):
        source = STATIC.replace('version = "1.2.3"', 'version = "1.2.3rc1"')
        path = _write(tmp_path, source)
        code, out, _ = _run(tmp_path, monkeypatch, capsys, "1.2.4")
        assert code == 0
        assert out.strip() == "1.2.3rc1 -> 1.2.4"
        assert 'version = "1.2.4"' in path.read_text(encoding="utf-8")


class TestExplicit:
    def test_explicit_version_normalized(self, tmp_path, monkeypatch, capsys):
        path = _write(tmp_path, STATIC)
        code, out, _ = _run(tmp_path, monkeypatch, capsys, "2.0.0RC1")
        assert code == 0
        assert out.strip() == "1.2.3 -> 2.0.0rc1"
        assert 'version = "2.0.0rc1"' in path.read_text(encoding="utf-8")

    def test_explicit_version_invalid(self, tmp_path, monkeypatch, capsys):
        source = STATIC
        path = _write(tmp_path, source)
        code, _, err = _run(tmp_path, monkeypatch, capsys, "not-a-version!!")
        assert code == 2
        assert err
        assert path.read_text(encoding="utf-8") == source


class TestDynamicRefusal:
    @pytest.mark.parametrize("kind", ["patch", "minor", "major", "1.2.4"])
    def test_all_write_forms_refused(self, tmp_path, monkeypatch, capsys, kind):
        source = DYNAMIC_SETUPTOOLS
        path = _write(tmp_path, source)
        code, _, err = _run(tmp_path, monkeypatch, capsys, kind)
        assert code == 2
        assert "setuptools" in err
        assert path.read_text(encoding="utf-8") == source

    def test_dynamic_unknown_provider_refused(self, tmp_path, monkeypatch, capsys):
        _write(tmp_path, DYNAMIC_UNKNOWN)
        code, _, err = _run(tmp_path, monkeypatch, capsys, "patch")
        assert code == 2
        assert "unknown" in err


class TestMissingProject:
    def test_missing_pyproject_toml(self, tmp_path, monkeypatch, capsys):
        code, _, err = _run(tmp_path, monkeypatch, capsys)
        assert code == 1
        assert "pyproject.toml" in err

    def test_pipfile_only_project(self, tmp_path, monkeypatch, capsys):
        (tmp_path / "Pipfile").write_text("[packages]\n", encoding="utf-8")
        code, _, err = _run(tmp_path, monkeypatch, capsys)
        assert code == 1
        assert "pyproject.toml" in err

    def test_pyproject_without_project_table(self, tmp_path, monkeypatch, capsys):
        _write(tmp_path, "[tool.black]\nline-length = 100\n")
        code, _, err = _run(tmp_path, monkeypatch, capsys)
        assert code == 1
        assert "[project]" in err

    def test_project_without_version_and_no_dynamic(self, tmp_path, monkeypatch, capsys):
        _write(tmp_path, '[project]\nname = "example"\n')
        code, _, err = _run(tmp_path, monkeypatch, capsys)
        assert code == 1
        assert err

    def test_unparseable_pyproject(self, tmp_path, monkeypatch, capsys):
        _write(tmp_path, "this is not [valid toml\n")
        code, _, err = _run(tmp_path, monkeypatch, capsys)
        assert code == 1
        assert err


class TestWriteFailure:
    def test_failed_edit_leaves_file_byte_identical(self, tmp_path, monkeypatch, capsys):
        source = STATIC
        path = _write(tmp_path, source)
        before = path.read_bytes()

        import pipenv.routines.version as version_module

        def boom(*args, **kwargs):
            raise RuntimeError("simulated mid-edit failure")

        monkeypatch.setattr(version_module, "edit_toml", boom)
        monkeypatch.chdir(tmp_path)
        with pytest.raises(RuntimeError, match="simulated mid-edit failure"):
            do_version(_args("patch"), None)
        assert path.read_bytes() == before

    def test_stray_tool_table_survives_edit(self, tmp_path, monkeypatch, capsys):
        path = _write(tmp_path, STATIC)
        code, _, _ = _run(tmp_path, monkeypatch, capsys, "patch")
        assert code == 0
        assert "[tool.black]\nline-length = 100\n" in path.read_text(encoding="utf-8")
