"""Unit tests for :mod:`pipenv.utils.distributions`.

Fixtures are generated on the fly with ``zipfile``/``tarfile``; no
``python -m build`` is required.
"""

import hashlib
import tarfile
import zipfile
from pathlib import Path

import pytest

from pipenv.utils.distributions import (
    DistributionError,
    inspect_distribution,
    sha256_file,
    validate_selection,
)

WHEEL_METADATA = """\
Metadata-Version: 2.1
Name: demo-pkg
Version: {version}
Summary: demo package

Body text.
"""

SDIST_PKG_INFO = """\
Metadata-Version: 2.1
Name: demo-pkg
Version: {version}
Summary: demo package

Body text.
"""


def _wheel_name(version="1.0.0"):
    return f"demo_pkg-{version}-py3-none-any.whl"


def _make_wheel(
    directory: Path, version="1.0.0", *, dist_info_name=None, metadata=None, filename=None
):
    filename = filename or _wheel_name(version)
    dist_info = dist_info_name or f"demo_pkg-{version}.dist-info"
    path = directory / filename
    meta = (
        metadata if metadata is not None else WHEEL_METADATA.format(version=version)
    ).encode()
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{dist_info}/METADATA", meta)
        archive.writestr(f"{dist_info}/RECORD", "")
    return path


def _make_sdist_tarball(
    directory: Path,
    version="1.0.0",
    *,
    metadata=None,
    filename=None,
    top_dir=None,
    directories=(),
):
    filename = filename or f"demo_pkg-{version}.tar.gz"
    top = top_dir or f"demo_pkg-{version}"
    path = directory / filename
    meta = (
        metadata if metadata is not None else SDIST_PKG_INFO.format(version=version)
    ).encode()
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo(f"{top}/PKG-INFO")
        info.size = len(meta)
        import io

        archive.addfile(info, io.BytesIO(meta))
        for name in directories:
            entry = tarfile.TarInfo(name)
            entry.type = tarfile.DIRTYPE
            archive.addfile(entry)
    return path


def _make_sdist_zip(
    directory: Path, version="1.0.0", *, metadata=None, filename=None, top_dir=None
):
    filename = filename or f"demo_pkg-{version}.zip"
    top = top_dir or f"demo_pkg-{version}"
    path = directory / filename
    meta = (
        metadata if metadata is not None else SDIST_PKG_INFO.format(version=version)
    ).encode()
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{top}/PKG-INFO", meta)
    return path


# ---------------------------------------------------------------------------
# inspect_distribution: happy paths
# ---------------------------------------------------------------------------


def test_inspect_wheel(tmp_path):
    wheel = _make_wheel(tmp_path)
    info = inspect_distribution(wheel)
    assert info.kind == "wheel"
    assert info.filename == wheel.name
    assert info.path == wheel
    assert info.name == "demo-pkg"
    assert info.normalized_name == "demo-pkg"
    assert info.version == "1.0.0"
    assert info.size == wheel.stat().st_size
    assert info.sha256 == hashlib.sha256(wheel.read_bytes()).hexdigest()


def test_inspect_sdist_tar_gz(tmp_path):
    sdist = _make_sdist_tarball(tmp_path)
    info = inspect_distribution(sdist)
    assert info.kind == "sdist"
    assert info.filename == sdist.name
    assert info.normalized_name == "demo-pkg"
    assert info.version == "1.0.0"
    assert info.size == sdist.stat().st_size
    assert info.sha256 == sha256_file(sdist)


def test_inspect_sdist_zip(tmp_path):
    sdist = _make_sdist_zip(tmp_path)
    info = inspect_distribution(sdist)
    assert info.kind == "sdist"
    assert info.normalized_name == "demo-pkg"
    assert info.version == "1.0.0"


def test_inspect_dynamic_version_metadata(tmp_path):
    # Dynamic-version projects resolve the version at build time; it lives
    # in the metadata (and the filename) rather than in the source tree.
    version = "1.2.3.dev4+gcafe1234"
    wheel = _make_wheel(tmp_path, version=version)
    info = inspect_distribution(wheel)
    assert info.version == "1.2.3.dev4+gcafe1234"

    sdist = _make_sdist_tarball(tmp_path, version=version)
    info = inspect_distribution(sdist)
    assert info.version == "1.2.3.dev4+gcafe1234"


def test_inspect_normalizes_version(tmp_path):
    sdist = _make_sdist_tarball(tmp_path, version="1.0", filename="demo_pkg-1.0.tar.gz")
    info = inspect_distribution(sdist)
    assert info.version == "1.0"


def test_sha256_file_streams(tmp_path):
    path = tmp_path / "blob.bin"
    payload = b"x" * (1024 * 1024 + 7)
    path.write_bytes(payload)
    assert sha256_file(path) == hashlib.sha256(payload).hexdigest()


# ---------------------------------------------------------------------------
# inspect_distribution: failures
# ---------------------------------------------------------------------------


def test_missing_file_rejected(tmp_path):
    with pytest.raises(DistributionError, match="No such file"):
        inspect_distribution(tmp_path / "nope-1.0.0-py3-none-any.whl")


def test_tgz_rejected(tmp_path):
    tgz = tmp_path / "demo_pkg-1.0.0.tgz"
    tgz.write_bytes(b"not really a tarball")
    with pytest.raises(DistributionError, match="tgz"):
        inspect_distribution(tgz)


def test_unknown_extension_rejected(tmp_path):
    odd = tmp_path / "demo_pkg-1.0.0.rar"
    odd.write_bytes(b"junk")
    with pytest.raises(DistributionError, match="Unsupported distribution format"):
        inspect_distribution(odd)


def test_invalid_wheel_filename_rejected(tmp_path):
    wheel = _make_wheel(tmp_path, filename="demo_pkg-not-a-version-py3-none-any.whl")
    with pytest.raises(DistributionError, match="invalid filename"):
        inspect_distribution(wheel)


def test_invalid_sdist_filename_rejected(tmp_path):
    sdist = _make_sdist_tarball(tmp_path, filename="demo_pkg-not-a-version.tar.gz")
    with pytest.raises(DistributionError, match="invalid filename"):
        inspect_distribution(sdist)


def test_corrupt_wheel_rejected(tmp_path):
    corrupt = tmp_path / "demo_pkg-1.0.0-py3-none-any.whl"
    corrupt.write_bytes(b"this is not a zip file")
    with pytest.raises(DistributionError, match="not a readable wheel"):
        inspect_distribution(corrupt)


def test_corrupt_sdist_rejected(tmp_path):
    corrupt = tmp_path / "demo_pkg-1.0.0.tar.gz"
    corrupt.write_bytes(b"this is not a gzip tarball")
    with pytest.raises(DistributionError, match="not a readable sdist"):
        inspect_distribution(corrupt)


def test_wheel_without_metadata_rejected(tmp_path):
    wheel = tmp_path / "demo_pkg-1.0.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("demo_pkg/__init__.py", "")
    with pytest.raises(DistributionError, match="METADATA"):
        inspect_distribution(wheel)


@pytest.mark.parametrize("member", ["other-2.0.dist-info/WHEEL", "other-2.0.dist-info/"])
def test_wheel_with_extra_dist_info_without_metadata_rejected(tmp_path, member):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr(member, "")
    with pytest.raises(DistributionError, match=r"multiple \.dist-info directories"):
        inspect_distribution(wheel)


def test_wheel_with_nested_dist_info_allowed(tmp_path):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr("demo_pkg/vendor/other-2.0.dist-info/METADATA", "")
    assert inspect_distribution(wheel).normalized_name == "demo-pkg"


@pytest.mark.parametrize(
    "member",
    [
        "sub/../other-2.0.dist-info/METADATA",
        "sub/../other-2.0.dist-info/WHEEL",
        "sub/../other-2.0.dist-info/",
        "other-2.0.DIST-INFO/METADATA",
        "other-2.0.DIST-INFO/WHEEL",
        "other-2.0.DIST-INFO/",
        "DEMO_PKG-1.0.0.DIST-INFO/WHEEL",
    ],
)
def test_wheel_with_obfuscated_extra_dist_info_rejected(tmp_path, member):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr(member, "")
    with pytest.raises(DistributionError, match=r"multiple \.dist-info directories"):
        inspect_distribution(wheel)


