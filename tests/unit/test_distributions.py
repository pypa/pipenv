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
    directory: Path, version="1.0.0", *, metadata=None, filename=None, top_dir=None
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
