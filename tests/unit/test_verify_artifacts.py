"""Tests for pipenv.routines.verify_artifacts."""

import hashlib
import json
import os
import zipfile

import pytest

from pipenv.routines.verify_artifacts import verify_artifacts
from pipenv.utils.supply_chain import SupplyChainError
from pipenv.vendor import tomlkit

PY312 = {
    "python_version": "3.12",
    "python_full_version": "3.12.4",
    "os_name": "posix",
    "sys_platform": "linux",
    "platform_machine": "x86_64",
    "platform_system": "Linux",
    "platform_release": "6.5.0",
    "platform_version": "Linux",
    "platform_python_implementation": "CPython",
    "implementation_name": "cpython",
    "implementation_version": "3.12.4",
}


def write_pylock(
    tmp_path,
    packages,
    *,
    dependency_groups=("default",),
    default_groups=("default",),
    name="pylock.toml",
):
    doc = tomlkit.document()
    doc["lock-version"] = "1.0"
    doc["created-by"] = "test"
    if dependency_groups is not None:
        doc["dependency-groups"] = list(dependency_groups)
    doc["default-groups"] = list(default_groups)
    doc["packages"] = packages
    path = tmp_path / name
    path.write_text(tomlkit.dumps(doc), encoding="utf-8")
    return path


def write_pipfile_lock(tmp_path, lock, name="Pipfile.lock"):
    path = tmp_path / name
    path.write_text(json.dumps(lock), encoding="utf-8")
    return path


def wheel_bytes(payload=b"wheel-contents"):
    import io

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("pkg/__init__.py", payload)
    return buf.getvalue()


def digest(data, algo):
    return hashlib.new(algo, data).hexdigest()


def make_wheel(directory, filename, payload=b"wheel-contents"):
    path = directory / filename
    path.write_bytes(wheel_bytes(payload))
    return path


def pylock_entry(name, version, wheels, **kwargs):
    package = {"name": name, "version": version, "index": "https://pypi.org/simple"}
    package["wheels"] = wheels
    package.update(kwargs)
    return package


def wheel_record(filename, data, algos=("sha256",)):
    return {
        "name": filename,
        "hashes": {algo: digest(data, algo) for algo in algos},
    }


def test_perfect_wheelhouse_exits_zero(tmp_path):
    data = wheel_bytes(b"perfect")
    wheel = "six-1.11.0-py2.py3-none-any.whl"
    path = write_pylock(
        tmp_path,
        [pylock_entry("six", "1.11.0", [wheel_record(wheel, data)])],
    )
    house = tmp_path / "wheelhouse"
    house.mkdir()
    (house / wheel).write_bytes(data)
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 0
    assert [r.bucket for r in report.entries] == ["verified"]


def test_wrong_bytes_is_mismatch(tmp_path):
    data = wheel_bytes(b"original")
    wheel = "six-1.11.0-py2.py3-none-any.whl"
    path = write_pylock(
        tmp_path,
        [pylock_entry("six", "1.11.0", [wheel_record(wheel, data)])],
    )
    house = tmp_path / "wheelhouse"
    house.mkdir()
    (house / wheel).write_bytes(wheel_bytes(b"tampered"))
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 1
    assert report.entries[0].bucket == "mismatch"


def test_foreign_platform_only_is_not_applicable(tmp_path):
    data = wheel_bytes(b"foreign")
    wheel = "pkg-1.0-py3-none-macosx_10_9_x86_64.whl"
    path = write_pylock(
        tmp_path,
        [pylock_entry("pkg", "1.0", [wheel_record(wheel, data)])],
    )
    house = tmp_path / "wheelhouse"
    house.mkdir()
    (house / wheel).write_bytes(data)
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 0
    assert report.entries[0].bucket == "not-applicable"


def test_foreign_platform_bad_bytes_is_mismatch(tmp_path):
    data = wheel_bytes(b"original")
    wheel = "pkg-1.0-py3-none-macosx_10_9_x86_64.whl"
    path = write_pylock(
        tmp_path,
        [pylock_entry("pkg", "1.0", [wheel_record(wheel, data)])],
    )
    house = tmp_path / "wheelhouse"
    house.mkdir()
    (house / wheel).write_bytes(wheel_bytes(b"tampered"))
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 1
    assert report.entries[0].bucket == "mismatch"


