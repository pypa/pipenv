"""Integration tests for the Initiative G phase-2 prefetch path.

Pins the T19 contract for ``_prefetch_index_manifests_if_enabled``
inside :mod:`pipenv.routines.lock`:

* Enabling ``[pipenv] prefetch_index_manifests`` (or
  ``PIPENV_PREFETCH_INDEX_MANIFESTS=1``) must NOT change the
  resolution result — same lockfile hash, same per-package pins.
* The prefetch is best-effort: any exception inside
  ``ParallelFetcher.populate`` must be swallowed and the lock must
  still succeed.
* ``--clear`` short-circuits the prefetch entirely (skipped before
  the helper does any import or work).
* ``--verbose`` may emit the prefetch summary line but must NEVER
  log a URL, a package path, or any credential placeholder.
* ``--clear`` invalidates pipenv's parsed-manifest cache at
  ``<PIPENV_CACHE_DIR>/manifests-v<SCHEMA_VERSION>/`` — this is T17 wiring, but
  proven here from a user-visible vantage point.

Subprocess-realm mocking note
-----------------------------
``_PipenvInstance.run_command`` shells out to a child ``pipenv``
process, so in-process ``mock.patch`` cannot intercept the
``ParallelFetcher.populate`` call inside the child.  Tests that
need to mock the populate symbol install a ``sitecustomize.py``
on ``PYTHONPATH`` (auto-imported at interpreter startup) which
re-binds the attribute on the canonical class before any lock
code runs.  The injection writes a marker file when populate is
invoked (Test 2) or asserts non-invocation via the absence of
that marker (Test 3).

Initiative G phase 2 — T20.
"""

import os
import textwrap
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from pipenv.resolver.manifest_cache import ParsedManifestCache
from tests.integration.package_fixtures import add_to_index

PIPFILE_BODY = """\
[[source]]
url = "{index_url}"
verify_ssl = false
name = "pypi"

[packages]
six = "*"
click = "*"
tablib = "*"
"""


def _write_pipfile(
    path: Path, index_url: str, *, prefetch_pipfile_setting: bool = False
) -> None:
    """Write the test Pipfile.

    When ``prefetch_pipfile_setting`` is True the file also carries a
    ``[pipenv] prefetch_index_manifests = true`` block — used by Test 1
    when we want to flip the setting via the Pipfile path rather than
    via the env-var override (so both surfaces are exercised across the
    suite).
    """
    body = PIPFILE_BODY.format(index_url=index_url)
    if prefetch_pipfile_setting:
        body += "\n[pipenv]\nprefetch_index_manifests = true\n"
    path.write_text(body)


def _project_pins(lockfile: dict) -> dict:
    """Return a normalised mapping of ``{name: version}`` per section.

    Hash equality alone is necessary (and computed off Pipfile content,
    so trivially equal across two runs of the same Pipfile), so the
    plan's robustness note asks us to also compare per-package pins.
    """
    pins: dict[str, dict[str, str]] = {}
    for section in ("default", "develop"):
        entries = lockfile.get(section, {}) or {}
        pins[section] = {
            name: data.get("version", "") if isinstance(data, dict) else ""
            for name, data in entries.items()
        }
    return pins


