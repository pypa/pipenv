"""Unit tests for the ``pipenv.utils.pipfile.Pipfile`` subsystem.

These tests pin the behaviour of the ``Pipfile`` subsystem that was
extracted from ``pipenv.project.Project`` in task T_D.6 (the fifth and
final Initiative D extraction). They cover the constructor, the
``@cached_property`` ``Project.pipfile`` accessor, the location /
existence / name / project-directory accessors, the mtime-invalidated
``parsed`` cache, ``read`` / ``is_empty`` / ``write_toml`` round-trip
semantics, section / category accessors, build-system parsing, scripts,
proper-names DB, hash computation, package add/remove mutators, and
the case-fixing helpers.

A few of the section accessors (``packages``, ``dev_packages``,
``all_packages``, ``package_names``) are smoke-tested for shape only —
the heavy mutation paths exercise them indirectly.
"""

from __future__ import annotations

import os
import re
from unittest import mock

import pytest

from pipenv.project import Project
from pipenv.utils.pipfile import NON_CATEGORY_SECTIONS, LegacyPipfile, Pipfile
from pipenv.utils.pipfile_models import DataValidationError
from pipenv.vendor import tomlkit

PIPFILE_BARE = """\
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]

[dev-packages]
"""

PIPFILE_WITH_PACKAGES = """\
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]
requests = "*"
flask = "==2.0.0"

[dev-packages]
pytest = "*"

[requires]
python_version = "3.11"

[scripts]
test = "pytest tests/"

[build-system]
requires = ["setuptools>=40.8.0", "wheel"]
"""


@pytest.fixture
def project_bare(tmp_path, monkeypatch):
    """Project with a minimal Pipfile, no lockfile."""
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text(PIPFILE_BARE)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    return Project(chdir=False)


@pytest.fixture
def project_with_packages(tmp_path, monkeypatch):
    """Project with a more populated Pipfile."""
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text(PIPFILE_WITH_PACKAGES)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    return Project(chdir=False)