def test_compatible_recorded_but_absent_is_missing(tmp_path):
    data = wheel_bytes(b"data")
    wheel = "six-1.11.0-py3-none-any.whl"
    path = write_pylock(
        tmp_path,
        [pylock_entry("six", "1.11.0", [wheel_record(wheel, data)])],
    )
    house = tmp_path / "wheelhouse"
    house.mkdir()
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 1
    assert report.entries[0].bucket == "missing"


def test_foreign_only_recorded_no_compatible_is_not_missing(tmp_path):
    data = wheel_bytes(b"foreign")
    wheel = "pkg-1.0-py3-none-macosx_10_9_x86_64.whl"
    path = write_pylock(
        tmp_path,
        [pylock_entry("pkg", "1.0", [wheel_record(wheel, data)])],
    )
    house = tmp_path / "wheelhouse"
    house.mkdir()  # nothing present at all
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 0
    assert report.entries[0].bucket == "not-applicable"


def test_multi_compatible_one_corrupt_fails(tmp_path):
    good = wheel_bytes(b"good")
    bad_expected = wheel_bytes(b"expected-bad")
    good_name = "pkg-1.0-py2.py3-none-any.whl"
    bad_name = "pkg-1.0-py3-none-any.whl"
    path = write_pylock(
        tmp_path,
        [
            pylock_entry(
                "pkg",
                "1.0",
                [
                    wheel_record(good_name, good),
                    wheel_record(bad_name, bad_expected),
                ],
            )
        ],
    )
    house = tmp_path / "wheelhouse"
    house.mkdir()
    (house / good_name).write_bytes(good)
    (house / bad_name).write_bytes(wheel_bytes(b"tampered"))
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 1
    assert report.entries[0].bucket == "mismatch"


def test_multi_compatible_one_present_ok_passes(tmp_path):
    good = wheel_bytes(b"good")
    good_name = "pkg-1.0-py2.py3-none-any.whl"
    absent_name = "pkg-1.0-py3-none-any.whl"
    path = write_pylock(
        tmp_path,
        [
            pylock_entry(
                "pkg",
                "1.0",
                [
                    wheel_record(good_name, good),
                    wheel_record(absent_name, wheel_bytes(b"absent")),
                ],
            )
        ],
    )
    house = tmp_path / "wheelhouse"
    house.mkdir()
    (house / good_name).write_bytes(good)
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 0
    assert report.entries[0].bucket == "verified"


def test_swapped_duplicates_are_caught(tmp_path):
    one = wheel_bytes(b"one")
    two = wheel_bytes(b"two")
    name_one = "aaa-1.0-py3-none-any.whl"
    name_two = "bbb-1.0-py3-none-any.whl"
    path = write_pylock(
        tmp_path,
        [
            pylock_entry("aaa", "1.0", [wheel_record(name_one, one)]),
            pylock_entry("bbb", "1.0", [wheel_record(name_two, two)]),
        ],
    )
    house = tmp_path / "wheelhouse"
    house.mkdir()
    (house / name_one).write_bytes(two)  # swapped
    (house / name_two).write_bytes(one)  # swapped
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 1
    assert [r.bucket for r in report.entries] == ["mismatch", "mismatch"]


@pytest.mark.skipif(
    os.name == "nt", reason="symlink creation needs privileges on Windows"
)
def test_symlink_escape_is_rejected(tmp_path):
    data = wheel_bytes(b"escape")
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "six-1.11.0-py3-none-any.whl"
    target.write_bytes(data)
    wheel = "six-1.11.0-py3-none-any.whl"
    path = write_pylock(
        tmp_path,
        [pylock_entry("six", "1.11.0", [wheel_record(wheel, data)])],
    )
    house = tmp_path / "wheelhouse"
    house.mkdir()
    os.symlink(target, house / wheel)
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 1
    assert any(f.status == "rejected" for f in report.files)


