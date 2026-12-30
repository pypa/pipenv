import json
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
    bom = vendor / "bom.cdx.json"
    old_ref = "pkg:pypi/packaging@26.3"
    bom.write_text(
        json.dumps(
            {
                "components": [{"name": "packaging", "bom-ref": old_ref}],
                "dependencies": [
                    {"ref": "pip", "dependsOn": [old_ref]},
                    {"ref": old_ref},
                ],
            }
        )
    )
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
    inventory = json.loads(bom.read_text())
    ref = f"pkg:pypi/packaging@{version}"
    assert inventory["components"][0]["purl"] == ref
    assert inventory["dependencies"] == [{"ref": "pip", "dependsOn": [ref]}, {"ref": ref}]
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


def test_pip_urllib3_uses_bundled_idna(monkeypatch):
    from pipenv.patched.pip._vendor import idna, urllib3

    monkeypatch.setattr(idna, "encode", lambda *args, **kwargs: b"bundled")
    assert urllib3.util.parse_url("https://bücher.de").host == "bundled.de"
    assert "br" not in urllib3.util.request.ACCEPT_ENCODING.split(",")


def test_wheel_licenses_skip_source_download(tmp_path, monkeypatch):
    ctx = invoke.Context()
    (tmp_path / "vendor.txt").write_text(
        "platformdirs==4.16.0\nidna==3.22\nCacheControl==0.15.0\n"
    )
    for package, filename in (
        ("platformdirs", "LICENSE"),
        ("idna", "LICENSE.md"),
        ("cachecontrol", "LICENSE.txt"),
    ):
        (tmp_path / package).mkdir()
        (tmp_path / package / filename).write_text("license")
    monkeypatch.setattr(ctx, "run", pytest.fail)
    vendoring.download_licenses(ctx, tmp_path)

    (tmp_path / "platformdirs" / "LICENSE").unlink()
    assert vendoring.packages_missing_licenses(ctx, tmp_path) == ["platformdirs==4.16.0"]


def test_pip_cachecontrol_uses_bundled_dependencies():
    from pipenv.patched.pip._vendor import cachecontrol, msgpack, requests, urllib3
    from pipenv.patched.pip._vendor.cachecontrol import serialize

    assert issubclass(cachecontrol.CacheControlAdapter, requests.adapters.HTTPAdapter)
    assert serialize.msgpack is msgpack
    assert serialize.HTTPResponse is urllib3.HTTPResponse


def test_pip_certifi_uses_bundled_ca_file():
    from pipenv.patched.pip._vendor import certifi

    assert Path(certifi.where()) == Path(certifi.__file__).with_name("cacert.pem")


def test_pip_pygments_loads_bundled_python_lexer():
    from pipenv.patched.pip._vendor.pygments.lexers import get_lexer_by_name
    from pipenv.patched.pip._vendor.pygments.lexers.python import PythonLexer

    assert isinstance(get_lexer_by_name("python"), PythonLexer)
