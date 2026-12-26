import json

import pytest

from pipenv.utils.dependencies import expansive_install_req_from_line
from pipenv.utils.resolver import Resolver


@pytest.mark.parametrize("ref", ["release", None])
def test_skipped_vcs_checkout_failure_keeps_serializable_ref(monkeypatch, ref):
    def unavailable(*args, **kwargs):
        raise OSError("repository unavailable")

    monkeypatch.setattr("pipenv.utils.dependencies.get_vcs_backend", unavailable)
    url = "https://example.invalid/pkg.git"
    spec = {"git": url, "markers": "python_version < '2'"}
    if ref:
        spec["ref"] = ref
    target = f"git+{url}@{ref}" if ref else f"git+{url}"
    req, _ = expansive_install_req_from_line(f"{target} ; {spec['markers']}")
    assert req.link.url == target
    resolver = Resolver(set(), None, None, [])
    _, entry = resolver.clean_skipped_result("pkg", req, spec)
    assert json.loads(json.dumps(entry)).get("ref") == ref