def test_wheel_with_slashless_unix_dir_extra_dist_info_rejected(tmp_path):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        entry = zipfile.ZipInfo("other-2.0.dist-info")
        entry.create_system = 3
        entry.external_attr = 0o040755 << 16
        archive.writestr(entry, "")
    with pytest.raises(DistributionError, match=r"multiple \.dist-info directories"):
        inspect_distribution(wheel)


def test_wheel_with_duplicate_normalized_metadata_rejected(tmp_path):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr("demo_pkg-1.0.0.dist-info/sub/../METADATA", "")
    with pytest.raises(DistributionError, match="multiple dist-info METADATA entries"):
        inspect_distribution(wheel)


@pytest.mark.parametrize(
    "member",
    [
        "demo_pkg-1.0.0.dist-info/sub/../METADATA",
        "sub/../demo_pkg-1.0.0.dist-info/METADATA",
    ],
)
def test_wheel_with_only_aliased_metadata_rejected(tmp_path, member):
    wheel = tmp_path / "demo_pkg-1.0.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(member, WHEEL_METADATA.format(version="1.0.0"))
        archive.writestr("demo_pkg-1.0.0.dist-info/RECORD", "")
    with pytest.raises(
        DistributionError, match=r"no literal 'demo_pkg-1\.0\.0\.dist-info/METADATA'"
    ):
        inspect_distribution(wheel)


def test_wheel_with_only_uppercase_dist_info_rejected(tmp_path):
    wheel = _make_wheel(tmp_path, dist_info_name="demo_pkg-1.0.0.DIST-INFO")
    with pytest.raises(DistributionError, match="METADATA"):
        inspect_distribution(wheel)


def test_wheel_with_normalized_same_dist_info_allowed(tmp_path):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr("sub/../demo_pkg-1.0.0.dist-info/entry_points.txt", "")
    assert inspect_distribution(wheel).normalized_name == "demo-pkg"


def test_sdist_without_pkg_info_rejected(tmp_path):
    sdist = tmp_path / "demo_pkg-1.0.0.tar.gz"
    import io

    with tarfile.open(sdist, "w:gz") as archive:
        data = b"print('hello')\n"
        info = tarfile.TarInfo("demo_pkg-1.0.0/setup.py")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    with pytest.raises(DistributionError, match="PKG-INFO"):
        inspect_distribution(sdist)


def test_metadata_missing_name_rejected(tmp_path):
    wheel = _make_wheel(tmp_path, metadata="Metadata-Version: 2.1\nVersion: 1.0.0\n\n")
    with pytest.raises(DistributionError, match="Name"):
        inspect_distribution(wheel)


def test_metadata_missing_version_rejected(tmp_path):
    wheel = _make_wheel(tmp_path, metadata="Metadata-Version: 2.1\nName: demo-pkg\n\n")
    with pytest.raises(DistributionError, match="Version"):
        inspect_distribution(wheel)


def test_metadata_invalid_version_rejected(tmp_path):
    wheel = _make_wheel(
        tmp_path,
        metadata="Metadata-Version: 2.1\nName: demo-pkg\nVersion: not-a-version\n\n",
    )
    with pytest.raises(DistributionError, match="invalid version"):
        inspect_distribution(wheel)


def test_metadata_empty_rejected(tmp_path):
    wheel = _make_wheel(tmp_path, metadata="")
    with pytest.raises(DistributionError):
        inspect_distribution(wheel)


def test_filename_metadata_name_mismatch_rejected(tmp_path):
    wheel = _make_wheel(
        tmp_path, metadata="Metadata-Version: 2.1\nName: other-pkg\nVersion: 1.0.0\n\n"
    )
    with pytest.raises(DistributionError, match="does not match metadata name"):
        inspect_distribution(wheel)


def test_filename_metadata_version_mismatch_rejected(tmp_path):
    wheel = _make_wheel(
        tmp_path, metadata="Metadata-Version: 2.1\nName: demo-pkg\nVersion: 2.0.0\n\n"
    )
    with pytest.raises(DistributionError, match="does not match metadata version"):
        inspect_distribution(wheel)


@pytest.mark.parametrize(
    "dist_info_name",
    ["other_pkg-1.0.0.dist-info", "demo_pkg-9.9.dist-info", "demo_pkg.dist-info"],
)
def test_wheel_dist_info_identity_mismatch_rejected(tmp_path, dist_info_name):
    wheel = _make_wheel(tmp_path, dist_info_name=dist_info_name)
    with pytest.raises(DistributionError, match="dist-info directory"):
        inspect_distribution(wheel)


def test_wheel_dist_info_escaped_name_accepted(tmp_path):
    wheel = _make_wheel(tmp_path, dist_info_name="Demo_Pkg-1.0.dist-info")
    assert inspect_distribution(wheel).normalized_name == "demo-pkg"


@pytest.mark.parametrize("top_dir", ["other_pkg-1.0.0", "demo_pkg-9.9", "demo_pkg"])
def test_sdist_top_level_identity_mismatch_rejected(tmp_path, top_dir):
    sdist = _make_sdist_tarball(tmp_path, top_dir=top_dir)
    with pytest.raises(DistributionError, match="sdist top-level directory"):
        inspect_distribution(sdist)


def test_sdist_zip_top_level_identity_mismatch_rejected(tmp_path):
    sdist = _make_sdist_zip(tmp_path, top_dir="other_pkg-1.0.0")
    with pytest.raises(DistributionError, match="sdist top-level directory"):
        inspect_distribution(sdist)


@pytest.mark.parametrize(
    "members",
    [
        ["demo-1.0/PKG-INFO", "other-9.0/pyproject.toml"],
        ["PKG-INFO", "other-9.0/pyproject.toml"],
    ],
)
def test_sdist_tarball_members_outside_top_level_rejected(tmp_path, members):
    # PKG-INFO alone naming demo 1.0 must not bless project files that live
    # under a different root (or any root, when PKG-INFO is at the root).
    import io

    sdist = tmp_path / "demo-1.0.tar.gz"
    with tarfile.open(sdist, "w:gz") as archive:
        for name in members:
            data = (
                b"Name: demo\nVersion: 1.0\n"
                if name.endswith("PKG-INFO")
                else b"[project]\n"
            )
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    with pytest.raises(DistributionError, match="outside"):
        inspect_distribution(sdist)


def test_sdist_tarball_dot_slash_and_directory_entry_accepted(tmp_path):
    import io

    sdist = tmp_path / "demo-1.0.tar.gz"
    with tarfile.open(sdist, "w:gz") as archive:
        dir_info = tarfile.TarInfo("./demo-1.0/")
        dir_info.type = tarfile.DIRTYPE
        archive.addfile(dir_info)
        for name, data in [
            ("./demo-1.0/PKG-INFO", b"Name: demo\nVersion: 1.0\n"),
            ("demo-1.0/pyproject.toml", b"[project]\n"),
        ]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    assert inspect_distribution(sdist).normalized_name == "demo"


def test_sdist_zip_root_pkg_info_legacy_accepted(tmp_path):
    sdist = tmp_path / "demo-1.0.zip"
    with zipfile.ZipFile(sdist, "w") as archive:
        archive.writestr("PKG-INFO", "Name: demo\nVersion: 1.0\n")
        archive.writestr("pyproject.toml", "[project]\n")
    assert inspect_distribution(sdist).normalized_name == "demo"


@pytest.mark.parametrize(
    "members",
    [
        # Legacy root PKG-INFO must not bless a second root in zip sdists
        # either; the tarball path already rejected this layout.
        ["PKG-INFO", "other-9.0/pyproject.toml"],
        # ``..`` segments are judged by where the member lands, not by
        # its first segment.
        ["demo-1.0/PKG-INFO", "demo-1.0/../other-9.0/pyproject.toml"],
        ["demo-1.0/PKG-INFO", "demo-1.0/sub/../../other-9.0/pyproject.toml"],
        ["demo-1.0/PKG-INFO", "demo-1.0/../../evil.py"],
    ],
)
def test_sdist_zip_members_outside_top_level_rejected(tmp_path, members):
    sdist = tmp_path / "demo-1.0.zip"
    with zipfile.ZipFile(sdist, "w") as archive:
        for name in members:
            data = (
                "Name: demo\nVersion: 1.0\n"
                if name.endswith("PKG-INFO")
                else "[project]\n"
            )
            archive.writestr(name, data)
    with pytest.raises(DistributionError, match="outside"):
        inspect_distribution(sdist)


