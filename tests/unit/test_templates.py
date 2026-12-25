"""Tests for the authoring templates (``pipenv new`` scaffolding).

The templates live in ``pipenv/templates/`` and are rendered by
``pipenv.utils.templates.render_template`` into a destination directory.
Rendering uses plain string replacement (no Jinja) and is deterministic.
"""

import tomllib
from pathlib import Path

import pytest

from pipenv.utils.templates import TEMPLATES, TemplateError, render_template

LIBRARY_TEMPLATES = ("library_setuptools", "library_hatchling")
ALL_TEMPLATES = ("library_setuptools", "library_hatchling", "application")


def _render(tmp_path, template, **kwargs):
    dest = tmp_path / template
    params = {
        "dist_name": "my-package",
        "import_name": "my_package",
        "requires_python": ">=3.11",
    }
    params.update(kwargs)
    render_template(template, dest, **params)
    return dest


def _read(dest, rel):
    return (dest / rel).read_text(encoding="utf-8")


def _tree(dest):
    return sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file())


def test_templates_constant_lists_all_three():
    assert TEMPLATES == ("library_setuptools", "library_hatchling", "application")


def test_renders_each_template_into_tmp_path(tmp_path):
    for template in ALL_TEMPLATES:
        dest = _render(tmp_path, template)
        assert dest.is_dir()
        assert _tree(dest), f"{template} rendered no files"


def test_rendered_pyproject_parses(tmp_path):
    for template in ALL_TEMPLATES:
        dest = _render(tmp_path, template)
        parsed = tomllib.loads(_read(dest, "pyproject.toml"))
        assert isinstance(parsed, dict)


def test_requires_python_and_version_preserved(tmp_path):
    for template in LIBRARY_TEMPLATES:
        dest = _render(tmp_path, template, requires_python=">=3.9", version="1.2.3")
        parsed = tomllib.loads(_read(dest, "pyproject.toml"))
        assert parsed["project"]["requires-python"] == ">=3.9"
        assert parsed["project"]["version"] == "1.2.3"
        init_py = _read(dest, "src/my_package/__init__.py")
        assert '__version__ = "1.2.3"' in init_py


def test_import_name_directory_substitution(tmp_path):
    for template in LIBRARY_TEMPLATES:
        dest = _render(tmp_path, template, import_name="cool_pkg")
        assert (dest / "src" / "cool_pkg" / "__init__.py").is_file()
        assert not (dest / "src" / "import_name").exists()
        assert "import_name" not in _read(dest, "src/cool_pkg/__init__.py")
        smoke = _read(dest, "tests/test_smoke.py")
        assert "import cool_pkg" in smoke
        assert '__version__ == "0.1.0"' in smoke


def test_no_unsubstituted_tokens_anywhere(tmp_path):
    for template in ALL_TEMPLATES:
        dest = _render(tmp_path, template)
        for path in dest.rglob("*"):
            if path.is_file():
                content = path.read_text(encoding="utf-8")
                assert "{distribution_name}" not in content
                assert "{import_name}" not in content
                assert "{requires_python}" not in content
                assert "{version}" not in content


def test_setuptools_template_layout(tmp_path):
    dest = _render(tmp_path, "library_setuptools")
    parsed = tomllib.loads(_read(dest, "pyproject.toml"))
    assert parsed["build-system"]["requires"] == ["setuptools>=68"]
    assert parsed["build-system"]["build-backend"] == "setuptools.build_meta"
    assert parsed["tool"]["setuptools"]["packages"]["find"]["where"] == ["src"]
    assert "hatch" not in parsed.get("tool", {})
    assert parsed["project"]["name"] == "my-package"
    assert parsed["project"]["dependencies"] == []
    assert parsed["dependency-groups"]["test"] == ["pytest"]


def test_hatchling_template_layout(tmp_path):
    dest = _render(tmp_path, "library_hatchling")
    parsed = tomllib.loads(_read(dest, "pyproject.toml"))
    assert parsed["build-system"]["requires"] == ["hatchling"]
    assert parsed["build-system"]["build-backend"] == "hatchling.build"
    assert parsed["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"] == [
        "src/my_package"
    ]
    assert "setuptools" not in parsed.get("tool", {})
    assert parsed["project"]["name"] == "my-package"
    assert parsed["dependency-groups"]["test"] == ["pytest"]


