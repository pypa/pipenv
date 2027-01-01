"""The name of a source archive comes from its root, not from a nested project."""

import io
import tarfile
import zipfile
from pathlib import Path

import pytest

from pipenv.project import Project
from pipenv.resolver.direct_refs import parse_direct_reference
from pipenv.utils.dependencies import (
    _file_url_to_relative_path,
    determine_package_name,
    determine_path_specifier,
    expansive_install_req_from_line,
    find_package_name_from_tarball,
    find_package_name_from_zipfile,
    import_requirements,
)

_NESTED = {"examples/demo/pyproject.toml": '[project]\nname = "demo"\n'}
_PYPROJECT = {"pyproject.toml": '[project]\nname = "mypkg"\n'}


def _write_archive(path, files):
    if path.suffix == ".zip":
        with zipfile.ZipFile(path, "w") as archive:
            for name, text in files.items():
                archive.writestr(name, text)
    else:
        with tarfile.open(path, "w:gz") as archive:
            for name, text in files.items():
                info = tarfile.TarInfo(name)
                info.size = len(text)
                archive.addfile(info, io.BytesIO(text.encode()))
    return str(path)


@pytest.mark.parametrize("kind", ["zip", "tar.gz"])
@pytest.mark.parametrize("prefix", ["", "./", "mypkg-1.0/", "./mypkg-1.0/"])
@pytest.mark.parametrize(
    "files, expected",
    [
        (_PYPROJECT, "mypkg"),
        ({"setup.py": "setup(name='mypkg')\n"}, "mypkg"),
        ({"setup.cfg": "[metadata]\nname = mypkg\n"}, "mypkg"),
        ({"PKG-INFO": "Name: mypkg\n"}, "mypkg"),
        ({"mypkg.egg-info/PKG-INFO": "Name: mypkg\n"}, "mypkg"),
        ({"src/mypkg.egg-info/PKG-INFO": "Name: mypkg\n"}, "mypkg"),
        ({"src/old.egg-info/PKG-INFO": "Name: old\n", **_PYPROJECT}, "mypkg"),
        # No name in the root: a nested project's name is not a substitute.
        ({"setup.py": "setup(name=read_name())\n"}, None),
    ],
)
def test_archive_name_ignores_nested_projects(tmp_path, kind, prefix, files, expected):
    """The nested project comes first in the archive, as in Flask's GitHub archive."""
    archive = _write_archive(
        tmp_path / f"archive.{kind}",
        {f"{prefix}{name}": text for name, text in {**_NESTED, **files}.items()},
    )
    find_name = (
        find_package_name_from_zipfile
        if kind == "zip"
        else find_package_name_from_tarball
    )

    assert find_name(archive) == expected


def test_wheel_name_comes_from_dist_info(tmp_path):
    wheel = _write_archive(
        tmp_path / "mypkg-1.0-py3-none-any.zip",
        {
            "mypkg/setup.py": "setup(name='template')\n",
            "mypkg-1.0.dist-info/METADATA": "Name: mypkg\n",
        },
    )

    assert find_package_name_from_zipfile(wheel) == "mypkg"


def test_archive_with_several_top_folders_has_no_name(tmp_path):
    archive = _write_archive(
        tmp_path / "archive.zip",
        {"one/setup.py": "setup(name='one')\n", "two/setup.py": "setup(name='two')\n"},
    )

    assert find_package_name_from_zipfile(archive) is None


@pytest.mark.parametrize("kind", ["zip", "tar.gz"])
@pytest.mark.parametrize("prefix", ["", "mypkg-1.0/"])
def test_archive_subdirectory_names_that_project(tmp_path, kind, prefix):
    archive = _write_archive(
        tmp_path / f"archive.{kind}",
        {f"{prefix}{name}": text for name, text in {**_PYPROJECT, **_NESTED}.items()},
    )
    url = f"{Path(archive).as_uri()}#subdirectory=examples/demo"
    package, _ = expansive_install_req_from_line(url)

    assert determine_package_name(package) == "demo"


def test_archive_url_keeps_subdirectory():
    url = "https://example.com/archive.zip#egg=demo&subdirectory=examples/demo"
    package, _ = expansive_install_req_from_line(url)

    assert (
        determine_path_specifier(package)
        == "https://example.com/archive.zip#subdirectory=examples/demo"
    )