@pytest.mark.parametrize(
    "member",
    [
        "demo-1.0/../other-9.0/pyproject.toml",
        "demo-1.0/../../evil.py",
    ],
)
def test_sdist_tarball_dotdot_members_rejected(tmp_path, member):
    import io

    sdist = tmp_path / "demo-1.0.tar.gz"
    with tarfile.open(sdist, "w:gz") as archive:
        for name, data in [
            ("demo-1.0/PKG-INFO", b"Name: demo\nVersion: 1.0\n"),
            (member, b"[project]\n"),
        ]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    with pytest.raises(DistributionError, match="outside"):
        inspect_distribution(sdist)


@pytest.mark.parametrize(
    "link_type,target",
    [
        (tarfile.SYMTYPE, "/etc"),
        (tarfile.SYMTYPE, "../../etc"),
        (tarfile.LNKTYPE, "other-9.0/pyproject.toml"),
    ],
)
def test_sdist_tarball_escaping_link_rejected(tmp_path, link_type, target):
    import io

    sdist = tmp_path / "demo-1.0.tar.gz"
    with tarfile.open(sdist, "w:gz") as archive:
        data = b"Name: demo\nVersion: 1.0\n"
        info = tarfile.TarInfo("demo-1.0/PKG-INFO")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("demo-1.0/link")
        link.type = link_type
        link.linkname = target
        archive.addfile(link)
    with pytest.raises(DistributionError, match="points outside"):
        inspect_distribution(sdist)


def test_sdist_tarball_internal_link_and_dotdot_accepted(tmp_path):
    import io

    sdist = tmp_path / "demo-1.0.tar.gz"
    with tarfile.open(sdist, "w:gz") as archive:
        for name, data in [
            ("demo-1.0/PKG-INFO", b"Name: demo\nVersion: 1.0\n"),
            ("demo-1.0/sub/../pyproject.toml", b"[project]\n"),
        ]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("demo-1.0/link")
        link.type = tarfile.SYMTYPE
        link.linkname = "pyproject.toml"
        archive.addfile(link)
    assert inspect_distribution(sdist).normalized_name == "demo"


def test_sdist_zip_escaping_symlink_rejected(tmp_path):
    sdist = tmp_path / "demo-1.0.zip"
    with zipfile.ZipFile(sdist, "w") as archive:
        archive.writestr("demo-1.0/PKG-INFO", "Name: demo\nVersion: 1.0\n")
        link = zipfile.ZipInfo("demo-1.0/link")
        link.create_system = 3
        link.external_attr = 0o120777 << 16
        archive.writestr(link, "/etc")
    with pytest.raises(DistributionError, match="points outside"):
        inspect_distribution(sdist)


@pytest.mark.parametrize(
    "members",
    [
        # A Windows extractor reads ``\`` as a separator, so these land
        # outside the top-level directory even though POSIX parsing sees
        # a single in-root segment.
        ["demo-1.0/PKG-INFO", "demo-1.0/..\\other-9.0\\pyproject.toml"],
        ["demo-1.0/PKG-INFO", "demo-1.0/sub\\..\\..\\evil.py"],
        ["PKG-INFO", "other-9.0\\pyproject.toml"],
    ],
)
def test_sdist_zip_windows_separator_members_rejected(tmp_path, members):
    sdist = tmp_path / "demo-1.0.zip"
    with zipfile.ZipFile(sdist, "w") as archive:
        for name in members:
            data = (
                "Name: demo\nVersion: 1.0\n"
                if name.endswith("PKG-INFO")
                else "[project]\n"
            )
            archive.writestr(name, data)
    with pytest.raises(DistributionError, match="outside"):
        inspect_distribution(sdist)


@pytest.mark.parametrize(
    "link_type,target",
    [
        (tarfile.SYMTYPE, "..\\..\\etc"),
        (tarfile.LNKTYPE, "other-9.0\\pyproject.toml"),
    ],
)
def test_sdist_tarball_windows_separator_link_rejected(tmp_path, link_type, target):
    import io

    sdist = tmp_path / "demo-1.0.tar.gz"
    with tarfile.open(sdist, "w:gz") as archive:
        data = b"Name: demo\nVersion: 1.0\n"
        info = tarfile.TarInfo("demo-1.0/PKG-INFO")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("demo-1.0/link")
        link.type = link_type
        link.linkname = target
        archive.addfile(link)
    with pytest.raises(DistributionError, match="points outside"):
        inspect_distribution(sdist)


@pytest.mark.parametrize(
    "member",
    [
        "../evil.py",
        "demo_pkg/../../evil.py",
        "demo_pkg-1.0.0.data/scripts/../../../evil.py",
        "/tmp/evil.py",
        # Exactly double-rooted: PurePosixPath parts start with "//".
        "//evil.py",
        "C:/evil.py",
        # Drive-relative: first component continues past the colon.
        "C:evil.py",
        "C:demo_pkg/evil.py",
        # A Windows extractor reads ``\\`` as a separator.
        "demo_pkg\\..\\..\\evil.py",
    ],
)
def test_wheel_escaping_member_rejected(tmp_path, member):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr(member, "x")
    with pytest.raises(DistributionError, match="outside the archive root"):
        inspect_distribution(wheel)


@pytest.mark.parametrize(
    "target",
    [
        "../../etc",
        "/etc/passwd",
        "//etc/passwd",
        "C:/Windows",
        "C:Windows",
        "..\\..\\etc",
    ],
)
def test_wheel_escaping_symlink_rejected(tmp_path, target):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        link = zipfile.ZipInfo("demo_pkg/link")
        link.create_system = 3
        link.external_attr = 0o120777 << 16
        archive.writestr(link, target)
    with pytest.raises(DistributionError, match="points outside the archive root"):
        inspect_distribution(wheel)


def test_wheel_internal_dotdot_and_symlink_accepted(tmp_path):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr("demo_pkg/sub/../__init__.py", "")
        link = zipfile.ZipInfo("demo_pkg/link")
        link.create_system = 3
        link.external_attr = 0o120777 << 16
        archive.writestr(link, "__init__.py")
    assert inspect_distribution(wheel).normalized_name == "demo-pkg"


@pytest.mark.parametrize(
    "member",
    [
        "demo_pkg/__init__.py",
        "demo_pkg/./__init__.py",
        "demo_pkg/sub/../__init__.py",
    ],
)
def test_wheel_duplicate_member_rejected(tmp_path, member):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr("demo_pkg/__init__.py", "A = 1\n")
        archive.writestr(member, "A = 2\n")
    with pytest.raises(DistributionError, match="duplicate wheel member"):
        inspect_distribution(wheel)


@pytest.mark.parametrize(
    "member",
    [
        "demo_pkg-1.0.0/demo.py",
        "demo_pkg-1.0.0/./demo.py",
        "demo_pkg-1.0.0/sub/../demo.py",
    ],
)
def test_sdist_tarball_duplicate_member_rejected(tmp_path, member):
    import io

    sdist = tmp_path / "demo_pkg-1.0.0.tar.gz"
    meta = SDIST_PKG_INFO.format(version="1.0.0").encode()
    with tarfile.open(sdist, "w:gz") as archive:
        for name, data in [
            ("demo_pkg-1.0.0/PKG-INFO", meta),
            ("demo_pkg-1.0.0/demo.py", b"A = 1\n"),
            (member, b"A = 2\n"),
        ]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    with pytest.raises(DistributionError, match="duplicate sdist member"):
        inspect_distribution(sdist)


def test_sdist_tarball_repeated_directory_accepted(tmp_path):
    directory = "demo_pkg-1.0.0/sub"
    sdist = _make_sdist_tarball(tmp_path, directories=(directory, directory))
    assert inspect_distribution(sdist).normalized_name == "demo-pkg"