def test_legacy_pipfile_lock_hash_membership(tmp_path, capsys):
    data = wheel_bytes(b"legacy")
    house = tmp_path / "wheelhouse"
    house.mkdir()
    wheel = "six-1.11.0-py2.py3-none-any.whl"
    (house / wheel).write_bytes(data)
    lock = {
        "_meta": {"sources": []},
        "default": {
            "six": {
                "version": "==1.11.0",
                "hashes": [f"sha256:{digest(data, 'sha256')}"],
            }
        },
    }
    path = write_pipfile_lock(tmp_path, lock)
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 0
    assert report.entries[0].bucket == "hash-membership"
    assert (
        "package-level digest membership (no filename recorded)"
        in capsys.readouterr().err
    )


def test_legacy_pipfile_lock_no_match_is_missing(tmp_path):
    house = tmp_path / "wheelhouse"
    house.mkdir()
    (house / "six-1.11.0-py2.py3-none-any.whl").write_bytes(wheel_bytes(b"x"))
    lock = {
        "default": {
            "six": {
                "version": "==1.11.0",
                "hashes": ["sha256:" + "0" * 64],
            }
        }
    }
    path = write_pipfile_lock(tmp_path, lock)
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 1
    assert report.entries[0].bucket == "missing"


def test_sdist_only_entry_reports_missing_with_message(tmp_path):
    sdist = "six-1.11.0.tar.gz"
    sdist_bytes = b"sdist-bytes"
    package = {
        "name": "six",
        "version": "1.11.0",
        "index": "https://pypi.org/simple",
        "sdist": {
            "name": sdist,
            "hashes": {"sha256": digest(sdist_bytes, "sha256")},
        },
    }
    path = write_pylock(tmp_path, [package])
    house = tmp_path / "wheelhouse"
    house.mkdir()
    (house / sdist).write_bytes(sdist_bytes)
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 1
    assert report.entries[0].bucket == "missing"
    assert "no wheel recorded (sdist-only entry)" in report.entries[0].detail


def test_unrelated_file_non_strict_exits_zero(tmp_path):
    data = wheel_bytes(b"unrelated")
    wheel = "six-1.11.0-py3-none-any.whl"
    path = write_pylock(
        tmp_path,
        [pylock_entry("six", "1.11.0", [wheel_record(wheel, data)])],
    )
    house = tmp_path / "wheelhouse"
    house.mkdir()
    (house / wheel).write_bytes(data)
    make_wheel(house, "other-1.0-py3-none-any.whl", payload=b"other")
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 0
    assert any(
        f.name == "other-1.0-py3-none-any.whl" and f.status == "unrelated"
        for f in report.files
    )


def test_unrelated_file_strict_exits_one(tmp_path):
    data = wheel_bytes(b"unrelated2")
    wheel = "six-1.11.0-py3-none-any.whl"
    path = write_pylock(
        tmp_path,
        [pylock_entry("six", "1.11.0", [wheel_record(wheel, data)])],
    )
    house = tmp_path / "wheelhouse"
    house.mkdir()
    (house / wheel).write_bytes(data)
    make_wheel(house, "other-1.0-py3-none-any.whl", payload=b"other")
    report = verify_artifacts(house, lock_path=path, environment=PY312, strict=True)
    assert report.exit_code() == 1


def test_invalid_filename_non_strict_then_strict(tmp_path):
    data = wheel_bytes(b"ok")
    wheel = "six-1.11.0-py3-none-any.whl"
    path = write_pylock(
        tmp_path,
        [pylock_entry("six", "1.11.0", [wheel_record(wheel, data)])],
    )
    house = tmp_path / "wheelhouse"
    house.mkdir()
    (house / wheel).write_bytes(data)
    (house / "not-a-wheel.whl").write_bytes(b"junk")
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 0
    assert any(f.status == "invalid" for f in report.files)
    strict_report = verify_artifacts(
        house, lock_path=path, environment=PY312, strict=True
    )
    assert strict_report.exit_code() == 1