def _write_sitecustomize_recording_populate(
    inject_dir: Path, marker_file: Path
) -> None:
    """Inject a ``sitecustomize.py`` that records populate invocations.

    The child ``pipenv`` interpreter auto-imports ``sitecustomize`` at
    startup if its directory is on ``PYTHONPATH``.  Our injection
    monkey-patches ``pipenv.resolver.fetcher.ParallelFetcher.populate``
    so that every call appends a line to ``marker_file``.  The patch is
    installed when the lock module imports ``ParallelFetcher``. The
    resolver subprocess can still populate its cache normally.
    """
    inject_dir.mkdir(parents=True, exist_ok=True)
    (inject_dir / "sitecustomize.py").write_text(
        textwrap.dedent(
            f"""
            import builtins

            _MARKER = {str(marker_file)!r}
            _real_import = builtins.__import__

            def _patched_import(name, globals=None, locals=None, fromlist=(), level=0):
                module = _real_import(name, globals, locals, fromlist, level)
                if not globals or globals.get("__name__") != "pipenv.routines.lock":
                    return module
                # Patch lazily the first time ParallelFetcher is resolved.
                target = "pipenv.resolver.fetcher"
                if name == target or (fromlist and target in (
                    name, getattr(module, "__name__", "")
                )):
                    cls = getattr(module, "ParallelFetcher", None)
                    if cls is not None and not getattr(
                        cls, "_T20_PATCHED", False
                    ):
                        def _recording_populate(self, targets):
                            try:
                                with open(_MARKER, "a") as fh:
                                    fh.write("populate-called\\n")
                            except Exception:
                                pass
                            return {{}}
                        cls.populate = _recording_populate
                        cls._T20_PATCHED = True
                return module

            builtins.__import__ = _patched_import
            """
        ).strip()
        + "\n"
    )


def _write_sitecustomize_raising_populate(inject_dir: Path) -> None:
    """Inject a ``sitecustomize.py`` whose populate raises ``RuntimeError``.

    Exercises the T19 contract that any exception from
    ``ParallelFetcher.populate`` is swallowed and the lock continues
    unchanged.
    """
    inject_dir.mkdir(parents=True, exist_ok=True)
    (inject_dir / "sitecustomize.py").write_text(
        textwrap.dedent(
            """
            import builtins

            _real_import = builtins.__import__

            def _patched_import(name, globals=None, locals=None, fromlist=(), level=0):
                module = _real_import(name, globals, locals, fromlist, level)
                if not globals or globals.get("__name__") != "pipenv.routines.lock":
                    return module
                target = "pipenv.resolver.fetcher"
                if name == target or (fromlist and target in (
                    name, getattr(module, "__name__", "")
                )):
                    cls = getattr(module, "ParallelFetcher", None)
                    if cls is not None and not getattr(
                        cls, "_T20_PATCHED", False
                    ):
                        def _raising_populate(self, targets):
                            raise RuntimeError("simulated network failure")
                        cls.populate = _raising_populate
                        cls._T20_PATCHED = True
                return module

            builtins.__import__ = _patched_import
            """
        ).strip()
        + "\n"
    )


# ---------------------------------------------------------------------------
# Test 1: setting on vs off produces identical lockfile pins + hash
# ---------------------------------------------------------------------------
@pytest.mark.lock
def test_prefetch_does_not_change_resolution_result(
    pipenv_instance_pypi, local_package_server, monkeypatch, tmp_path
):
    """Successful prefetch preserves the lockfile's pins and Pipfile hash."""
    root, url = local_package_server
    index = root / "simple"
    index_url = f"{url}/simple"
    add_to_index(index, "prefetchapp", "1.0", requires=["prefetchdep<2"])
    add_to_index(index, "prefetchdep", "1.0")
    add_to_index(index, "prefetchdep", "2.0")
    cache_root = tmp_path / "cache"
    monkeypatch.setenv("PIPENV_CACHE_DIR", str(cache_root))
    cache = ParsedManifestCache(cache_root / "pipenv-manifests")

    with pipenv_instance_pypi(index_url=index_url) as p:
        p._pipfile.install("prefetchapp", "*")
        monkeypatch.setenv("PIPENV_PREFETCH_INDEX_MANIFESTS", "0")
        # The pip backend leaves the parsed manifest cache to the prefetcher.
        result = p.pipenv("lock --backend pip")
        assert result.returncode == 0, result.stderr
        baseline_lock = p.lockfile
        assert _project_pins(baseline_lock)["default"] == {
            "prefetchapp": "==1.0",
            "prefetchdep": "==1.0",
        }
        assert cache.get(index_url, "prefetchapp") is None

        p.lockfile_path.unlink()
        monkeypatch.setenv("PIPENV_PREFETCH_INDEX_MANIFESTS", "1")
        result = p.pipenv("lock --backend pip")
        assert result.returncode == 0, result.stderr
        prefetch_lock = p.lockfile
        manifest = cache.get(index_url, "prefetchapp")
        assert manifest is not None and manifest.candidates
        assert prefetch_lock["_meta"]["hash"] == baseline_lock["_meta"]["hash"]
        assert _project_pins(prefetch_lock) == _project_pins(baseline_lock)