def test_sdist_tarball_directory_outside_root_rejected(tmp_path):
    sdist = _make_sdist_tarball(tmp_path, directories=("other/sub",))
    with pytest.raises(DistributionError, match="outside the sdist top-level directory"):
        inspect_distribution(sdist)


def test_sdist_zip_duplicate_member_rejected(tmp_path):
    sdist = _make_sdist_zip(tmp_path)
    with zipfile.ZipFile(sdist, "a") as archive:
        archive.writestr("demo_pkg-1.0.0/Demo.py", "A = 1\n")
        archive.writestr("demo_pkg-1.0.0/./demo.py", "A = 2\n")
    with pytest.raises(DistributionError, match="duplicate sdist member") as exc:
        inspect_distribution(sdist)
    for name in ("demo_pkg-1.0.0/Demo.py", "demo_pkg-1.0.0/./demo.py"):
        assert repr(name) in str(exc.value)


def test_sdist_top_level_escaped_name_accepted(tmp_path):
    sdist = _make_sdist_tarball(tmp_path, top_dir="Demo_Pkg-1.0")
    assert inspect_distribution(sdist).normalized_name == "demo-pkg"


def test_sdist_filename_metadata_version_mismatch_rejected(tmp_path):
    sdist = _make_sdist_tarball(
        tmp_path,
        filename="demo_pkg-1.0.0.tar.gz",
        metadata="Metadata-Version: 2.1\nName: demo-pkg\nVersion: 2.0.0\n\n",
    )
    with pytest.raises(DistributionError, match="does not match metadata version"):
        inspect_distribution(sdist)


# ---------------------------------------------------------------------------
# validate_selection
# ---------------------------------------------------------------------------


def test_validate_selection_empty_rejected(tmp_path):
    with pytest.raises(DistributionError, match="nothing selected"):
        validate_selection([])


def test_validate_selection_happy_path(tmp_path):
    wheel = _make_wheel(tmp_path, version="1.0.0")
    sdist = _make_sdist_tarball(tmp_path, version="1.0.0")
    infos = validate_selection([wheel, sdist])
    assert [info.kind for info in infos] == ["wheel", "sdist"]
    assert {info.version for info in infos} == {"1.0.0"}


def test_validate_selection_missing_file_rejected(tmp_path):
    wheel = _make_wheel(tmp_path)
    with pytest.raises(DistributionError, match="No such file"):
        validate_selection([wheel, tmp_path / "ghost-1.0.0-py3-none-any.whl"])


def test_validate_selection_duplicate_path_rejected(tmp_path):
    wheel = _make_wheel(tmp_path)
    with pytest.raises(DistributionError, match="duplicate file"):
        validate_selection([wheel, wheel])


def test_validate_selection_duplicate_basename_rejected(tmp_path):
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    wheel_a = _make_wheel(dir_a)
    wheel_b = _make_wheel(dir_b)
    with pytest.raises(DistributionError, match="duplicate filename"):
        validate_selection([wheel_a, wheel_b])


def test_validate_selection_mixed_release_rejected(tmp_path):
    wheel = _make_wheel(tmp_path, version="1.0.0")
    sdist = _make_sdist_tarball(tmp_path, version="2.0.0")
    with pytest.raises(DistributionError, match="mixed releases"):
        validate_selection([wheel, sdist])


def test_validate_selection_mixed_name_rejected(tmp_path):
    wheel = _make_wheel(tmp_path, version="1.0.0")
    other = tmp_path / "other_pkg-1.0.0.tar.gz"
    meta = SDIST_PKG_INFO.format(version="1.0.0").replace("demo-pkg", "other-pkg")
    sdist = _make_sdist_tarball(
        tmp_path,
        version="1.0.0",
        filename="other_pkg-1.0.0.tar.gz",
        metadata=meta,
        top_dir="other_pkg-1.0.0",
    )
    assert other.name == "other_pkg-1.0.0.tar.gz"
    with pytest.raises(DistributionError, match="mixed releases"):
        validate_selection([wheel, sdist])


def test_validate_selection_invalid_member_rejected(tmp_path):
    corrupt = tmp_path / "demo_pkg-1.0.0-py3-none-any.whl"
    corrupt.write_bytes(b"junk")
    valid = _make_sdist_tarball(tmp_path)
    with pytest.raises(DistributionError):
        validate_selection([corrupt, valid])


def test_encrypted_wheel_metadata_rejected_as_distribution_error(tmp_path):
    wheel = _make_wheel(tmp_path)
    data = bytearray(wheel.read_bytes())
    data[6] |= 1  # local header: encrypted flag
    central = data.find(b"PK\x01\x02")
    data[central + 8] |= 1  # central directory: encrypted flag
    wheel.write_bytes(data)
    with pytest.raises(DistributionError, match="not a readable wheel"):
        inspect_distribution(wheel)


def test_unsupported_wheel_compression_rejected_as_distribution_error(tmp_path):
    import struct

    wheel = _make_wheel(tmp_path)
    data = bytearray(wheel.read_bytes())
    struct.pack_into("<H", data, 8, 99)  # local header compression method
    central = data.find(b"PK\x01\x02")
    struct.pack_into("<H", data, central + 10, 99)
    wheel.write_bytes(data)
    with pytest.raises(DistributionError, match="not a readable wheel"):
        inspect_distribution(wheel)


def test_sdist_with_multiple_pkg_info_candidates_rejected(tmp_path):
    import io

    path = tmp_path / "demo_pkg-1.0.0.tar.gz"
    with tarfile.open(path, "w:gz") as archive:
        for top, name in [("demo_pkg-1.0.0", "demo-pkg"), ("other-9.0", "other")]:
            meta = f"Name: {name}\nVersion: 1.0.0\n".encode()
            info = tarfile.TarInfo(f"{top}/PKG-INFO")
            info.size = len(meta)
            archive.addfile(info, io.BytesIO(meta))
    with pytest.raises(DistributionError, match="multiple PKG-INFO"):
        inspect_distribution(path)


def test_zip_sdist_with_multiple_pkg_info_candidates_rejected(tmp_path):
    path = tmp_path / "demo_pkg-1.0.0.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("demo_pkg-1.0.0/PKG-INFO", "Name: demo-pkg\nVersion: 1.0.0\n")
        archive.writestr("other-9.0/PKG-INFO", "Name: other\nVersion: 9.0\n")
    with pytest.raises(DistributionError, match="multiple PKG-INFO"):
        inspect_distribution(path)


def test_metadata_with_duplicate_name_or_version_rejected(tmp_path):
    metadata = "Name: demo-pkg\nName: other\nVersion: 1.0.0\nVersion: 9.0\n"
    wheel = _make_wheel(tmp_path, metadata=metadata)
    with pytest.raises(DistributionError, match="duplicate 'Name'"):
        inspect_distribution(wheel)


def test_validate_selection_case_variant_duplicate_basename_rejected(tmp_path):
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    wheel_a = _make_wheel(dir_a)
    wheel_b = _make_wheel(dir_b, filename="DEMO_PKG-1.0.0-py3-none-any.whl")
    with pytest.raises(DistributionError, match="duplicate filename"):
        validate_selection([wheel_a, wheel_b])


@pytest.mark.parametrize(
    "member_type", [tarfile.FIFOTYPE, tarfile.CHRTYPE, tarfile.BLKTYPE]
)
def test_sdist_tarball_special_member_rejected(tmp_path, member_type):
    import io

    path = tmp_path / "demo_pkg-1.0.0.tar.gz"
    meta = SDIST_PKG_INFO.format(version="1.0.0").encode()
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo("demo_pkg-1.0.0/PKG-INFO")
        info.size = len(meta)
        archive.addfile(info, io.BytesIO(meta))
        special = tarfile.TarInfo("demo_pkg-1.0.0/node")
        special.type = member_type
        special.devmajor = 1
        special.devminor = 3
        archive.addfile(special)
    with pytest.raises(DistributionError, match="not a regular file"):
        inspect_distribution(path)


@pytest.mark.parametrize("mode", [0o010644, 0o020644, 0o060644, 0o140755])
def test_wheel_special_member_rejected(tmp_path, mode):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        entry = zipfile.ZipInfo("demo_pkg/node")
        entry.create_system = 3
        entry.external_attr = mode << 16
        archive.writestr(entry, "")
    with pytest.raises(DistributionError, match="not a regular file"):
        inspect_distribution(wheel)