def test_blake2_only_digests_are_unverifiable(tmp_path):
    data = wheel_bytes(b"blake2")
    wheel = "six-1.11.0-py3-none-any.whl"
    package = pylock_entry(
        "six",
        "1.11.0",
        [{"name": wheel, "hashes": {"md5": digest(data, "md5")}}],
    )
    path = write_pylock(tmp_path, [package])
    house = tmp_path / "wheelhouse"
    house.mkdir()
    (house / wheel).write_bytes(data)
    relaxed = verify_artifacts(house, lock_path=path, environment=PY312)
    assert relaxed.exit_code() == 0
    assert relaxed.entries[0].bucket == "unverifiable"
    strict = verify_artifacts(house, lock_path=path, environment=PY312, strict=True)
    assert strict.exit_code() == 2
    assert strict.entries[0].bucket == "unverifiable"


def test_mixed_usable_and_unsupported_digest_verifies(tmp_path):
    data = wheel_bytes(b"mixed")
    wheel = "six-1.11.0-py3-none-any.whl"
    package = pylock_entry(
        "six",
        "1.11.0",
        [
            {
                "name": wheel,
                "hashes": {
                    "sha256": digest(data, "sha256"),
                    "md5": digest(data, "md5"),
                },
            }
        ],
    )
    path = write_pylock(tmp_path, [package])
    house = tmp_path / "wheelhouse"
    house.mkdir()
    (house / wheel).write_bytes(data)
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 0
    assert report.entries[0].bucket == "verified"


def test_filename_mismatch_satisfies_but_flagged(tmp_path):
    data = wheel_bytes(b"rename-me")
    recorded = "six-1.11.0-py3-none-any.whl"
    present = "six-1.11.0-py2.py3-none-any.whl"
    path = write_pylock(
        tmp_path,
        [pylock_entry("six", "1.11.0", [wheel_record(recorded, data)])],
    )
    house = tmp_path / "wheelhouse"
    house.mkdir()
    (house / present).write_bytes(data)  # same bytes, wrong name
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 1
    assert report.entries[0].bucket == "filename-mismatch"


def test_recorded_filename_present_wrong_bytes_is_mismatch(tmp_path):
    data = wheel_bytes(b"right")
    wheel = "six-1.11.0-py3-none-any.whl"
    path = write_pylock(
        tmp_path,
        [pylock_entry("six", "1.11.0", [wheel_record(wheel, data)])],
    )
    house = tmp_path / "wheelhouse"
    house.mkdir()
    (house / wheel).write_bytes(wheel_bytes(b"wrong"))
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 1
    assert report.entries[0].bucket == "mismatch"


def test_editable_entry_is_unverifiable_unless_skipped(tmp_path):
    package = {
        "name": "local-pkg",
        "version": "1.0",
        "directory": {"path": "/src/local", "editable": True},
    }
    path = write_pylock(tmp_path, [package])
    house = tmp_path / "wheelhouse"
    house.mkdir()
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 0
    assert report.entries[0].bucket == "unverifiable"
    skipped = verify_artifacts(
        house, lock_path=path, environment=PY312, skip_editable=True
    )
    assert skipped.entries == []
    strict = verify_artifacts(house, lock_path=path, environment=PY312, strict=True)
    assert strict.exit_code() == 2


def test_mutable_ref_vcs_entry_is_unverifiable_strict_exit_2(tmp_path):
    package = {
        "name": "gitpkg",
        "version": "1.0",
        "vcs": {
            "type": "git",
            "url": "https://example.com/repo.git",
            "commit-id": "main",
        },
    }
    path = write_pylock(tmp_path, [package])
    house = tmp_path / "wheelhouse"
    house.mkdir()
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 0
    assert report.entries[0].bucket == "unverifiable"
    strict = verify_artifacts(house, lock_path=path, environment=PY312, strict=True)
    assert strict.exit_code() == 2


def test_missing_directory_raises(tmp_path):
    with pytest.raises(SupplyChainError):
        verify_artifacts(tmp_path / "nope", environment=PY312)


def test_regular_file_as_dir_raises(tmp_path):
    target = tmp_path / "file.txt"
    target.write_text("x", encoding="utf-8")
    with pytest.raises(SupplyChainError):
        verify_artifacts(target, environment=PY312)