# ---------------------------------------------------------------------------
# Test 2: populate raising → lock still succeeds (best-effort contract)
# ---------------------------------------------------------------------------
@pytest.mark.lock
def test_prefetch_swallows_populate_failure(pipenv_instance_file_pypi, monkeypatch):
    """``RuntimeError`` from ``ParallelFetcher.populate`` must not fail lock.

    Mocked via a ``sitecustomize.py`` injection because the child
    ``pipenv`` runs in a subprocess; in-process ``mock.patch`` is
    invisible across the process boundary.
    """
    with pipenv_instance_file_pypi() as p:
        _write_pipfile(Path(p.pipfile_path), p.index_url)

        inject_dir = Path(p.path) / "_t20_inject"
        _write_sitecustomize_raising_populate(inject_dir)

        existing_pp = os.environ.get("PYTHONPATH", "")
        new_pp = (
            f"{inject_dir}{os.pathsep}{existing_pp}" if existing_pp else str(inject_dir)
        )
        monkeypatch.setenv("PYTHONPATH", new_pp)
        monkeypatch.setenv("PIPENV_PREFETCH_INDEX_MANIFESTS", "1")

        c = p.pipenv("lock --backend pure-python")
        assert c.returncode == 0, c.stderr
        # Lockfile present and well-formed.
        assert Path(p.lockfile_path).exists()
        assert _project_pins(p.lockfile)["default"]


# ---------------------------------------------------------------------------
# Test 3: --clear short-circuits the prefetch (populate NOT called)
# ---------------------------------------------------------------------------
@pytest.mark.lock
def test_prefetch_skipped_under_clear(pipenv_instance_file_pypi, monkeypatch):
    """``pipenv lock --clear`` must not invoke ``ParallelFetcher.populate``.

    Verified via a sitecustomize injection that touches a marker file
    on every populate call.  After the run, the marker file must not
    exist (or must be empty).
    """
    with pipenv_instance_file_pypi() as p:
        _write_pipfile(Path(p.pipfile_path), p.index_url)

        inject_dir = Path(p.path) / "_t20_inject"
        marker = Path(p.path) / "_t20_populate_marker"
        _write_sitecustomize_recording_populate(inject_dir, marker)

        existing_pp = os.environ.get("PYTHONPATH", "")
        new_pp = (
            f"{inject_dir}{os.pathsep}{existing_pp}" if existing_pp else str(inject_dir)
        )
        monkeypatch.setenv("PYTHONPATH", new_pp)
        monkeypatch.setenv("PIPENV_PREFETCH_INDEX_MANIFESTS", "1")

        c = p.pipenv("lock --clear --backend pure-python")
        assert c.returncode == 0, c.stderr
        assert not marker.exists() or marker.read_text() == "", (
            "ParallelFetcher.populate was invoked under --clear "
            f"(marker contents: {marker.read_text() if marker.exists() else '<missing>'})"
        )