def test_sdist_zip_special_member_rejected(tmp_path):
    sdist = _make_sdist_zip(tmp_path)
    with zipfile.ZipFile(sdist, "a") as archive:
        entry = zipfile.ZipInfo("demo_pkg-1.0.0/pipe")
        entry.create_system = 3
        entry.external_attr = 0o010644 << 16
        archive.writestr(entry, "")
    with pytest.raises(DistributionError, match="fifo, not a regular file"):
        inspect_distribution(sdist)


@pytest.mark.parametrize(
    "members",
    [
        [("demo_pkg", "x"), ("demo_pkg/", "")],
        [("demo_pkg/", ""), ("demo_pkg", "x")],
        [("demo_pkg", "x"), ("demo_pkg/__init__.py", "")],
        [("demo_pkg/__init__.py", ""), ("demo_pkg", "x")],
        [("demo_pkg", "x"), ("demo_pkg/sub/", "")],
        [("demo_pkg/sub/__init__.py", ""), ("demo_pkg/sub", "x")],
    ],
)
def test_wheel_path_conflict_rejected(tmp_path, members):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        for name, data in members:
            archive.writestr(name, data)
    with pytest.raises(DistributionError, match="conflicting wheel member"):
        inspect_distribution(wheel)


def test_wheel_directory_entries_accepted(tmp_path):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr("demo_pkg/__init__.py", "")
        # Directory entries may repeat and may follow the files under
        # them; neither is a path conflict.
        archive.writestr("demo_pkg/", "")
        archive.writestr("demo_pkg/", "")
        archive.writestr("demo_pkg/sub/", "")
        archive.writestr("demo_pkg/sub/module.py", "")
    assert inspect_distribution(wheel).normalized_name == "demo-pkg"


@pytest.mark.parametrize(
    "members",
    [
        [("demo_pkg-1.0.0/demo", b"x", False), ("demo_pkg-1.0.0/demo", b"", True)],
        [("demo_pkg-1.0.0/demo", b"", True), ("demo_pkg-1.0.0/demo", b"x", False)],
        [
            ("demo_pkg-1.0.0/demo", b"x", False),
            ("demo_pkg-1.0.0/demo/module.py", b"", False),
        ],
        [
            ("demo_pkg-1.0.0/demo/module.py", b"", False),
            ("demo_pkg-1.0.0/demo", b"x", False),
        ],
    ],
)
def test_sdist_tarball_path_conflict_rejected(tmp_path, members):
    import io

    path = tmp_path / "demo_pkg-1.0.0.tar.gz"
    meta = SDIST_PKG_INFO.format(version="1.0.0").encode()
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo("demo_pkg-1.0.0/PKG-INFO")
        info.size = len(meta)
        archive.addfile(info, io.BytesIO(meta))
        for name, data, is_dir in members:
            entry = tarfile.TarInfo(name)
            if is_dir:
                entry.type = tarfile.DIRTYPE
                archive.addfile(entry)
            else:
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
    with pytest.raises(DistributionError, match="conflicting sdist member"):
        inspect_distribution(path)


@pytest.mark.parametrize(
    "members",
    [
        [("demo_pkg-1.0.0/demo", "x"), ("demo_pkg-1.0.0/demo/", "")],
        [("demo_pkg-1.0.0/demo/", ""), ("demo_pkg-1.0.0/demo", "x")],
        [("demo_pkg-1.0.0/demo", "x"), ("demo_pkg-1.0.0/demo/module.py", "")],
    ],
)
def test_sdist_zip_path_conflict_rejected(tmp_path, members):
    sdist = _make_sdist_zip(tmp_path)
    with zipfile.ZipFile(sdist, "a") as archive:
        for name, data in members:
            archive.writestr(name, data)
    with pytest.raises(DistributionError, match="conflicting sdist member"):
        inspect_distribution(sdist)


def test_wheel_repeated_unix_directory_without_trailing_slash(tmp_path):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        for name in ("demo_pkg", "./demo_pkg"):
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o040755 << 16
            archive.writestr(entry, "")
        archive.writestr("demo_pkg/module.py", "")
    assert inspect_distribution(wheel).normalized_name == "demo-pkg"


@pytest.mark.parametrize(
    "members",
    [
        # Case-variant duplicates land on one path on a
        # case-insensitive filesystem.
        [("demo_pkg/Foo.py", "x"), ("demo_pkg/foo.py", "y")],
        # Case-variant file/directory conflicts, both orders.
        [("demo_pkg/Foo", "x"), ("demo_pkg/foo/", "")],
        [("demo_pkg/foo/", ""), ("demo_pkg/Foo", "x")],
        [("demo_pkg/Foo", "x"), ("demo_pkg/foo/module.py", "")],
        [("demo_pkg/foo/module.py", ""), ("demo_pkg/Foo", "x")],
    ],
)
def test_wheel_case_variant_member_collision_rejected(tmp_path, members):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        for name, data in members:
            archive.writestr(name, data)
    with pytest.raises(DistributionError, match="duplicate|conflicting") as exc:
        inspect_distribution(wheel)
    for name, _ in members:
        assert repr(name) in str(exc.value)


def test_wheel_case_variant_directory_entries_accepted(tmp_path):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr("demo_pkg/module.py", "")
        # A case-variant spelling of a directory other members imply
        # names the same directory; it is not a conflict.
        archive.writestr("DEMO_PKG/", "")
    assert inspect_distribution(wheel).normalized_name == "demo-pkg"


def test_sdist_case_variant_member_collision_rejected(tmp_path):
    import io

    path = tmp_path / "demo_pkg-1.0.0.tar.gz"
    meta = SDIST_PKG_INFO.format(version="1.0.0").encode()
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo("demo_pkg-1.0.0/PKG-INFO")
        info.size = len(meta)
        archive.addfile(info, io.BytesIO(meta))
        for name in ("demo_pkg-1.0.0/Foo.py", "demo_pkg-1.0.0/foo.py"):
            entry = tarfile.TarInfo(name)
            entry.size = 1
            archive.addfile(entry, io.BytesIO(b"x"))
    with pytest.raises(DistributionError, match="duplicate sdist member") as exc:
        inspect_distribution(path)
    for name in ("demo_pkg-1.0.0/Foo.py", "demo_pkg-1.0.0/foo.py"):
        assert repr(name) in str(exc.value)


@pytest.mark.parametrize("mode", [0o104755, 0o102755, 0o106755, 0o042755])
def test_wheel_privileged_member_rejected(tmp_path, mode):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        entry = zipfile.ZipInfo("demo_pkg/tool")
        entry.create_system = 3
        entry.external_attr = mode << 16
        archive.writestr(entry, "x")
    with pytest.raises(DistributionError, match="permission bits"):
        inspect_distribution(wheel)


@pytest.mark.parametrize("mode", [0o4755, 0o2755])
def test_sdist_tarball_privileged_member_rejected(tmp_path, mode):
    import io

    path = tmp_path / "demo_pkg-1.0.0.tar.gz"
    meta = SDIST_PKG_INFO.format(version="1.0.0").encode()
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo("demo_pkg-1.0.0/PKG-INFO")
        info.size = len(meta)
        archive.addfile(info, io.BytesIO(meta))
        entry = tarfile.TarInfo("demo_pkg-1.0.0/tool")
        entry.size = 1
        entry.mode = mode
        archive.addfile(entry, io.BytesIO(b"x"))
    with pytest.raises(DistributionError, match="permission bits"):
        inspect_distribution(path)


def test_sdist_zip_privileged_member_rejected(tmp_path):
    sdist = _make_sdist_zip(tmp_path)
    with zipfile.ZipFile(sdist, "a") as archive:
        entry = zipfile.ZipInfo("demo_pkg-1.0.0/tool")
        entry.create_system = 3
        entry.external_attr = 0o104755 << 16
        archive.writestr(entry, "x")
    with pytest.raises(DistributionError, match="permission bits"):
        inspect_distribution(sdist)