def test_no_forbidden_metadata_keys(tmp_path):
    forbidden = {"license", "authors", "urls", "classifiers", "maintainers"}
    for template in LIBRARY_TEMPLATES:
        dest = _render(tmp_path, template)
        parsed = tomllib.loads(_read(dest, "pyproject.toml"))
        assert not (forbidden & set(parsed["project"]))
        text = _read(dest, "pyproject.toml").lower()
        for key in forbidden:
            assert f"{key}" not in text


def test_application_template_has_no_project_or_build_system(tmp_path):
    dest = _render(tmp_path, "application")
    parsed = tomllib.loads(_read(dest, "pyproject.toml"))
    assert set(parsed) == {"dependency-groups"}
    assert parsed["dependency-groups"] == {"app": []}
    assert not (dest / "src").exists()
    assert not (dest / "tests").exists()
    assert (dest / "main.py").is_file()


def test_application_main_py_is_valid_python(tmp_path):
    dest = _render(tmp_path, "application")
    source = _read(dest, "main.py")
    compile(source, "main.py", "exec")
    assert "def main():" in source
    assert 'if __name__ == "__main__":' in source
    assert 'print("my-package is running.")' in source


def test_smoke_test_compiles(tmp_path):
    for template in LIBRARY_TEMPLATES:
        dest = _render(tmp_path, template)
        source = _read(dest, "tests/test_smoke.py")
        compile(source, "test_smoke.py", "exec")


def test_readme_present_in_all_templates(tmp_path):
    for template in ALL_TEMPLATES:
        dest = _render(tmp_path, template)
        readme = _read(dest, "README.md")
        assert readme.startswith("# my-package\n")
        assert "license" not in readme.lower()


def test_gitignore_present_in_all_templates(tmp_path):
    for template in ALL_TEMPLATES:
        dest = _render(tmp_path, template)
        gitignore = _read(dest, ".gitignore")
        for entry in ("__pycache__/", "*.egg-info", "build/", "dist/", ".venv/", "*.pyc"):
            assert entry in gitignore


def test_render_into_nonempty_dir_raises(tmp_path):
    dest = tmp_path / "occupied"
    dest.mkdir()
    (dest / "keep.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(TemplateError):
        render_template(
            "library_setuptools",
            dest,
            dist_name="my-package",
            import_name="my_package",
            requires_python=">=3.11",
        )
    assert (dest / "keep.txt").read_text(encoding="utf-8") == "keep"


def test_render_into_existing_empty_dir_is_ok(tmp_path):
    dest = tmp_path / "empty"
    dest.mkdir()
    render_template(
        "application",
        dest,
        dist_name="my-package",
        import_name="my_package",
        requires_python=">=3.11",
    )
    assert (dest / "main.py").is_file()


def test_render_is_deterministic(tmp_path):
    first = _render(tmp_path / "a", "library_setuptools")
    second = _render(tmp_path / "b", "library_setuptools")
    assert _tree(first) == _tree(second)
    for rel in _tree(first):
        assert (first / rel).read_bytes() == (second / rel).read_bytes()
    first_app = _render(tmp_path / "c", "application")
    second_app = _render(tmp_path / "d", "application")
    assert _tree(first_app) == _tree(second_app)
    for rel in _tree(first_app):
        assert (first_app / rel).read_bytes() == (second_app / rel).read_bytes()


def test_unknown_template_raises(tmp_path):
    with pytest.raises(TemplateError):
        render_template(
            "not-a-template",
            tmp_path / "dest",
            dist_name="my-package",
            import_name="my_package",
            requires_python=">=3.11",
        )


def test_invalid_dist_name_raises(tmp_path):
    with pytest.raises(TemplateError):
        render_template(
            "library_setuptools",
            tmp_path / "dest",
            dist_name="not a name!",
            import_name="my_package",
            requires_python=">=3.11",
        )


def test_invalid_import_name_raises(tmp_path):
    with pytest.raises(TemplateError):
        render_template(
            "library_setuptools",
            tmp_path / "dest",
            dist_name="my-package",
            import_name="not a module!",
            requires_python=">=3.11",
        )


def test_empty_version_raises(tmp_path):
    with pytest.raises(TemplateError):
        render_template(
            "library_setuptools",
            tmp_path / "dest",
            dist_name="my-package",
            import_name="my_package",
            requires_python=">=3.11",
            version="",
        )


def test_library_init_is_minimal(tmp_path):
    for template in LIBRARY_TEMPLATES:
        dest = _render(tmp_path, template)
        assert _read(dest, "src/my_package/__init__.py") == '__version__ = "0.1.0"\n'