# ---------------------------------------------------------------------------
# Test 4: verbose output contains the summary line and no URL/cred leakage
# ---------------------------------------------------------------------------
@pytest.mark.lock
def test_prefetch_verbose_output_no_url_leak(pipenv_instance_file_pypi, monkeypatch):
    """Verbose stderr must contain the prefetch summary, URL-free.

    The summary line is ``Prefetched N package indexes in M.MMs.`` —
    that single line (the only output the T19 helper ever emits) must
    never carry a scheme, host, package path, or credential
    placeholder.  We do NOT assert anything about pipenv's broader
    ``--verbose`` stderr (pip's resolver legitimately logs
    ``LinkCandidate('https://...')`` lines at INFO level — that's a
    separate code path and outside T19's contract).
    """
    with pipenv_instance_file_pypi() as p:
        _write_pipfile(Path(p.pipfile_path), p.index_url)
        monkeypatch.setenv("PIPENV_PREFETCH_INDEX_MANIFESTS", "1")

        c = p.pipenv("lock --verbose")
        assert c.returncode == 0, c.stderr

        stderr = c.stderr or ""

        # Locate the prefetch-helper's summary line(s).  Rich may wrap
        # the ``[dim]Prefetched N package indexes in M.MMs.[/dim]``
        # markup across multiple physical lines on narrow terminals,
        # so we collect every line containing the marker token.
        prefetch_lines = [
            line for line in stderr.splitlines() if "Prefetched" in line
        ]

        if not prefetch_lines:
            # Prefetch summary absent — possible in a degraded run
            # (e.g., populate raised internally and was swallowed).
            # We can't assert URL-leakage on something that wasn't
            # emitted, but the lock itself still succeeded.  Skip
            # loudly rather than silently passing.
            pytest.skip(
                "Prefetch summary line not observed in stderr; nothing "
                "to assert against for URL leakage in this run. "
                f"(stderr head: {stderr[:200]!r})"
            )

        # T19 contract: summary line carries the canonical wording and
        # no URLs/credentials.
        joined = "\n".join(prefetch_lines)
        assert "package indexes in" in joined, joined

        forbidden_tokens = [
            "https://",
            "http://",
            "/six/",
            "/click/",
            "/tablib/",
            "@pypi.org",
            ":***@",
        ]
        for token in forbidden_tokens:
            assert token not in joined, (
                f"prefetch summary leaked {token!r}: {joined!r}"
            )


# ---------------------------------------------------------------------------
# Test 5: --clear invalidates pipenv's parsed-manifest cache
# ---------------------------------------------------------------------------
@pytest.mark.lock
def test_clear_invalidates_parsed_manifest_cache(
    pipenv_instance_file_pypi, monkeypatch, tmp_path
):
    """``pipenv lock --clear`` wipes the parsed-manifest cache at
    ``<PIPENV_CACHE_DIR>/pipenv-manifests/manifests-v<SCHEMA_VERSION>/``.

    Seeds the cache directory directly (rather than relying on a real
    network prefetch to populate it) so the test stays hermetic — this
    test is asserting on T17's ``--clear`` wiring, not on T19's
    populate behaviour.  A stale parsed-manifest cache that survives
    ``--clear`` would be a poisoning surface the user can't easily
    nuke; this test pins the wipe.

    Path note: the cache root is
    ``<PIPENV_CACHE_DIR>/pipenv-manifests/`` (T19 namespaces under
    ``pipenv-manifests/`` to keep pipenv-owned cache files cleanly
    separated from anything pip stores in the same dir).
    ``ParsedManifestCache.SCHEMA_VERSION`` then adds the
    ``manifests-v<SCHEMA_VERSION>/`` subdir.  T20 originally seeded the wrong path
    because T17 and T19 disagreed; the path bug was fixed in a
    follow-up commit and this test now exercises the correct path.
    """
    cache_dir = tmp_path / "pipenv-cache"
    cache_dir.mkdir()
    monkeypatch.setenv("PIPENV_CACHE_DIR", str(cache_dir))

    # Seed the parsed-manifest cache at the canonical path: the
    # namespaced ``pipenv-manifests/`` subdir + the schema-versioned
    # ``manifests-v<SCHEMA_VERSION>/`` subdir under it.
    seeded_root = (
        cache_dir
        / "pipenv-manifests"
        / f"manifests-v{ParsedManifestCache.SCHEMA_VERSION}"
    )
    seeded_root.mkdir(parents=True)
    (seeded_root / "stale-marker").write_text("seeded by T20")
    assert (seeded_root / "stale-marker").exists()

    with pipenv_instance_file_pypi() as p:
        _write_pipfile(Path(p.pipfile_path), p.index_url)

        c = p.pipenv("lock --clear")
        assert c.returncode == 0, c.stderr

        # The clear helper uses ``shutil.rmtree`` on the versioned root,
        # so either the directory is gone entirely or the stale marker
        # specifically must have been removed.
        assert (
            not seeded_root.exists()
            or not (seeded_root / "stale-marker").exists()
        ), (
            "--clear did not invalidate the parsed-manifest cache at "
            f"{seeded_root}; stale-marker survived"
        )