@pytest.fixture
def project_no_pipfile(tmp_path, monkeypatch):
    """Project where no Pipfile exists on disk."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    return Project(chdir=False)


# ---- Constructor / accessor -----------------------------------------------


@pytest.mark.utils
def test_pipfile_constructor_takes_project(project_bare):
    """``Pipfile(project)`` accepts a ``Project`` back-reference."""
    pf = Pipfile(project_bare)
    assert pf._project is project_bare


@pytest.mark.utils
def test_project_pipfile_returns_pipfile_subsystem(project_bare):
    """``project.pipfile`` returns a cached ``Pipfile`` instance."""
    pipfile = project_bare.pipfile
    assert isinstance(pipfile, Pipfile)
    # Cached: two accesses return the same instance.
    assert pipfile is project_bare.pipfile


@pytest.mark.utils
def test_legacy_pipfile_delegates_missing_attributes(tmp_path):
    """Legacy wrapper attributes fall through to its Pipfile loader."""
    loader = mock.Mock()
    delegated_value = object()
    loader.delegated_attribute = delegated_value
    pipfile = LegacyPipfile(
        path=tmp_path / "Pipfile",
        projectfile=mock.Mock(),
        pipfile=loader,
    )

    assert pipfile.delegated_attribute is delegated_value


# ---- Location / existence / name -----------------------------------------


@pytest.mark.utils
def test_location_resolves_to_pipfile_path(project_bare, tmp_path):
    assert project_bare.pipfile.location == str(tmp_path / "Pipfile")


@pytest.mark.utils
def test_exists_when_file_present(project_bare):
    assert project_bare.pipfile.exists is True


@pytest.mark.utils
def test_exists_when_file_absent(project_no_pipfile):
    assert project_no_pipfile.pipfile.exists is False


@pytest.mark.utils
def test_name_is_parent_dir_slug(project_bare, tmp_path):
    assert project_bare.pipfile.name == tmp_path.name


@pytest.mark.utils
def test_project_directory_is_parent_of_pipfile(project_bare, tmp_path):
    assert project_bare.pipfile.project_directory == str(tmp_path.absolute())


# ---- requirements.txt sibling --------------------------------------------


@pytest.mark.utils
def test_requirements_exists_false_when_no_requirements(project_bare):
    # Bare project has no requirements.txt.
    assert project_bare.pipfile.requirements_exists is False


# ---- required_python_version --------------------------------------------


@pytest.mark.utils
def test_required_python_version_none_when_no_pipfile(project_no_pipfile):
    assert project_no_pipfile.pipfile.required_python_version is None


@pytest.mark.utils
def test_required_python_version_reads_requires_section(project_with_packages):
    assert project_with_packages.pipfile.required_python_version == "3.11"


# ---- parsed cache + mtime invalidation -----------------------------------


@pytest.mark.utils
def test_parsed_pipfile_caches_between_accesses(project_bare):
    """``parsed`` returns the same document across back-to-back reads
    without re-parsing the file."""
    with mock.patch.object(Pipfile, "_parse", wraps=Pipfile._parse) as spy:
        first = project_bare.pipfile.parsed
        second = project_bare.pipfile.parsed
    assert first is second
    assert spy.call_count == 1


@pytest.mark.utils
def test_parsed_pipfile_reparses_when_mtime_changes(project_with_packages, tmp_path):
    """When the on-disk file changes (mtime bump), the next ``parsed``
    access re-reads the file."""
    _ = project_with_packages.pipfile.parsed  # prime cache
    pipfile = tmp_path / "Pipfile"
    updated = PIPFILE_WITH_PACKAGES.replace('flask = "==2.0.0"', 'django = "*"')
    stat = pipfile.stat()
    pipfile.write_text(updated)
    # Bump mtime deterministically (coarse mtime resolutions).
    os.utime(pipfile, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))

    with mock.patch.object(Pipfile, "_parse", wraps=Pipfile._parse) as spy:
        reparsed = project_with_packages.pipfile.parsed
    assert spy.call_count == 1
    assert "django" in reparsed.get("packages", {})


# ---- write_toml round-trip + cache invalidation -------------------------


@pytest.mark.utils
def test_write_toml_persists_to_disk_and_invalidates_cache(
    project_with_packages, tmp_path
):
    """``write_toml(...)`` writes to the Pipfile and drops the cache so
    the next read picks up the new contents."""
    doc = project_with_packages.pipfile.parsed
    doc["packages"]["newpkg"] = "*"
    project_with_packages.pipfile.write_toml(doc)

    on_disk = (tmp_path / "Pipfile").read_text()
    assert "newpkg" in on_disk

    # Cache invalidated, re-parse happens on next access.
    with mock.patch.object(Pipfile, "_parse", wraps=Pipfile._parse) as spy:
        reloaded = project_with_packages.pipfile.parsed
    assert spy.call_count == 1
    assert "newpkg" in reloaded.get("packages", {})


@pytest.mark.utils
def test_write_toml_to_other_path_does_not_invalidate_cache(
    project_with_packages, tmp_path
):
    """Writing to a path that is NOT the Pipfile must not drop the cache."""
    doc = project_with_packages.pipfile.parsed
    other = tmp_path / "snapshot.toml"
    project_with_packages.pipfile.write_toml(doc, path=str(other))

    with mock.patch.object(Pipfile, "_parse", wraps=Pipfile._parse) as spy:
        again = project_with_packages.pipfile.parsed
    assert spy.call_count == 0
    assert again is doc


@pytest.mark.parametrize("category", ["packages", "tools"])
@pytest.mark.parametrize(
    "between",
    ["", 'flask = "*"  # keep\n'],
    ids=["adjacent", "split"],
)
def test_adding_a_package_merges_dotted_keys(project_bare, tmp_path, category, between):
    path = tmp_path / "Pipfile"
    path.write_text(
        f"[{category}]\n"
        '"zope.interface".version = "==7.2"\n'
        f"{between}"
        '"zope.interface".extras = ["test"]\n'
        f"\n[{category}.other]\n"
        'version = "==2"\n'
    )

    project_bare.pipfile.add_package("idna", "idna", category=category)

    assert path.read_text().startswith(
        f"[{category}]\n"
        '"zope.interface" = {version = "==7.2", extras = ["test"]}\n'
        f"{between}"
        'idna = "*"\n'
        'other = {version = "==2"}\n'
    )


# ---- read / is_empty ------------------------------------------------------


@pytest.mark.utils
def test_read_returns_file_contents(project_bare):
    contents = project_bare.pipfile.read()
    assert contents.startswith("[[source]]")


@pytest.mark.utils
def test_read_returns_empty_string_when_no_pipfile(project_no_pipfile):
    assert project_no_pipfile.pipfile.read() == ""


@pytest.mark.utils
def test_is_empty_true_when_no_pipfile(project_no_pipfile):
    assert project_no_pipfile.pipfile.is_empty is True


@pytest.mark.utils
def test_is_empty_false_when_pipfile_has_contents(project_bare):
    assert project_bare.pipfile.is_empty is False


# ---- section / category accessors ----------------------------------------


@pytest.mark.utils
def test_get_section_returns_packages(project_with_packages):
    pkgs = project_with_packages.pipfile.get_section("packages")
    assert "requests" in pkgs


@pytest.mark.utils
def test_get_section_returns_empty_dict_for_missing_section(project_bare):
    assert project_bare.pipfile.get_section("unknown") == {}


@pytest.mark.utils
def test_get_package_categories_defaults_to_packages_first(project_with_packages):
    cats = project_with_packages.pipfile.get_package_categories()
    # Must start with the two canonical categories.
    assert cats[:2] == ["packages", "dev-packages"]


@pytest.mark.utils
def test_get_package_categories_lockfile_form_renames_to_default_develop(
    project_with_packages,
):
    cats = project_with_packages.pipfile.get_package_categories(for_lockfile=True)
    assert cats[:2] == ["default", "develop"]


@pytest.mark.utils
def test_get_package_categories_excludes_non_category_sections(
    project_with_packages,
):
    cats = project_with_packages.pipfile.get_package_categories()
    for excluded in NON_CATEGORY_SECTIONS:
        assert excluded not in cats


@pytest.mark.utils
def test_get_package_categories_preserves_custom_category_order(project_with_packages):
    parsed = project_with_packages.pipfile.parsed
    parsed["docs"] = {"sphinx": "*"}
    parsed["qa"] = {"ruff": "*"}

    cats = project_with_packages.pipfile.get_package_categories()

    assert cats[-2:] == ["docs", "qa"]


@pytest.mark.utils
def test_package_names_includes_combined_set(project_with_packages):
    names = project_with_packages.pipfile.package_names
    assert "combined" in names
    assert "requests" in names["combined"]
    assert "pytest" in names["combined"]


# ---- build-system --------------------------------------------------------


@pytest.mark.utils
def test_build_requires_reads_pyproject_style_block(project_with_packages):
    reqs = project_with_packages.pipfile.build_requires
    assert "setuptools>=40.8.0" in reqs
    assert "wheel" in reqs


@pytest.mark.utils
def test_build_requires_empty_when_no_pipfile(project_no_pipfile):
    assert project_no_pipfile.pipfile.build_requires == []


@pytest.mark.utils
def test_build_requires_empty_when_no_build_system_section(project_bare):
    assert project_bare.pipfile.build_requires == []


# ---- scripts -------------------------------------------------------------


@pytest.mark.utils
def test_has_script_finds_defined_script(project_with_packages):
    assert project_with_packages.pipfile.has_script("test") is True


@pytest.mark.utils
def test_has_script_missing_script_returns_false(project_with_packages):
    assert project_with_packages.pipfile.has_script("missing") is False


@pytest.mark.utils
def test_build_script_returns_script_object(project_with_packages):
    script = project_with_packages.pipfile.build_script("test")
    assert script is not None
    # The script.cmd shape carries the command name.
    assert script.command == "pytest"


# ---- package mutators ----------------------------------------------------


@pytest.mark.utils
def test_remove_package_drops_entry_and_writes(project_with_packages, tmp_path):
    ok = project_with_packages.pipfile.remove_package("flask", category="packages")
    assert ok is True
    on_disk = (tmp_path / "Pipfile").read_text()
    assert "flask" not in on_disk


@pytest.mark.utils
def test_remove_package_returns_false_when_missing(project_with_packages):
    ok = project_with_packages.pipfile.remove_package("nope", category="packages")
    assert ok is False


@pytest.mark.utils
def test_remove_package_matches_underscore_key_holding_vcs_name(tmp_path, monkeypatch):
    """A key that holds a VCS name, such as ``python_gitlab``, is a plain name."""
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text(
        PIPFILE_BARE.replace("[packages]\n", '[packages]\npython_gitlab = "*"\n')
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    project = Project(chdir=False)

    name = project.pipfile.get_package_name("python-gitlab", "packages")
    assert name == "python_gitlab"
    assert project.pipfile.remove_package("python-gitlab", category="packages") is True
    assert "python_gitlab" not in pipfile.read_text()


@pytest.mark.utils
def test_remove_package_matches_key_spelled_with_dots(tmp_path, monkeypatch):
    """Names that differ only in ``.``, ``_`` or ``-`` are the same project."""
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text(
        PIPFILE_BARE.replace("[packages]\n", '[packages]\n"zope.interface" = "*"\n')
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    project = Project(chdir=False)

    name = project.pipfile.get_package_name("zope-interface", "packages")
    assert name == "zope.interface"
    assert project.pipfile.remove_package("zope-interface", category="packages") is True
    assert "zope" not in pipfile.read_text()


@pytest.mark.utils
def test_remove_packages_matches_key_spelled_with_dots(tmp_path, monkeypatch):
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text(
        PIPFILE_BARE.replace("[packages]\n", '[packages]\n"zope.interface" = "*"\n')
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    project = Project(chdir=False)

    project.pipfile.remove_packages(["zope_interface"])
    assert "zope" not in pipfile.read_text()


@pytest.mark.utils
def test_reset_category_clears_entries(project_with_packages, tmp_path):
    project_with_packages.pipfile.reset_category("packages")
    parsed = project_with_packages.pipfile.parsed
    assert dict(parsed.get("packages", {})) == {}


@pytest.mark.utils
def test_remove_packages_bulk_drops_named_entries(project_with_packages):
    project_with_packages.pipfile.remove_packages(["flask", "pytest"])
    parsed = project_with_packages.pipfile.parsed
    assert "flask" not in parsed.get("packages", {})
    assert "pytest" not in parsed.get("dev-packages", {})


@pytest.mark.utils
def test_snapshot_restore_round_trips_bytes(project_with_packages, tmp_path):
    pipfile = project_with_packages.pipfile
    before = (tmp_path / "Pipfile").read_bytes()
    snap = pipfile.snapshot()
    assert snap == before
    pipfile.remove_package("flask", category="packages")
    assert "flask" not in pipfile.parsed.get("packages", {})
    pipfile.restore(snap)
    assert (tmp_path / "Pipfile").read_bytes() == before
    # The parsed cache is dropped, not served stale.
    assert "flask" in pipfile.parsed["packages"]


@pytest.mark.utils
def test_restore_none_removes_pipfile(project_no_pipfile, tmp_path):
    pipfile = project_no_pipfile.pipfile
    assert pipfile.snapshot() is None
    (tmp_path / "Pipfile").write_text("[packages]\n")
    pipfile.restore(None)
    assert not (tmp_path / "Pipfile").exists()


# ---- key lookup / casing --------------------------------------------------


@pytest.mark.utils
def test_get_package_name_returns_canonical_match(project_with_packages):
    # The Pipfile has ``flask``; querying with mixed casing should find it.
    name = project_with_packages.pipfile.get_package_name("FLASK", "packages")
    assert name == "flask"


@pytest.mark.utils
def test_get_entry_returns_pipfile_entry(project_with_packages):
    entry = project_with_packages.pipfile.get_entry("flask", "packages")
    assert entry == "==2.0.0"


@pytest.mark.utils
def test_get_entry_returns_none_for_missing_key(project_with_packages):
    assert project_with_packages.pipfile.get_entry("missing", "packages") is None


# ---- add_entry / add_package --------------------------------------------


@pytest.mark.utils
def test_add_entry_appends_to_category(project_with_packages, tmp_path):
    newly, cat, normalized = project_with_packages.pipfile.add_entry(
        "django", "django", "*", category="packages"
    )
    assert newly is True
    assert cat == "packages"
    assert normalized == "django"
    on_disk = (tmp_path / "Pipfile").read_text()
    assert "django" in on_disk


@pytest.mark.utils
def test_add_package_records_per_package_pip_args(project_bare):
    from pipenv.utils.dependencies import expansive_install_req_from_line

    package, _ = expansive_install_req_from_line("requests")
    project_bare.pipfile.add_package(
        package,
        "requests",
        pip_args=["--config-settings", "editable_mode=strict"],
    )

    entry = project_bare.pipfile.parsed["packages"]["requests"]
    assert entry["pip_args"] == ["--config-settings", "editable_mode=strict"]


@pytest.fixture
def project_with_separator_keys(tmp_path, monkeypatch):
    """Project whose Pipfile keys use ``_`` and ``.`` instead of ``-``."""
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text(
        PIPFILE_BARE.replace(
            "[packages]\n",
            '[packages]\nmy_pkg = "==1.0"\n"zope.interface" = "==5.0"\n',
        )
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    return Project(chdir=False)


@pytest.mark.utils
def test_add_entry_replaces_key_spelled_with_other_separators(
    project_with_separator_keys,
):
    pipfile = project_with_separator_keys.pipfile
    pipfile.add_entry("my_pkg", "my-pkg", "==2.0", category="packages")
    pipfile.add_entry("zope-interface", "zope-interface", "==6.0", category="packages")

    assert dict(pipfile.parsed["packages"]) == {
        "my-pkg": "==2.0",
        "zope-interface": "==6.0",
    }


@pytest.mark.utils
def test_add_packages_batch_replaces_key_spelled_with_other_separators(
    project_with_separator_keys,
):
    pipfile = project_with_separator_keys.pipfile
    pipfile.add_packages_batch(
        [
            ("my_pkg==2.0", "my_pkg==2.0"),
            {
                "name": "zope-interface",
                "normalized_name": "zope-interface",
                "entry": "==6.0",
            },
        ]
    )

    assert dict(pipfile.parsed["packages"]) == {
        "my-pkg": "==2.0",
        "zope-interface": "==6.0",
    }


# ---- hash ----------------------------------------------------------------


@pytest.mark.utils
def test_calculate_hash_returns_hex_digest(project_bare):
    h = project_bare.pipfile.calculate_hash()
    assert isinstance(h, str)
    assert len(h) == 64  # sha256 hex length
    # Stable across calls when the file does not change.
    assert h == project_bare.pipfile.calculate_hash()


@pytest.mark.utils
def test_calculate_hash_returns_empty_string_without_pipfile(project_no_pipfile):
    assert project_no_pipfile.pipfile.calculate_hash() == ""


@pytest.mark.utils
@pytest.mark.parametrize(
    "section",
    [
        '[scripts]\ntest = "pytest"',
        '[scripts]\ntest = ["pytest", "-q"]',
        '[scripts]\ntest = {call = "pytest:main"}',
        "[pipfile]\nsort_pipfile = true",
    ],
)
def test_repaired_lock_hash_ignores_non_dependency_sections(
    project_bare, tmp_path, section
):
    pipfile = tmp_path / "Pipfile"
    original = project_bare.pipfile.calculate_hash()
    contents = PIPFILE_BARE + '\n[docs]\nsphinx = "*"\n'
    pipfile.write_text(contents)
    expected = project_bare.pipfile.calculate_hash()
    assert expected != original

    pipfile.write_text(contents + section + "\n")
    (tmp_path / "Pipfile.lock").write_text('{"default": {}, "develop": {}}')
    assert project_bare.lockfile.hash() == expected
    assert project_bare.pipfile.calculate_hash() == expected


@pytest.mark.utils
@pytest.mark.parametrize(
    "value, message",
    [
        ('""', "Script cannot be empty"),
        ("[]", "Script cannot be empty"),
        ("{}", "Script cannot be empty"),
        ("42", "Invalid type for script"),
    ],
)
def test_calculate_hash_rejects_invalid_scripts(project_bare, tmp_path, value, message):
    (tmp_path / "Pipfile").write_text(PIPFILE_BARE + f"\n[scripts]\ntest = {value}\n")
    with pytest.raises(DataValidationError, match=message):
        project_bare.pipfile.calculate_hash()


@pytest.mark.utils
def test_calculate_hash_is_casing_invariant(tmp_path, monkeypatch):
    """PEP 503 canonical hash should be the same regardless of casing."""
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text(
        """\
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]
requests = "*"

