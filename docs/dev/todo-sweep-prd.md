# Pipenv TODO/FIXME Sweep Mini-PRD

| Field   | Value                                     |
| ------- | ----------------------------------------- |
| Status  | Draft                                     |
| Owners  | @matteius (+ TBD second maintainer)       |
| Created | 2026-12-14                                |
| Scope   | `pipenv/`, `tests/`, `tasks/`, `Makefile`, `docs/` — excludes `pipenv/vendor/`, `pipenv/patched/`, `tests/test_artifacts/`, `tests/fixtures/`, `tests/pypi/` (all vendored/fixture code) |

## 1. Background

A marker sweep (`grep -rniE 'todo|fixme|xxx|hack'`) over the in-scope tree
yields ~30 real hits — the rest are vendored fixtures, `.venv`, `.mypy_cache`,
or false positives (e.g. `shell.py`'s `__token__:glpat-xxx` token-format
example, `get-pipenv.py` base85 payload). The hits fall into three buckets:

1. **Actionable**: legacy naming debt, one leaky env-var hack, unexplained
   "hack" workarounds, and two deliberately deferred refactor TODOs.
2. **Deferred by sign-off**: markers tagged `TODO(pylock)`, `TODO(swarm)`,
   `TODO(T_F.8)` that are greppable by design and bound to specific, dated
   initiatives. These are tracked work, not noise — they must not be
   "cleaned up" by deleting the tags.
3. **False positives / informational**: doc references and format examples.

This mini-PRD scopes the sweep so actionable items get fixed, deferred items
stay traceable, and new unexplained markers stop accumulating.

## 2. Goals

- Zero un-annotated actionable TODOs/FIXMEs/HACKs in the in-scope tree.
- Every remaining marker carries an owner tag or an initiative reference.
- No behaviour change without a test to pin it.
- No scope creep into vendored/patched code or the pylock format redesign.

## 3. Non-Goals

- The 2027 pylock.toml format-detection redesign (`TODO(pylock)`, 11 tags).
- The pylock `[tool.pipenv] resolver = ...` field (`TODO(T_F.8)`).
- Migrating `routines/update.py::upgrade` to `RoutineContext`
  (`TODO(swarm)`) and the `BatchInstall` bundle in `routines/install.py`.
- Rewriting the marker-specifier machinery beyond the named refactors.
- Any change to `pipenv/vendor/` or `pipenv/patched/`.

## 4. Constraint

`tests/unit` must stay green (currently 2266 passed / 12 Windows-only skips).
Integration tests may be run opportunistically but are not a gate for the
rename-only workstream.

## 5. Inventory (as of 2026-12-14)

### 5.1 Actionable — Wave 1 (rename / mechanical)

| # | File:line | Marker | Issue |
|---|-----------|--------|-------|
| 1 | `pipenv/utils/markers.py:163` | `# TODO: Rename this` | `_group_by_op()` — name says nothing; it groups parsed specifier tuples by (operator, multi-version) |
| 2 | `pipenv/utils/markers.py:174` | `# TODO: rename this` | `normalize_specifier_set()` — leaky name; actually expands wildcards + normalizes |
| 3 | `pipenv/utils/markers.py:228` | `# TODO: Check if this is used by anything public otherwise make it private` | `get_sorted_version_string()` — public name, used only by `cleanup_pyspecs` |
| 4 | `pipenv/utils/markers.py:239-240` | `# TODO: Rename … # TODO: Add a deprecation decorator` | `cleanup_pyspecs()` — name lies (does min/max selection); possibly re-exported by downstream libraries |
| 5 | `pipenv/utils/markers.py:495` | `# TODO: Refactor this (reduce complexity)` | `parse_marker_dict()` — recursive, mutates accumulators, ~100 lines |

### 5.2 Actionable — Wave 2 (hacks with real risk)