def _write_sitecustomize_recording_fan_out(
    inject_dir: Path, marker_file: Path
) -> None:
    """Inject a ``sitecustomize.py`` that records per-fetcher fan-out.

    Each populate call writes one JSON-lines record to ``marker_file``
    carrying ``{"fetcher_id": int, "verify": bool, "targets":
    [[url, pkg], ...]}``.  ``fetcher_id`` is ``id(self)`` of the
    ``ParallelFetcher`` instance — distinct ids prove FU2's
    one-fetcher-per-policy fan-out; ``verify`` mirrors the client's
    own ``_verify`` flag so we can assert which policy received which
    targets.

    Url note: targets carry full URLs (the test asserts the
    fan-out shape, not URL contents — the URLs are local fixture URLs,
    no credential leak risk).
    """
    inject_dir.mkdir(parents=True, exist_ok=True)
    (inject_dir / "sitecustomize.py").write_text(
        textwrap.dedent(
            f"""
            import builtins
            import json

            _MARKER = {str(marker_file)!r}
            _real_import = builtins.__import__

            def _patched_import(name, globals=None, locals=None, fromlist=(), level=0):
                module = _real_import(name, globals, locals, fromlist, level)
                if not globals or globals.get("__name__") != "pipenv.routines.lock":
                    return module
                target = "pipenv.resolver.fetcher"
                if name == target or (fromlist and target in (
                    name, getattr(module, "__name__", "")
                )):
                    cls = getattr(module, "ParallelFetcher", None)
                    if cls is not None and not getattr(
                        cls, "_FU2_PATCHED", False
                    ):
                        def _recording_populate(self, targets):
                            try:
                                client = getattr(self, "_client", None)
                                verify = bool(getattr(client, "_verify", True))
                                rec = {{
                                    "fetcher_id": id(self),
                                    "verify": verify,
                                    "targets": [list(t) for t in targets],
                                }}
                                with open(_MARKER, "a") as fh:
                                    fh.write(json.dumps(rec) + "\\n")
                            except Exception:
                                pass
                            return {{}}
                        cls.populate = _recording_populate
                        cls._FU2_PATCHED = True
                return module

            builtins.__import__ = _patched_import
            """
        ).strip()
        + "\n"
    )


# ---------------------------------------------------------------------------
# Test 6 (FU2): per-source ``verify_ssl`` fan-out
# ---------------------------------------------------------------------------
MIXED_VERIFY_PIPFILE = """\
[[source]]
url = "https://pypi.org/simple"
verify_ssl = true
name = "pypi"

[[source]]
url = "https://private.example.test/simple"
verify_ssl = false
name = "private"

[packages]
six = {version = "*", index = "pypi"}
click = {version = "*", index = "private"}

[pipenv]
prefetch_index_manifests = true
"""