def test_unreadable_lock_raises(tmp_path):
    house = tmp_path / "wheelhouse"
    house.mkdir()
    bad = tmp_path / "lock.toml"
    bad.write_text("this is not [ valid toml", encoding="utf-8")
    with pytest.raises(SupplyChainError):
        verify_artifacts(house, lock_path=bad, environment=PY312)


def test_subdirectory_contents_are_ignored(tmp_path):
    data = wheel_bytes(b"nested")
    wheel = "six-1.11.0-py3-none-any.whl"
    path = write_pylock(
        tmp_path,
        [pylock_entry("six", "1.11.0", [wheel_record(wheel, data)])],
    )
    house = tmp_path / "wheelhouse"
    nested = house / "subdir"
    nested.mkdir(parents=True)
    (nested / wheel).write_bytes(data)  # nested wheels must not count
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 1
    assert report.entries[0].bucket == "missing"
    assert report.files == []


def test_recorded_sdist_filename_mismatch_is_detected(tmp_path):
    sdist_bytes = b"real-sdist"
    sdist = "six-1.11.0.tar.gz"
    wheel = "six-1.11.0-py3-none-any.whl"
    wheel_data = wheel_bytes(b"wheel")
    package = {
        "name": "six",
        "version": "1.11.0",
        "index": "https://pypi.org/simple",
        "wheels": [wheel_record(wheel, wheel_data)],
        "sdist": {
            "name": sdist,
            "hashes": {"sha256": digest(sdist_bytes, "sha256")},
        },
    }
    path = write_pylock(tmp_path, [package])
    house = tmp_path / "wheelhouse"
    house.mkdir()
    (house / wheel).write_bytes(wheel_data)
    (house / sdist).write_bytes(b"forged-sdist")
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.exit_code() == 1
    assert report.entries[0].bucket == "mismatch"


def test_summary_line_and_counts(tmp_path):
    data = wheel_bytes(b"summary")
    wheel = "six-1.11.0-py3-none-any.whl"
    path = write_pylock(
        tmp_path,
        [pylock_entry("six", "1.11.0", [wheel_record(wheel, data)])],
    )
    house = tmp_path / "wheelhouse"
    house.mkdir()
    (house / wheel).write_bytes(data)
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    line = report.summarize()
    assert "verified=1" in line
    assert report.exit_code() == 0