| # | File:line | Marker | Issue |
|---|-----------|--------|-------|
| 6 | `pipenv/utils/dependencies.py:128` | `HackedPythonVersion` | Sets `PIP_PYTHON_PATH` on enter; `__exit__` does **not** restore/unset the var — leaks into subsequent resolver calls. Callers: `pipenv/utils/resolver.py:59,2180,2201`. The "hack" is load-bearing (tells patched pip which interpreter to resolve for), so the fix is containment, not deletion |
| 7 | `pipenv/environments.py:11` | `# HACK: avoid resolver.py uses the wrong byte code files` | Module-level `os.environ["PYTHONDONTWRITEBYTECODE"] = "1"` at import time — side effect on import; deserves a comment explaining the failure mode or a scoped set/restore |
| 8 | `pipenv/environments.py:91` | `# HACK: Prevent invalid shebangs` | `os.environ.pop("__PYVENV_LAUNCHER__")` at import; document the failure mode (bpo-22490) |
| 9 | `pipenv/environments.py:322` | `# Hack because PIPENV_SHELL is actually something else` | `PIPENV_SHELL` vs `PIPENV_SHELL_EXPLICIT` naming confusion; rename internal var or document, don't change user-facing env var |
| 10 | `pipenv/utils/pipfile.py:382` | `# HACK: prepend section` | String-surgery on TOML source to inject a default `[[source]]`; fragile across leading-newline inputs. Replace with tomlkit AST insertion if possible, else add a regression test pinning the current behaviour |
| 11 | `pipenv/shells.py:210` | `# FIXME: prompt not necessarily correct` | `fork()` builds the prompt from the venv dirname instead of reading the activation script; at minimum read the prompt from the activation script or `pyvenv.cfg`, or document the limitation and close the FIXME |
| 12 | `pipenv/project.py:198` | `# Hack to skip this during pipenv run, or -r` | `os.chdir(project_directory)` guarded by `"run" not in sys.argv` — argv-sniffing; fragile. Pass the call-site intent explicitly or move the chdir to the command that needs it |
| 13 | `tests/integration/test_pipenv.py:3` | `XXX: reduce tests in this file` | Junk-drawer test module; either triage into topical modules or file a tracking issue and delete the banner |
| 14 | `tasks/vendoring/__init__.py:467` | `# TODO: Fix this whenever it gets sorted out (pypa/pip#5739)` | Upstream-blocked; convert to a short comment citing the upstream issue with a recheck date, or remove if pip#5739 landed |

### 5.3 Deferred by sign-off — keep, but govern (no code change)

| Marker | Location | Gated on |
|--------|----------|----------|
| `TODO(pylock)` ×8 | `pipenv/utils/lockfile.py` (13, 78, 97, 119, 153, 197, 227, 334), `pipenv/project.py:347,443`, doc reference `pipenv/utils/settings.py:194` | PEP 751 / 2027 pylock format-detection redesign (T_D.1 §8.1) |
| `TODO(T_F.8)` | `pipenv/utils/pylock.py:257` | uv-backend follow-up; `[tool.pipenv] resolver =` in pylock.toml |
| `TODO(swarm)` | `pipenv/routines/install.py:979`, `pipenv/routines/update.py:715` | Follow-up migration of `upgrade`/`BatchInstall` to `RoutineContext` |

Action for this bucket: one-line doc pointer in `docs/dev/` (or the existing
modernization plan) listing each tag and its gating initiative, so a grep
for the tag lands on the plan, not on a guess. Do **not** delete or renumber.

### 5.4 False positives (no action; optionally silence)

- `pipenv/utils/shell.py:305` — `${TOKEN}` example, not a marker.
- `get-pipenv.py` base85 payload, `Makefile` temp dirs, docs templates — not markers.
- `docs/_build/` — generated; should be git-ignored (separate hygiene item, out of scope).

## 6. Workstreams

**WS1 — Rename pass (items 1–4).** Pure renames + re-export aliases for
one release if external callers exist; keep `cleanup_pyspecs` import path
valid (module is imported by name elsewhere). Deprecate before removing.
One PR.