[dev-packages]
pytest = "*"
"""
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    project = Project(chdir=False)
    h1 = project.pipfile.calculate_hash()

    pipfile.write_text(
        """\
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[packages]
Requests = "*"

[dev-packages]
PyTest = "*"
"""
    )
    # Invalidate cache.
    project.pipfile._parsed_cache = None
    project.pipfile._parsed_mtime_ns = None
    h2 = project.pipfile.calculate_hash()
    assert h1 == h2


# ---- proper-names DB -----------------------------------------------------


@pytest.mark.utils
def test_register_proper_name_appends_to_db(project_bare):
    project_bare.pipfile.register_proper_name("Sphinx")
    names = project_bare.pipfile.proper_names
    assert "Sphinx" in names


# ---- ensure_proper_casing / proper_case_section -------------------------


@pytest.mark.utils
def test_ensure_proper_casing_returns_false_when_no_change_needed(
    project_with_packages,
):
    # Even if proper_case lookup fails (no network), it should not crash.
    # Run with a stub to keep the test offline.
    with mock.patch("pipenv.utils.pipfile.proper_case", side_effect=OSError):
        # Should run without raising and return False (no changes possible
        # when proper_case can't resolve a name).
        changed = project_with_packages.pipfile.ensure_proper_casing()
        assert changed is False


@pytest.mark.utils
def test_recase_is_noop_by_default(project_with_packages):
    # Default mode (``[pipenv] package_name_case`` unset) must not touch
    # the network — protects ``pipenv install -r`` from per-package PyPI
    # HTTP probes.
    with mock.patch("pipenv.utils.pipfile.proper_case") as probe:
        project_with_packages.pipfile.recase()
        probe.assert_not_called()


def _override_settings(project, mapping: dict) -> None:
    """Replace the cached ``project.settings`` mapping for one test.

    ``Project.settings`` is a ``@cached_property``; assigning the same
    name on the instance ``__dict__`` shadows the descriptor for the
    rest of the project's lifetime, which is exactly the scope we want
    for a single fixture-bound test.
    """
    project.__dict__["settings"] = mapping


@pytest.mark.utils
def test_recase_canonical_mode_lowercases_offline(project_with_packages):
    pf = project_with_packages.pipfile
    pf.parsed.setdefault("packages", {})["Pillow"] = "*"
    _override_settings(project_with_packages, {"package_name_case": "canonical"})
    with mock.patch("pipenv.utils.pipfile.proper_case") as probe:
        pf.recase()
        probe.assert_not_called()
    assert "Pillow" not in pf.parsed["packages"]
    assert "pillow" in pf.parsed["packages"]


@pytest.mark.utils
def test_recase_pypi_mode_invokes_probe(project_with_packages):
    pf = project_with_packages.pipfile
    _override_settings(project_with_packages, {"package_name_case": "pypi"})
    with mock.patch("pipenv.utils.pipfile.proper_case", side_effect=OSError) as probe:
        pf.recase()
        assert probe.called


@pytest.mark.utils
@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, "off"),
        ("", "off"),
        ("off", "off"),
        ("OFF", "off"),
        ("none", "off"),
        ("no", "off"),
        ("false", "off"),
        ("0", "off"),
        ("canonical", "canonical"),
        ("CANONICAL", "canonical"),
        ("pypi", "pypi"),
        ("PyPI", "pypi"),
        ("garbage", "off"),
        (False, "off"),
        (True, "canonical"),
    ],
)
def test_normalize_package_name_case(raw, expected):
    from pipenv.utils.pipfile import _normalize_package_name_case

    assert _normalize_package_name_case(raw) == expected


@pytest.fixture
def project_sorted(tmp_path, monkeypatch):
    """Project that sorts its packages and has comments between them."""
    pipfile = tmp_path / "Pipfile"
    pipfile.write_text(
        "[pipenv]\n"
        "sort_pipfile = true\n"
        "\n"
        "[packages]\n"
        "# HTTP client\n"
        "# pinned for the old API\n"
        'requests = "==2.0"\n'
        "\n"
        "# web\n"
        'flask = "*"  # for the status page\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("PIPENV_PIPFILE", str(pipfile))
    monkeypatch.chdir(tmp_path)
    return Project(chdir=False)


def _package_lines(project):
    """Return the lines of the ``[packages]`` section without blank lines."""
    _, _, section = project.pipfile.read().partition("[packages]\n")
    return [line for line in section.partition("\n[")[0].splitlines() if line]


def test_sort_pipfile_keeps_comments_when_adding(project_sorted):
    project_sorted.pipfile.add_package("django", "django")

    assert _package_lines(project_sorted) == [
        'django = "*"',
        "# web",
        'flask = "*"  # for the status page',
        "# HTTP client",
        "# pinned for the old API",
        'requests = "==2.0"',
    ]
    assert project_sorted.pipfile.parsed["packages"]["requests"] == "==2.0"


def test_sort_pipfile_keeps_comments_when_removing(project_sorted):
    """The comment of a removed package stays, as without sorting."""
    project_sorted.pipfile.remove_package("flask", "packages")

    assert _package_lines(project_sorted) == [
        "# HTTP client",
        "# pinned for the old API",
        'requests = "==2.0"',
        "# web",
    ]


def test_sort_pipfile_sorts_package_tables(project_sorted):
    """Packages with their own table are sorted together with the others."""
    path = project_sorted.pipfile.location
    with open(path, "a", encoding="utf-8") as f:
        f.write('\n# formatter\n[packages.black]\nversion = "*"\nextras = ["d"]\n')

    project_sorted.pipfile.add_package("django", "django")

    assert _package_lines(project_sorted) == [
        "# formatter",
        'black = {version = "*", extras = ["d"]}',
        'django = "*"',
        "# web",
        'flask = "*"  # for the status page',
        "# HTTP client",
        "# pinned for the old API",
        'requests = "==2.0"',
    ]


@pytest.mark.parametrize("batch", [False, True])
def test_sort_pipfile_keeps_comments_on_replaced_pin(project_sorted, batch):
    pipfile = project_sorted.pipfile
    line = "requests==2.1"
    if batch:
        pipfile.add_packages_batch([(line, line)])
    else:
        pipfile.add_package(line, line)

    assert _package_lines(project_sorted) == [
        "# web",
        'flask = "*"  # for the status page',
        "# HTTP client",
        "# pinned for the old API",
        'requests = "==2.1"',
    ]


@pytest.mark.parametrize("batch", [False, True])
def test_sort_pipfile_keeps_footer_after_all_packages(project_sorted, batch):
    pipfile = project_sorted.pipfile
    with open(pipfile.location, "a", encoding="utf-8") as f:
        f.write("# End of dependencies\n")

    if batch:
        pipfile.add_packages_batch([("django", "django"), ("zipp", "zipp")])
    else:
        pipfile.add_package("django", "django")

    lines = _package_lines(project_sorted)
    assert lines[0] == 'django = "*"'
    assert lines[-1] == "# End of dependencies"


def test_sort_pipfile_keeps_comment_when_key_is_normalized(project_sorted):
    pipfile = project_sorted.pipfile
    with open(pipfile.location, "a", encoding="utf-8") as f:
        f.write('# build tool\nMy_Tool = "*"\n')

    pipfile.add_package("my-tool==1", "my-tool==1")

    lines = _package_lines(project_sorted)
    assert lines[lines.index("# build tool") + 1] == 'my-tool = "==1"'


ANNOTATED_PIPFILE = """\
[packages]
# held back for the old API
requests = "==2.0"  # see the wiki
flask = {version = "*", extras = ["async"]}  # web
My_Tool = "*"  # build
zipp = "*"

