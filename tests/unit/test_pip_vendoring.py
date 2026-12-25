from pathlib import Path

import invoke
import pytest

from tasks import vendoring


@pytest.mark.parametrize("latest", [None, "packaging"])
def test_revendor_pip(tmp_path, monkeypatch, latest):
    pins = tmp_path / "pip-vendor.txt"
    pins.write_text("packaging==26.4\n")
    monkeypatch.setattr(vendoring, "PIP_VENDOR_PINS", pins)
    monkeypatch.setattr(vendoring, "_get_patched_dir", lambda ctx: tmp_path)
    vendor = tmp_path / "pip" / "_vendor"
    package = vendor / "packaging"
    package.mkdir(parents=True)
    (package / "obsolete.py").touch()
    manifest = vendor / "vendor.txt"
    manifest.write_text("packaging==26.3\nrequests==2.34.2\n")
    version = "27.0" if latest else "26.4"

    def install(args, check):
        assert check and "--no-deps" in args
        assert args[-1] == ("packaging" if latest else "packaging==26.4")
        root = Path(args[args.index("--target") + 1])
        info = root / f"packaging-{version}.dist-info"
        (info / "licenses").mkdir(parents=True)
        (info / "licenses" / "LICENSE").write_text("license")
        (info / "METADATA").write_text(f"Name: packaging\nVersion: {version}\n")
        (info / "WHEEL").write_text("Root-Is-Purelib: true\n")
        (root / "packaging").mkdir()
        (root / "packaging" / "__init__.py").write_text(
            "from packaging.version import Version\n"
        )

    monkeypatch.setattr(vendoring.subprocess, "run", install)
    vendoring.revendor_pip(invoke.Context(), latest=latest)

    assert pins.read_text() == f"packaging=={version}\n"
    assert manifest.read_text() == f"packaging=={version}\nrequests==2.34.2\n"
    assert not (package / "obsolete.py").exists()
    assert (package / "LICENSE").read_text() == "license"
    assert (package / "__init__.py").read_text() == (
        "from pipenv.patched.pip._vendor.packaging.version import Version\n"
    )


def test_build_shares_pip_backend_hooks():
    from pipenv.patched.pip._vendor import pyproject_hooks
    from pipenv.vendor.build import _builder

    assert _builder.pyproject_hooks is pyproject_hooks
    assert not (
        Path(vendoring.__file__).parents[2] / "pipenv/vendor/pyproject_hooks"
    ).exists()