@pytest.mark.parametrize("fragment", ["", "#subdirectory=examples/demo"])
@pytest.mark.parametrize(
    "template, extra_keys",
    [
        ("{url}", {}),
        ("demo @ {url}", {}),
        ("demo@{url}", {}),
        ("demo[cli] @ {url}", {"extras": ["cli"]}),
        ("-e demo @ {url}", {"editable": True}),
        (
            "demo @ {url} ; python_version > '3'",
            {"markers": 'python_version > "3"'},
        ),
        ("{url} ; python_version > '3'", {"markers": 'python_version > "3"'}),
        ("{url} ;python_version > '3'", {"markers": 'python_version > "3"'}),
        ("demo @ {url} ;python_version > '3'", {"markers": 'python_version > "3"'}),
    ],
)
def test_pipfile_entry_keeps_file_url(
    tmp_path, monkeypatch, template, extra_keys, fragment
):
    # Decoding the URL here would turn the # into a fragment and %20 into a space.
    archive = _write_archive(tmp_path / "demo #1%20.zip", {**_PYPROJECT, **_NESTED})
    (tmp_path / "Pipfile").write_text("[packages]\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    url = f"{Path(archive).as_uri()}{fragment}"
    line = template.format(url=url)

    _, _, entry = Project(chdir=False).pipfile.generate_entry(
        line, line, category="packages"
    )

    assert entry == {"file": url, **extra_keys}
    if not fragment:
        assert _file_url_to_relative_path(entry["file"], tmp_path) == "./demo #1%20.zip"


def test_lock_keeps_file_url_with_subdirectory():
    """pip does not accept a relative path with a fragment."""
    url = "file:///project/archive.zip#subdirectory=examples/demo"

    assert _file_url_to_relative_path(url, "/project") == url


@pytest.mark.parametrize("directory", ["a b", "a #1", "a%20b", "a%23"])
@pytest.mark.parametrize("editable", [False, True])
def test_pipfile_entry_keeps_local_path(tmp_path, monkeypatch, directory, editable):
    (tmp_path / directory).mkdir()
    if editable:
        (tmp_path / directory / "pyproject.toml").write_text(_PYPROJECT["pyproject.toml"])
        path, expected = f"./{directory}", {"editable": True}
    else:
        path, expected = f"./{directory}/mypkg-1.0-py3-none-any.whl", {}
        (tmp_path / path).touch()
    (tmp_path / "Pipfile").write_text("[packages]\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    line = f"-e {path}" if editable else path

    _, _, entry = Project(chdir=False).pipfile.generate_entry(
        line, line, category="packages"
    )

    assert entry == {"path": path, **expected}


@pytest.mark.parametrize("directory", ["a b", "a#1", "a%20b"])
@pytest.mark.parametrize("as_url", [True, False])
def test_requirements_import_keeps_file_url(tmp_path, monkeypatch, directory, as_url):
    wheel = tmp_path / directory / "mypkg-1.0-py3-none-any.whl"
    wheel.parent.mkdir()
    wheel.touch()
    (tmp_path / "Pipfile").write_text("[packages]\n")
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(wheel.as_uri() if as_url else f"./{directory}/{wheel.name}")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    project = Project(chdir=False)

    import_requirements(project, r=str(requirements))

    assert project.pipfile.parsed["packages"]["mypkg"] == {"file": wheel.as_uri()}


@pytest.mark.parametrize(
    "line, path, name, extras, subdirectory",
    [
        ("./demo #1/demo.zip", "./demo #1/demo.zip", None, (), None),
        ("-e ./demo#1", "./demo#1", None, (), None),
        ("./demo#1/demo.zip[cli]", "./demo#1/demo.zip", None, ("cli",), None),
        ("./a#1/demo.zip#subdirectory=b/c", "./a#1/demo.zip", None, (), "b/c"),
        ("-e ./demo#egg=demo[cli]", "./demo", "demo", ("cli",), None),
        ("./demo.zip#md5=0", "./demo.zip", None, (), None),
    ],
)
def test_direct_reference_keeps_hash_in_path(line, path, name, extras, subdirectory):
    ref = parse_direct_reference(line)

    assert ref.is_path
    assert (ref.url, ref.name, ref.extras) == (path, name, extras)
    assert ref.subdirectory == subdirectory