def test_executable_and_sticky_members_accepted(tmp_path):
    # Plain executable bits are legitimate (console scripts), and the
    # sticky bit on a directory is not a privilege escalation.
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        tool = zipfile.ZipInfo("demo_pkg/tool")
        tool.create_system = 3
        tool.external_attr = 0o100755 << 16
        archive.writestr(tool, "x")
        shared = zipfile.ZipInfo("demo_pkg/shared/")
        shared.create_system = 3
        shared.external_attr = 0o041777 << 16
        archive.writestr(shared, "")
    assert inspect_distribution(wheel).normalized_name == "demo-pkg"


@pytest.mark.parametrize(
    "members",
    [
        # NFC and NFD spellings of one name land on one path on a
        # normalization-insensitive filesystem.
        [("demo_pkg/caf\u00e9.py", "x"), ("demo_pkg/cafe\u0301.py", "y")],
        [("demo_pkg/caf\u00e9/module.py", "x"), ("demo_pkg/cafe\u0301", "y")],
    ],
)
def test_wheel_unicode_normalization_collision_rejected(tmp_path, members):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        for name, data in members:
            archive.writestr(name, data)
    with pytest.raises(DistributionError, match="duplicate|conflicting") as exc:
        inspect_distribution(wheel)
    for name, _ in members:
        assert repr(name) in str(exc.value)


def test_sdist_unicode_normalization_collision_rejected(tmp_path):
    import io

    path = tmp_path / "demo_pkg-1.0.0.tar.gz"
    meta = SDIST_PKG_INFO.format(version="1.0.0").encode()
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo("demo_pkg-1.0.0/PKG-INFO")
        info.size = len(meta)
        archive.addfile(info, io.BytesIO(meta))
        for name in ("demo_pkg-1.0.0/caf\u00e9.py", "demo_pkg-1.0.0/cafe\u0301.py"):
            entry = tarfile.TarInfo(name)
            entry.size = 1
            archive.addfile(entry, io.BytesIO(b"x"))
    with pytest.raises(DistributionError, match="duplicate sdist member"):
        inspect_distribution(path)


@pytest.mark.parametrize(
    "member",
    [
        "demo_pkg/CON",
        "demo_pkg/con.py",
        "demo_pkg/AUX.txt",
        "demo_pkg/nul",
        "demo_pkg/COM1",
        "demo_pkg/lpt9.py",
        "demo_pkg/COM\u00b9.txt",
        "demo_pkg/LPT\u00b2",
        "demo_pkg/CoM\u00b3.py",
        "demo_pkg/lPt\u00b9.txt",
        "demo_pkg/CONIN$",
        "demo_pkg/CONOUT$",
        "demo_pkg/ConIn$.txt",
        "demo_pkg/cOnOuT$.log",
        "demo_pkg/foo.",
        "demo_pkg/foo ",
        "demo_pkg/dir./module.py",
        "demo_pkg/dir /module.py",
        "demo_pkg/what?.py",
        "demo_pkg/a|b.py",
        "demo_pkg/a<b.py",
        "demo_pkg/a>b.py",
        'demo_pkg/a"b.py',
        "demo_pkg/a:b.py",
        "demo_pkg/file.txt:stream",
        "demo_pkg/\x01bad.py",
        "demo_pkg/\x1fbad.py",
    ],
)
def test_wheel_windows_uncreatable_member_rejected(tmp_path, member):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr(member, "x")
    with pytest.raises(DistributionError, match="path component"):
        inspect_distribution(wheel)


@pytest.mark.parametrize(
    ("member", "match"),
    [
        ("demo_pkg-1.0.0/CON.py", "reserved Windows device name"),
        ("demo_pkg-1.0.0/what?.py", "forbids in file names"),
        ("demo_pkg-1.0.0/file.txt:stream", "forbids in file names"),
    ],
)
def test_sdist_windows_uncreatable_member_rejected(tmp_path, member, match):
    sdist = _make_sdist_zip(tmp_path)
    with zipfile.ZipFile(sdist, "a") as archive:
        archive.writestr(member, "x")
    with pytest.raises(DistributionError, match=match):
        inspect_distribution(sdist)


def test_windows_lookalike_members_accepted(tmp_path):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr("demo_pkg/console.py", "x")
        archive.writestr("demo_pkg/com10.py", "x")
        archive.writestr("demo_pkg/.hidden", "x")
        archive.writestr("demo_pkg/caf\u00e9.py", "x")
        archive.writestr("demo_pkg/it's [ok] (v2)+=;,@#$%^&{}~`!.py", "x")
    assert inspect_distribution(wheel).normalized_name == "demo-pkg"


def test_wheel_empty_symlink_target_rejected(tmp_path):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        entry = zipfile.ZipInfo("demo_pkg/link")
        entry.create_system = 3
        entry.external_attr = 0o120777 << 16
        archive.writestr(entry, "")
    with pytest.raises(DistributionError, match="empty target"):
        inspect_distribution(wheel)


@pytest.mark.parametrize("link_type", [tarfile.SYMTYPE, tarfile.LNKTYPE])
def test_sdist_empty_link_target_rejected(tmp_path, link_type):
    import io

    path = tmp_path / "demo_pkg-1.0.0.tar.gz"
    meta = SDIST_PKG_INFO.format(version="1.0.0").encode()
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo("demo_pkg-1.0.0/PKG-INFO")
        info.size = len(meta)
        archive.addfile(info, io.BytesIO(meta))
        link = tarfile.TarInfo("demo_pkg-1.0.0/link")
        link.type = link_type
        link.linkname = ""
        archive.addfile(link)
    with pytest.raises(DistributionError, match="empty target"):
        inspect_distribution(path)


@pytest.mark.parametrize(
    "target",
    [
        "../CON",
        "../con.py",
        "../file.txt:stream",
        "../trailing.",
        "../trailing ",
        "../a<b.py",
        # Judged on the resolved path, not the spelling.
        "sub/../../CON",
    ],
)
def test_wheel_windows_uncreatable_link_target_rejected(tmp_path, target):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        entry = zipfile.ZipInfo("demo_pkg/link")
        entry.create_system = 3
        entry.external_attr = 0o120777 << 16
        archive.writestr(entry, target)
    with pytest.raises(DistributionError, match="path component"):
        inspect_distribution(wheel)


@pytest.mark.parametrize(
    ("link_type", "target"),
    [
        (tarfile.SYMTYPE, "CON"),
        (tarfile.SYMTYPE, "file.txt:stream"),
        (tarfile.SYMTYPE, "trailing."),
        (tarfile.LNKTYPE, "demo_pkg-1.0.0/CON"),
        (tarfile.LNKTYPE, "demo_pkg-1.0.0/a|b.py"),
    ],
)
def test_sdist_windows_uncreatable_link_target_rejected(tmp_path, link_type, target):
    import io

    path = tmp_path / "demo_pkg-1.0.0.tar.gz"
    meta = SDIST_PKG_INFO.format(version="1.0.0").encode()
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo("demo_pkg-1.0.0/PKG-INFO")
        info.size = len(meta)
        archive.addfile(info, io.BytesIO(meta))
        link = tarfile.TarInfo("demo_pkg-1.0.0/link")
        link.type = link_type
        link.linkname = target
        archive.addfile(link)
    with pytest.raises(DistributionError, match="path component"):
        inspect_distribution(path)


@pytest.mark.parametrize(
    "member",
    [
        # 256 ASCII bytes in one component.
        "demo_pkg/" + "a" * 253 + ".py",
        # 129 characters but 257 UTF-8 bytes: the cap counts bytes.
        "demo_pkg/" + "\u00e9" * 127 + ".py",
        # An over-long directory component, not just the file name.
        "demo_pkg/" + "a" * 256 + "/module.py",
    ],
)
def test_wheel_overlong_component_member_rejected(tmp_path, member):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr(member, "x")
    with pytest.raises(DistributionError, match="255-byte"):
        inspect_distribution(wheel)


def test_wheel_component_at_255_byte_limit_accepted(tmp_path):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr("demo_pkg/" + "a" * 252 + ".py", "x")
        archive.writestr("demo_pkg/" + "\u00e9" * 126 + ".py", "x")
    assert inspect_distribution(wheel).normalized_name == "demo-pkg"