**WS2 — `parse_marker_dict` refactor (item 5).** Split into: (a)
`_partition_sides(marker_dict)` — normalize each side to specsets +
marker strings; (b) `_merge_side_specs()` — AND/OR reduction; (c)
`parse_marker_dict()` — thin orchestrator. Behaviour pinned by the
marker unit tests **before** the move; add property-style tests for
OR/AND precedence first.

**WS3 — `HackedPythonVersion` containment (item 6).** Make `__exit__`
restore the previous `PIP_PYTHON_PATH` (or unset it); convert to a
`@contextlib.contextmanager` with the same name to keep call sites; add a
unit test asserting env restoration. Audit the two `resolver.py` call
sites for reliance on the leak.

**WS4 — Hack documentation / containment (items 7–12).** Docstrings at the
site explaining the failure mode, plus the cheapest correct fix each one
supports (e.g., regression test for the TOML-prepend case; prompt sourced
from venv config where available; `chdir` decision passed explicitly
instead of `sys.argv` sniffing). Each is its own PR if behaviour changes.

**WS5 — Deferred-tag governance (§5.3).** Add the inventory table to
`docs/dev/modernization-plan.md` (or a new `docs/dev/marker-tags.md`) and
a pre-commit `pygrep` rule rejecting **new** `TODO(`/`FIXME`/`HACK`
without a `(owner)` or `(initiative)` tag. Prevents regressions without
touching the deferred set.

**WS6 — Junk-drawer triage (items 13–14).** Split or delete
`tests/integration/test_pipenv.py` banner; close out the pip#5739 TODO.

## 7. Acceptance criteria

- `grep -rniE 'todo|fixme|hack' pipenv/ tests/ tasks/ | grep -vE 'pylock|swarm|T_F\.8|test_artifacts|fixtures'` returns zero hits (or only items listed in §5.4 in doc comments).
- `pytest tests/unit` green; `pytest tests/unit/test_markers.py` (or equivalent) green before and after WS2.
- `HackedPythonVersion.__exit__` leaves `os.environ["PIP_PYTHON_PATH"]` exactly as it was on entry (unit-tested).
- New pre-commit gate for untagged markers lands with WS5 and passes on `main`.
- No `pylock`/`swarm`/`T_F.8` tags removed or renamed.
- CHANGELOG entry per shipped wave (towncrier `process` or `trivial` fragment).

## 8. Risks

- **Renaming public helpers (items 2–4)** may break downstream consumers
  that import `pipenv.utils.markers`. Mitigation: keep deprecated aliases
  for one release cycle; note in release notes.
- **`parse_marker_dict` rewrite** may subtly change specifier reduction
  results. Mitigation: characterization tests from the current
  implementation first; no logic change in the same PR as the move.
- **`HackedPythonVersion` env restoration** could change behaviour of code
  that accidentally relied on the leaked variable. Mitigation: grep for
  `PIP_PYTHON_PATH` reads outside the resolver before changing; the var is
  consumed only by patched pip internals.
- **TOML-prepend rewrite** risks corrupting hand-edited Pipfiles.
  Mitigation: snapshot tests against real-world Pipfiles.

## 9. Out of scope / explicit non-goals restated

- No edits under `pipenv/vendor/`, `pipenv/patched/`, `tests/test_artifacts/`, `tests/fixtures/`.
- No changes to the pylock format or the interpreter-override mechanism semantics beyond env restoration.
- No upgrade of lint tooling versions (tracked separately: `make lint` is
  currently broken under ruff ≥ 0.15 — `ruff .` is not a valid subcommand;
  pre-commit pins ruff v0.9.3 and excludes `tests/`).

## 10. Suggested order

WS1 → WS3 → WS4 → WS5 → WS2 → WS6. WS2 is the riskiest and benefits from
WS5's guardrails being in place first; WS1/WS3/WS4 are small and land fast.