[dev-packages]
"""


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize(
    "line, before, after",
    [
        ("requests==2.1", 'requests = "==2.0"', 'requests = "==2.1"'),
        (
            "requests[socks]==2.1",
            'requests = "==2.0"',
            'requests = {extras = ["socks"], version = "==2.1"}',
        ),
        ("my-tool==1", 'My_Tool = "*"', 'my-tool = "==1"'),
    ],
    ids=["version", "extras", "spelling"],
)
def test_replaced_package_keeps_its_place_and_comments(
    tmp_path, monkeypatch, batch, line, before, after
):
    path = tmp_path / "Pipfile"
    path.write_text(ANNOTATED_PIPFILE)
    monkeypatch.setenv("PIPENV_PIPFILE", str(path))
    pipfile = Project(chdir=False).pipfile

    if batch:
        pipfile.add_packages_batch([(line, line)])
    else:
        pipfile.add_package(line, line)

    assert path.read_text() == ANNOTATED_PIPFILE.replace(before, after)


def test_replaced_package_drops_other_spellings(tmp_path, monkeypatch):
    path = tmp_path / "Pipfile"
    path.write_text(
        '[packages]\nMy_Tool = "*"\nzipp = "*"\n"my.tool" = "*"\n\n[dev-packages]\n'
    )
    monkeypatch.setenv("PIPENV_PIPFILE", str(path))

    Project(chdir=False).pipfile.add_package("my-tool==1", "my-tool==1")

    assert path.read_text() == (
        '[packages]\nmy-tool = "==1"\nzipp = "*"\n\n[dev-packages]\n'
    )


@pytest.mark.parametrize(
    "old",
    [
        '[packages.requests]\nversion = "==2.0"\n\n[packages.zipp]\nversion = "*"\n',
        '[packages]\nrequests.version = "==2.0"\nzipp = "*"\nrequests.extras = ["a"]\n',
        '[packages]\nzipp = "*"\n\n[dev-packages]\n\n[packages.requests]\nversion = "*"\n',
    ],
    ids=["table", "dotted", "split-section"],
)
def test_replaced_package_table_becomes_one_entry(tmp_path, monkeypatch, old):
    path = tmp_path / "Pipfile"
    path.write_text(old)
    monkeypatch.setenv("PIPENV_PIPFILE", str(path))
    pipfile = Project(chdir=False).pipfile

    pipfile.add_package("requests==2.1", "requests==2.1")

    packages = pipfile.parsed["packages"]
    assert set(packages) == {"requests", "zipp"}
    assert packages["requests"] == "==2.1"


def test_set_entry_renames_key_in_all_tomlkit_views():
    """Guard the use of tomlkit internals: check before anything is serialized."""
    document = tomlkit.parse('[packages]\nMy_Tool = "*"  # build\nzipp = "*"\n')
    section = document["packages"]

    Pipfile._set_entry(document, "packages", "my-tool", "==1")

    # dict.keys() reads the stored dict, which tomlkit's own methods can bypass.
    for view in (section, section.value):
        assert set(dict.keys(view)) == {"my-tool", "zipp"}
        assert dict.__getitem__(view, "my-tool") == "==1"
        assert view["my-tool"] == "==1"
        assert "My_Tool" not in view
    assert section.as_string() == 'my-tool = "==1"  # build\nzipp = "*"\n'


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize(
    "before, after",
    [
        (
            """\