def test_target_interpreter_controls_wheel_compatibility(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from pipenv.routines import verify_artifacts as verifier

    def probe(cmd, **kwargs):
        assert cmd[:3] == ["target-python", "-I", "-S"]
        return SimpleNamespace(stdout="py399-none-any\n")

    monkeypatch.setattr(verifier.subprocess, "run", probe)
    wheel = "six-1.11.0-py399-none-any.whl"
    house = tmp_path / "wheelhouse"
    house.mkdir()
    data = wheel_bytes()
    (house / wheel).write_bytes(data)
    path = write_pylock(
        tmp_path, [pylock_entry("six", "1.11.0", [wheel_record(wheel, data)])]
    )
    report = verify_artifacts(
        house, lock_path=path, environment=PY312, target_python="target-python"
    )
    assert report.exit_code() == 0


@pytest.mark.parametrize("filename", ["demo-1.0.tar.gz", "demo-1.0-py399-none-any.whl"])
@pytest.mark.parametrize("archive", [False, True])
def test_digest_membership_requires_compatible_wheel(tmp_path, filename, archive):
    house = tmp_path / "wheelhouse"
    house.mkdir()
    (house / filename).write_bytes(b"artifact")
    sha = digest(b"artifact", "sha256")
    if archive:
        ref = {"path": filename, "hashes": {"sha256": sha}}
        path = write_pylock(
            tmp_path, [{"name": "demo", "version": "1.0", "archive": ref}]
        )
    else:
        pin = {"version": "==1.0", "hashes": [f"sha256:{sha}"]}
        path = write_pipfile_lock(tmp_path, {"default": {"demo": pin}})
    report = verify_artifacts(house, lock_path=path, environment=PY312, strict=True)
    assert report.entries[0].bucket == "missing"
    assert report.exit_code() == 1


@pytest.mark.parametrize("strict", [False, True])
def test_unhashed_sdist_cannot_hide_absent_wheel(tmp_path, strict):
    wheel = wheel_record("demo-1.0-py3-none-any.whl", b"wheel")
    package = pylock_entry("demo", "1.0", [wheel], sdist={"name": "demo-1.0.tar.gz"})
    path = write_pylock(tmp_path, [package])
    house = tmp_path / "wheelhouse"
    house.mkdir()
    report = verify_artifacts(house, lock_path=path, environment=PY312, strict=strict)
    assert report.entries[0].bucket == "missing"
    assert report.exit_code() == 1


@pytest.mark.parametrize(
    "location",
    [
        {
            "url": "https://files.example.org/demo-1.0%2Blocal-py3-none-any.whl?token=private#fragment"
        },
        {"path": "dist/demo-1.0+local-py3-none-any.whl"},
    ],
)
def test_implicit_pylock_wheel_filename(tmp_path, location):
    wheel = {**location, "hashes": {"sha256": digest(b"wheel", "sha256")}}
    path = write_pylock(tmp_path, [pylock_entry("demo", "1.0+local", [wheel])])
    house = tmp_path / "wheelhouse"
    house.mkdir()
    file = house / "demo-1.0+local-py3-none-any.whl"
    file.write_bytes(b"wheel")
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.entries[0].bucket == "verified"
    file.rename(house / "other-1.0-py3-none-any.whl")
    report = verify_artifacts(house, lock_path=path, environment=PY312)
    assert report.entries[0].bucket == "filename-mismatch"
    assert report.exit_code() == 1


def test_editable_in_second_section_stays_unverifiable(tmp_path):
    house = tmp_path / "wheelhouse"
    house.mkdir()
    (house / "demo-1.0-py3-none-any.whl").write_bytes(b"wheel")
    pin = {"version": "==1.0", "hashes": ["sha256:" + digest(b"wheel", "sha256")]}
    lock = {
        "default": {"demo": pin},
        "develop": {"demo": {"editable": True, "path": "."}},
    }
    path = write_pipfile_lock(tmp_path, lock)
    report = verify_artifacts(house, lock_path=path, environment=PY312, strict=True)
    assert {r.bucket for r in report.entries} == {"hash-membership", "unverifiable"}
    assert report.exit_code() == 2


def test_unknown_marker_takes_precedence_over_absent_wheel(tmp_path):
    wheel = wheel_record("demo-1.0-py3-none-any.whl", b"wheel")
    package = pylock_entry("demo", "1.0", [wheel], marker="undefined_var == 'x'")
    path = write_pylock(tmp_path, [package])
    house = tmp_path / "wheelhouse"
    house.mkdir()
    report = verify_artifacts(house, lock_path=path, environment=PY312, strict=True)
    assert report.entries[0].bucket == "unverifiable"
    assert report.exit_code() == 2


@pytest.mark.parametrize("legacy", [True, False])
@pytest.mark.parametrize(
    "filename",
    [
        "other-1.0-py3-none-any.whl",
        "demo-2.0-py3-none-any.whl",
        "demo-1.0.0-py3-none-any.whl",
    ],
)
def test_wheel_identity_must_match_pin(tmp_path, legacy, filename):
    house = tmp_path / "wheelhouse"
    house.mkdir()
    data = wheel_bytes()
    (house / filename).write_bytes(data)
    if legacy:
        pin = {"version": "==1.0", "hashes": ["sha256:" + digest(data, "sha256")]}
        lock = write_pipfile_lock(tmp_path, {"default": {"demo": pin}})
    else:
        lock = write_pylock(
            tmp_path, [pylock_entry("demo", "1.0", [wheel_record(filename, data)])]
        )
    report = verify_artifacts(house, lock_path=lock, environment=PY312)
    if filename.startswith("demo-1.0.0-"):
        assert report.exit_code() == 0
    else:
        assert report.exit_code() == 1
        assert report.entries[0].bucket == ("missing" if legacy else "mismatch")