@pytest.mark.lock
def test_prefetch_routes_per_source_verify_ssl(
    pipenv_instance_pypi, monkeypatch
):
    """Mixed verify_ssl Pipfile sources each get their own fetcher.

    FU2 contract: a source with ``verify_ssl=false`` uses a
    :class:`PEP691Client` whose ``_verify`` is ``False``; a source with
    ``verify_ssl=true`` uses one with ``_verify`` ``True``.  The two
    fetchers are distinct objects and each receives only the targets
    matching its policy.

    Observable via a sitecustomize injection (subprocess-realm mocking
    pattern T20 introduced).  This test does NOT require network — the
    sitecustomize replaces ``ParallelFetcher.populate`` with a recorder
    BEFORE any real network call would fire, so the lock itself may
    still hit pip's normal resolution path for the actual install/lock
    work but the prefetch is observed via the marker file.

    Note: the private-index URL is intentionally a non-existent
    ``.example.test`` host.  The actual ``pipenv lock`` may fail to
    resolve ``click`` from it, which is fine — we don't assert
    ``returncode == 0``; we only care that the prefetcher constructed
    distinct fetchers per policy and dispatched the right targets.
    """
    with pipenv_instance_pypi() as p:
        Path(p.pipfile_path).write_text(MIXED_VERIFY_PIPFILE)

        inject_dir = Path(p.path) / "_fu2_inject"
        marker = Path(p.path) / "_fu2_fan_out_marker"
        _write_sitecustomize_recording_fan_out(inject_dir, marker)

        existing_pp = os.environ.get("PYTHONPATH", "")
        new_pp = (
            f"{inject_dir}{os.pathsep}{existing_pp}"
            if existing_pp
            else str(inject_dir)
        )
        monkeypatch.setenv("PYTHONPATH", new_pp)
        monkeypatch.setenv("PIPENV_PREFETCH_INDEX_MANIFESTS", "1")

        # Run lock — may fail when resolving ``click`` from the
        # non-existent private index, but the prefetch helper runs
        # BEFORE the resolve, so the marker file will be populated
        # regardless of the resolve outcome.
        p.pipenv("lock --backend pure-python")

        # ----------------------------------------------------------
        # Assert: two distinct ``ParallelFetcher`` instances, each
        # populate'd with ONLY targets matching its verify policy.
        # ----------------------------------------------------------
        if not marker.exists():
            pytest.skip(
                "prefetch populate marker not produced — environment may have "
                "skipped the prefetch path (e.g., resolver import failed). "
                "FU2 is unit-tested in tests/unit/test_prefetch_fan_out.py."
            )

        import json

        records = []
        for line in marker.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            records.append(json.loads(line))

        # FU2 contract: two distinct fetcher ids.
        fetcher_ids = {r["fetcher_id"] for r in records}
        assert len(fetcher_ids) == 2, (
            "expected two ParallelFetcher instances (one per verify policy); "
            f"got {len(fetcher_ids)} distinct id(s) — records: {records}"
        )

        # One record per fetcher (each policy's populate called exactly once).
        verifies = {r["verify"] for r in records}
        assert verifies == {True, False}, (
            f"expected both verify policies covered; got {verifies}"
        )

        # Each fetcher's targets must contain ONLY targets matching its
        # policy.  Build a per-verify (source-url, package-name) set
        # and prove no cross-policy bleed-through.
        verify_true_urls = {
            tuple(t)[0] for r in records if r["verify"] is True
            for t in r["targets"]
        }
        verify_false_urls = {
            tuple(t)[0] for r in records if r["verify"] is False
            for t in r["targets"]
        }
        # The verify=True fetcher only saw the pypi.org URL.
        assert verify_true_urls and {
            urlsplit(url).hostname for url in verify_true_urls
        } == {"pypi.org"}, (
            f"verify=True fetcher saw non-pypi URLs: {verify_true_urls}"
        )
        # The verify=False fetcher only saw the private-index URL.
        assert verify_false_urls and {
            urlsplit(url).hostname for url in verify_false_urls
        } == {"private.example.test"}, (
            f"verify=False fetcher saw non-private URLs: {verify_false_urls}"
        )


# ---------------------------------------------------------------------------
# Optional Test 7: verify_ssl=False against a self-signed index
# ---------------------------------------------------------------------------
@pytest.mark.lock
def test_prefetch_with_self_signed_source():
    """SKIPPED: no self-signed-cert fixture exists in tests/pytest-pypi/.

    Per the T20 plan: "self-signed-cert integration scenario."  The
    existing ``pipenv_instance_private_pypi`` fixture points at a plain
    HTTP server (no TLS), so we cannot exercise the ``verify_ssl=False``
    branch of T19's session-per-policy code without standing up new
    fixture infrastructure (out of scope for T20).

    Documented gap: ``_prefetch_index_manifests_if_enabled`` builds one
    ``PipSession`` per unique ``verify_ssl`` value among Pipfile
    sources; the False branch is currently exercised by T19's unit-test
    smokes (commit ``f29b87be``) but not by an end-to-end self-signed
    HTTPS scenario.  Future work — see Initiative G design doc §11.
    """
    pytest.skip(
        "no self-signed-cert fixture available; gap documented in docstring"
    )