def test_sdist_overlong_component_member_rejected(tmp_path):
    sdist = _make_sdist_zip(tmp_path)
    with zipfile.ZipFile(sdist, "a") as archive:
        archive.writestr("demo_pkg-1.0.0/" + "a" * 4096, "x")
    with pytest.raises(DistributionError, match="4096 bytes, over the 255-byte") as exc:
        inspect_distribution(sdist)
    assert len(str(exc.value)) < 512


def test_sdist_tarball_overlong_component_member_rejected(tmp_path):
    import io

    path = tmp_path / "demo_pkg-1.0.0.tar.gz"
    meta = SDIST_PKG_INFO.format(version="1.0.0").encode()
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo("demo_pkg-1.0.0/PKG-INFO")
        info.size = len(meta)
        archive.addfile(info, io.BytesIO(meta))
        member = tarfile.TarInfo("demo_pkg-1.0.0/" + "a" * 256)
        member.size = 1
        archive.addfile(member, io.BytesIO(b"x"))
    with pytest.raises(DistributionError, match="255-byte"):
        inspect_distribution(path)


def test_wheel_overlong_component_link_target_rejected(tmp_path):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        entry = zipfile.ZipInfo("demo_pkg/link")
        entry.create_system = 3
        entry.external_attr = 0o120777 << 16
        archive.writestr(entry, "../" + "a" * 4096)
    with pytest.raises(DistributionError, match="4096 bytes, over the 255-byte") as exc:
        inspect_distribution(wheel)
    assert len(str(exc.value)) < 512


@pytest.mark.parametrize("link_type", [tarfile.SYMTYPE, tarfile.LNKTYPE])
def test_sdist_overlong_component_link_target_rejected(tmp_path, link_type):
    import io

    path = tmp_path / "demo_pkg-1.0.0.tar.gz"
    meta = SDIST_PKG_INFO.format(version="1.0.0").encode()
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo("demo_pkg-1.0.0/PKG-INFO")
        info.size = len(meta)
        archive.addfile(info, io.BytesIO(meta))
        link = tarfile.TarInfo("demo_pkg-1.0.0/link")
        link.type = link_type
        target = "a" * 256
        if link_type == tarfile.LNKTYPE:
            target = "demo_pkg-1.0.0/" + target
        link.linkname = target
        archive.addfile(link)
    with pytest.raises(DistributionError, match="255-byte"):
        inspect_distribution(path)


def _wheel_symlink(archive, name, target):
    entry = zipfile.ZipInfo(name)
    entry.create_system = 3
    entry.external_attr = 0o120777 << 16
    archive.writestr(entry, target)


def test_wheel_link_cycle_rejected(tmp_path):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        _wheel_symlink(archive, "demo_pkg/a", "b")
        _wheel_symlink(archive, "demo_pkg/b", "a")
    with pytest.raises(DistributionError, match="resolves in a cycle"):
        inspect_distribution(wheel)


def test_wheel_link_chain_to_file_accepted(tmp_path):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr("demo_pkg/real.py", "x")
        _wheel_symlink(archive, "demo_pkg/b", "real.py")
        _wheel_symlink(archive, "demo_pkg/a", "b")
    assert inspect_distribution(wheel).normalized_name == "demo-pkg"


@pytest.mark.parametrize(
    ("link_type", "target"),
    [
        (tarfile.SYMTYPE, "link"),
        (tarfile.LNKTYPE, "demo_pkg-1.0.0/link"),
    ],
)
def test_sdist_self_link_rejected(tmp_path, link_type, target):
    import io

    path = tmp_path / "demo_pkg-1.0.0.tar.gz"
    meta = SDIST_PKG_INFO.format(version="1.0.0").encode()
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo("demo_pkg-1.0.0/PKG-INFO")
        info.size = len(meta)
        archive.addfile(info, io.BytesIO(meta))
        link = tarfile.TarInfo("demo_pkg-1.0.0/link")
        link.type = link_type
        link.linkname = target
        archive.addfile(link)
    with pytest.raises(DistributionError, match="resolves in a cycle"):
        inspect_distribution(path)


@pytest.mark.parametrize(
    "links",
    [
        # The cycle runs through a subpath: a -> b/c with b -> a expands
        # to a/c, then a/c/c, never landing on a real member.
        [("demo_pkg/a", "b/c"), ("demo_pkg/b", "a")],
        [("demo_pkg/a", "a/x")],
        [("demo_pkg/a", "alias/alias/a"), ("demo_pkg/alias", ".")],
    ],
)
def test_wheel_link_subpath_cycle_rejected(tmp_path, links):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        for name, target in links:
            _wheel_symlink(archive, name, target)
    with pytest.raises(DistributionError, match="resolves in a cycle"):
        inspect_distribution(wheel)


def test_wheel_link_through_directory_link_accepted(tmp_path):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr("demo_pkg/sub/real.py", "x")
        _wheel_symlink(archive, "demo_pkg/dirlink", "sub")
        _wheel_symlink(archive, "demo_pkg/a", "dirlink/real.py")
    assert inspect_distribution(wheel).normalized_name == "demo-pkg"


def test_wheel_repeated_directory_link_accepted(tmp_path):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr("demo_pkg/real.py", "x")
        _wheel_symlink(archive, "demo_pkg/a", "alias/alias/real.py")
        _wheel_symlink(archive, "demo_pkg/alias", ".")
    assert inspect_distribution(wheel).normalized_name == "demo-pkg"


def _make_sdist_with_members(tmp_path, members):
    import io

    path = tmp_path / "demo_pkg-1.0.0.tar.gz"
    meta = SDIST_PKG_INFO.format(version="1.0.0").encode()
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo("demo_pkg-1.0.0/PKG-INFO")
        info.size = len(meta)
        archive.addfile(info, io.BytesIO(meta))
        for name, link_type, linkname, data in members:
            info = tarfile.TarInfo(name)
            info.type = link_type
            info.linkname = linkname
            if data is not None:
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
            else:
                archive.addfile(info)
    return path


@pytest.mark.parametrize(
    "members",
    [
        # The target must already exist when the hard link is created.
        [
            ("demo_pkg-1.0.0/link", tarfile.LNKTYPE, "demo_pkg-1.0.0/real.py", None),
            ("demo_pkg-1.0.0/real.py", tarfile.REGTYPE, "", b"x"),
        ],
        # Exact spelling is required at every step of the lookup.
        [
            ("demo_pkg-1.0.0/real.py", tarfile.REGTYPE, "", b"x"),
            ("demo_pkg-1.0.0/link", tarfile.LNKTYPE, "demo_pkg-1.0.0/REAL.py", None),
        ],
        [
            ("demo_pkg-1.0.0/real.py", tarfile.REGTYPE, "", b"x"),
            ("demo_pkg-1.0.0/sym", tarfile.SYMTYPE, "real.py", None),
            ("demo_pkg-1.0.0/link", tarfile.LNKTYPE, "demo_pkg-1.0.0/SYM", None),
        ],
        # An intermediate link cannot appear later either.
        [
            ("demo_pkg-1.0.0/real.py", tarfile.REGTYPE, "", b"x"),
            ("demo_pkg-1.0.0/link", tarfile.LNKTYPE, "demo_pkg-1.0.0/sym", None),
            ("demo_pkg-1.0.0/sym", tarfile.SYMTYPE, "real.py", None),
        ],
        # No member has the target name.
        [("demo_pkg-1.0.0/link", tarfile.LNKTYPE, "demo_pkg-1.0.0/nope.py", None)],
        # The target is a directory member.
        [
            ("demo_pkg-1.0.0/sub", tarfile.DIRTYPE, "", None),
            ("demo_pkg-1.0.0/link", tarfile.LNKTYPE, "demo_pkg-1.0.0/sub", None),
        ],
        # The target runs through a regular file member.
        [
            ("demo_pkg-1.0.0/real.py", tarfile.REGTYPE, "", b"x"),
            (
                "demo_pkg-1.0.0/link",
                tarfile.LNKTYPE,
                "demo_pkg-1.0.0/real.py/sub",
                None,
            ),
        ],
        # The target is a symlink to no member.
        [
            ("demo_pkg-1.0.0/sym", tarfile.SYMTYPE, "nope.py", None),
            ("demo_pkg-1.0.0/link", tarfile.LNKTYPE, "demo_pkg-1.0.0/sym", None),
        ],
    ],
)
def test_sdist_hardlink_without_file_member_rejected(tmp_path, members):
    path = _make_sdist_with_members(tmp_path, members)
    with pytest.raises(DistributionError, match="not a regular file member"):
        inspect_distribution(path)