# first pin
My_Tool = "*"  # hold
# about black
black = "*"
# second pin
# see the wiki
"my.tool" = "*"  # dropped with its line
zipp = "*"
""",
            """\
# first pin
# second pin
# see the wiki
my-tool = "==1"  # hold
# about black
black = "*"
zipp = "*"
""",
        ),
        (
            """\
black = "*"
My_Tool = "*"
# second pin
"my.tool" = "*"
# third pin
my-tool = "*"
# footer
""",
            """\
black = "*"
# second pin
# third pin
my-tool = "==1"
# footer
""",
        ),
        (
            """\
My_Tool = "*"

# group

# second pin
"my.tool" = "*"
zipp = "*"
""",
            """\
# second pin
my-tool = "==1"

# group

zipp = "*"
""",
        ),
        (
            """\
My_Tool = "*"
zipp.version = "*"
zipp.extras = ["a"]

# second pin
[packages."my.tool"]
version = "*"
""",
            """\
# second pin
my-tool = "==1"
zipp = {version = "*", extras = ["a"]}
""",
        ),
    ],
    ids=["neighbours", "last", "blank-lines", "tables"],
)
def test_replaced_package_keeps_comments_of_other_spellings(
    tmp_path, monkeypatch, batch, before, after
):
    path = tmp_path / "Pipfile"
    path.write_text(f"[packages]\n{before}\n[dev-packages]\n")
    monkeypatch.setenv("PIPENV_PIPFILE", str(path))
    pipfile = Project(chdir=False).pipfile

    if batch:
        # Another package afterwards: the keys must still be found.
        pipfile.add_packages_batch([("my-tool==1", "my-tool==1"), ("zipp", "zipp")])
        after = re.sub(r"^zipp = .*", 'zipp = "*"', after, flags=re.M)
        if "zipp" not in after:
            after += 'zipp = "*"\n'
    else:
        pipfile.add_package("my-tool==1", "my-tool==1")

    # Blank lines are left to the writer.
    lines = [line for line in path.read_text().splitlines() if line]
    expected = f"[packages]\n{after}\n[dev-packages]"
    assert lines == [line for line in expected.splitlines() if line]


@pytest.mark.parametrize("sort", [False, True])
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("comment", ["", "# second pin\n"])
@pytest.mark.parametrize(
    "other", ['"my.tool" = "*"\n', '"my.tool".version = "*"\n"my.tool".extras = ["b"]\n']
)
def test_replaced_package_with_several_dotted_keys_and_another_spelling(
    tmp_path, monkeypatch, sort, batch, comment, other
):
    path = tmp_path / "Pipfile"
    path.write_text(
        '[packages]\nmy-tool.version = "*"\nmy-tool.extras = ["a"]\n'
        f'{comment}{other}zipp = "*"\n'
        f"\n[pipenv]\nsort_pipfile = {str(sort).lower()}\n"
    )
    monkeypatch.setenv("PIPENV_PIPFILE", str(path))
    pipfile = Project(chdir=False).pipfile

    if batch:
        pipfile.add_packages_batch([("my-tool==2.0", "my-tool==2.0")])
    else:
        pipfile.add_package("my-tool==2.0", "my-tool==2.0")

    assert pipfile.parsed["packages"] == {"my-tool": "==2.0", "zipp": "*"}
    assert path.read_text().count(comment) >= 1


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize(
    "packages",
    [
        '[packages]\nMy_Tool.version = "*"\nMy_Tool.extras = ["a"]\nzipp = "*"\n',
        'packages.My_Tool = "*"\npackages."my.tool" = "*"\npackages.zipp = "*"\n',
        '[[packages.My_Tool]]\nversion = "*"\n\n[packages.zipp]\nversion = "*"\n',
    ],
    ids=["dotted", "split-section", "array-of-tables"],
)
@pytest.mark.parametrize("sort", [False, True])
def test_replaced_package_with_another_spelling_and_layout(
    tmp_path, monkeypatch, batch, packages, sort
):
    path = tmp_path / "Pipfile"
    path.write_text(packages + f"\n[pipenv]\nsort_pipfile = {str(sort).lower()}\n")
    monkeypatch.setenv("PIPENV_PIPFILE", str(path))
    pipfile = Project(chdir=False).pipfile

    if batch:
        pipfile.add_packages_batch([("my-tool==2.0", "my-tool==2.0")])
    else:
        pipfile.add_package("my-tool==2.0", "my-tool==2.0")

    result = pipfile.parsed["packages"]
    assert set(result) == {"my-tool", "zipp"}
    assert result["my-tool"] == "==2.0"