@pytest.mark.parametrize(
    "members",
    [
        # A regular file followed by its hard link.
        [
            ("demo_pkg-1.0.0/real.py", tarfile.REGTYPE, "", b"x"),
            ("demo_pkg-1.0.0/link", tarfile.LNKTYPE, "demo_pkg-1.0.0/real.py", None),
        ],
        # Through a symlink to a regular file member.
        [
            ("demo_pkg-1.0.0/real.py", tarfile.REGTYPE, "", b"x"),
            ("demo_pkg-1.0.0/sym", tarfile.SYMTYPE, "real.py", None),
            ("demo_pkg-1.0.0/link", tarfile.LNKTYPE, "demo_pkg-1.0.0/sym", None),
        ],
        # Through another hard link to a regular file member.
        [
            ("demo_pkg-1.0.0/real.py", tarfile.REGTYPE, "", b"x"),
            (
                "demo_pkg-1.0.0/first",
                tarfile.LNKTYPE,
                "demo_pkg-1.0.0/real.py",
                None,
            ),
            (
                "demo_pkg-1.0.0/link",
                tarfile.LNKTYPE,
                "demo_pkg-1.0.0/first",
                None,
            ),
        ],
    ],
)
def test_sdist_hardlink_to_file_member_accepted(tmp_path, members):
    path = _make_sdist_with_members(tmp_path, members)
    assert inspect_distribution(path).normalized_name == "demo-pkg"


@pytest.mark.parametrize(
    "members",
    [
        # A trailing slash does not turn a regular file into a directory:
        # extraction creates the file, then the child cannot land under it.
        [
            ("demo_pkg-1.0.0/sub/", tarfile.REGTYPE, "", b"data"),
            ("demo_pkg-1.0.0/sub/child.py", tarfile.REGTYPE, "", b"x"),
        ],
        # Zero-byte regular files are still files, not directory entries.
        [
            ("demo_pkg-1.0.0/sub/", tarfile.REGTYPE, "", b""),
            ("demo_pkg-1.0.0/sub/child.py", tarfile.REGTYPE, "", b"x"),
        ],
        # The same holds for link members spelled with a trailing slash.
        [
            ("demo_pkg-1.0.0/real.py", tarfile.REGTYPE, "", b"x"),
            ("demo_pkg-1.0.0/alias/", tarfile.SYMTYPE, "real.py", None),
            ("demo_pkg-1.0.0/alias/child.py", tarfile.REGTYPE, "", b"x"),
        ],
        [
            ("demo_pkg-1.0.0/real.py", tarfile.REGTYPE, "", b"x"),
            (
                "demo_pkg-1.0.0/link/",
                tarfile.LNKTYPE,
                "demo_pkg-1.0.0/real.py",
                None,
            ),
            ("demo_pkg-1.0.0/link/child.py", tarfile.REGTYPE, "", b"x"),
        ],
    ],
)
def test_sdist_member_under_slash_spelled_file_rejected(tmp_path, members):
    path = _make_sdist_with_members(tmp_path, members)
    with pytest.raises(DistributionError, match="lands under file member"):
        inspect_distribution(path)


def test_sdist_slash_spelled_file_without_child_accepted(tmp_path):
    path = _make_sdist_with_members(
        tmp_path, [("demo_pkg-1.0.0/sub/", tarfile.REGTYPE, "", b"data")]
    )
    assert inspect_distribution(path).normalized_name == "demo-pkg"


def _zip_member(archive, name, mode, data):
    entry = zipfile.ZipInfo(name)
    entry.create_system = 3
    entry.external_attr = mode << 16
    archive.writestr(entry, data)


@pytest.mark.parametrize(
    "members",
    [
        # A trailing slash does not turn a zip regular file into a
        # directory when the recorded unix type says file: extraction
        # creates the file, then the child cannot land under it.
        [
            ("demo_pkg/sub/", 0o100644, "data"),
            ("demo_pkg/sub/child.py", None, "x"),
        ],
        # The same holds for symlink members spelled with a slash: a
        # child under the link would be written through it, landing
        # wherever the target points instead of under the link name.
        [
            ("demo_pkg/real.py", None, "x"),
            ("demo_pkg/alias/", 0o120777, "real.py"),
            ("demo_pkg/alias/child.py", None, "x"),
        ],
    ],
)
def test_wheel_member_under_slash_spelled_file_rejected(tmp_path, members):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        for name, mode, data in members:
            if mode is None:
                archive.writestr(name, data)
            else:
                _zip_member(archive, name, mode, data)
    with pytest.raises(DistributionError, match="lands under file member"):
        inspect_distribution(wheel)


@pytest.mark.parametrize(
    "members",
    [
        [
            ("demo_pkg-1.0.0/sub/", 0o100644, "data"),
            ("demo_pkg-1.0.0/sub/child.py", None, "x"),
        ],
        [
            ("demo_pkg-1.0.0/real.py", None, "x"),
            ("demo_pkg-1.0.0/alias/", 0o120777, "real.py"),
            ("demo_pkg-1.0.0/alias/child.py", None, "x"),
        ],
    ],
)
def test_sdist_zip_member_under_slash_spelled_file_rejected(tmp_path, members):
    path = _make_sdist_zip(tmp_path)
    with zipfile.ZipFile(path, "a") as archive:
        for name, mode, data in members:
            if mode is None:
                archive.writestr(name, data)
            else:
                _zip_member(archive, name, mode, data)
    with pytest.raises(DistributionError, match="lands under file member"):
        inspect_distribution(path)


def test_zip_slash_spelled_file_without_child_accepted(tmp_path):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        _zip_member(archive, "demo_pkg/sub/", 0o100644, "data")
    assert inspect_distribution(wheel).normalized_name == "demo-pkg"


def test_zip_directory_spellings_with_child_accepted(tmp_path):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        # DOS-created directory: trailing slash, DOS directory bit,
        # unix type bits left unset.
        entry = zipfile.ZipInfo("demo_pkg/dos/")
        entry.create_system = 0
        entry.external_attr = 0x10
        archive.writestr(entry, b"")
        archive.writestr("demo_pkg/dos/child.py", "x")
        # Unix directory type, with and without the trailing slash.
        _zip_member(archive, "demo_pkg/unix/", 0o040755, "")
        archive.writestr("demo_pkg/unix/child.py", "x")
        _zip_member(archive, "demo_pkg/bare", 0o040755, "")
        archive.writestr("demo_pkg/bare/child.py", "x")
    assert inspect_distribution(wheel).normalized_name == "demo-pkg"


def test_wheel_second_slash_spelled_dist_info_rejected(tmp_path):
    # Metadata discovery keeps the permissive spelling rule: an empty
    # slash-spelled second .dist-info counts as a directory there even
    # though its recorded unix type is a regular file.
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        _zip_member(archive, "other-1.0.dist-info/", 0o100644, "")
    with pytest.raises(DistributionError, match=r"multiple \.dist-info directories"):
        inspect_distribution(wheel)


def test_wheel_empty_member_name_rejected(tmp_path):
    wheel = _make_wheel(tmp_path)
    with zipfile.ZipFile(wheel, "a") as archive:
        archive.writestr(zipfile.ZipInfo(""), "x")
    with pytest.raises(DistributionError, match="empty name"):
        inspect_distribution(wheel)


def test_sdist_tar_empty_member_name_rejected(tmp_path):
    path = _make_sdist_with_members(tmp_path, [("", tarfile.REGTYPE, "", b"x")])
    with pytest.raises(DistributionError, match="empty name"):
        inspect_distribution(path)


def test_sdist_zip_empty_member_name_rejected(tmp_path):
    path = _make_sdist_zip(tmp_path)
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr(zipfile.ZipInfo(""), "x")
    with pytest.raises(DistributionError, match="empty name"):
        inspect_distribution(path)
