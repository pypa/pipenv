# Plan: TODO/FIXME Sweep — pipenv (non-vendor)

**Generated**: 2026-12-14
**Source PRD**: `docs/dev/todo-sweep-prd.md` (read it before starting any task)
**Branching**: one small PR per task (or tight task group); `main` is the merge target. Every PR independently revertible.
**Wave fragments**: every task PR ships its own `news/` towncrier fragment (`trivial` or `process`). Do not defer all changelog credit to T11.

## Overview

Sweep every TODO/FIXME/HACK/XXX in the in-scope tree to zero untagged
markers, per the PRD. Wave 1 lands independent cleanups. Wave 2 lands the
marker-governance gate (WS5) **before** the riskiest refactor, per PRD §10.
Wave 3 lands the `parse_marker_dict` refactor with the gate in place.
Wave 4 verifies acceptance.

## Prerequisites

- Clean-ish tree on `main`; `python -m pytest tests/unit -o addopts=''` must pass before starting (baseline: 2266 passed, 12 Windows-only skips).
- `ruff` and `pre-commit` available; each PR must pass `pre-commit run --all-files`.
- No external dependencies involved — internal refactor only; no Context7 / network docs needed.
- Out of scope (do NOT touch): `pipenv/vendor/`, `pipenv/patched/`, `tests/test_artifacts/`, `tests/fixtures/`, `tests/pypi/`, `*.patch` files. Do NOT act on `TODO(pylock)`, `TODO(T_F.8)`, `TODO(swarm)` tags — deferred-by-sign-off, not cleanup targets (PRD §5.3).

## Decisions baked in

1. All WS1–WS6 in scope (user decision).
2. Small sequential PRs, not one big PR (user decision).
3. **Hard renames, no aliases** (user decision, overrides PRD §6 WS1 / §8 guidance on one-release aliases — flag this in each rename PR's release notes and news fragment; do not cite "PRD §7" as authority).
4. Governance gate (WS5) lands **before** WS2 (`parse_marker_dict` refactor), per PRD §10.

## Key inventory references (verified against the tree)

- markers.py: `_group_by_op` (L163), `normalize_specifier_set` (L174),
  `get_sorted_version_string` (L228), `cleanup_pyspecs` (L239–240),
  `parse_marker_dict` (L495). Internal call sites only (L210, 243, 263–276,
  427, 479, 513, 520, 553, 582, 614). Tests import only
  `PipenvMarkers`, `marker_from_specifier`, `merge_markers`,
  `normalize_marker_str` — unaffected by renames. No references anywhere
  else in-repo.
- `HackedPythonVersion`: `pipenv/utils/dependencies.py:128`; call sites
  `pipenv/utils/resolver.py:59, 2180, 2201`. `__exit__` does not restore
  `PIP_PYTHON_PATH`. Sibling writers that do NOT restore:
  `pipenv/utils/project.py:99, 186` — install-time process config by
  design; leave alone, document in PR. No readers of `PIP_PYTHON_PATH`
  exist outside patched pip internals.
- `Project(chdir=True)` default at `pipenv/project.py:153`; the argv sniff
  is at `pipenv/project.py:199`; `Project(chdir=False)` is already used
  by `pipenv/resolver/core.py:643`, `pipenv/resolver/backends/uv.py:536`,
  `pipenv/resolver/backends/pure_python.py:508`. CLI singleton built in
  `pipenv/cli/options.py:32` before the command is known; note
  `pipenv/config …` n/a — the command name IS available later in
  `cmd_run` (`pipenv/cli/command.py:299`).
- `.pre-commit-config.yaml` has a **top-level** `exclude:
  '^(pipenv/patched/|pipenv/vendor/|tests/)'` that applies to ALL hooks —
  a `pygrep` hook with `files: ^tests/` would be silenced by it.
- `tests/integration/test_pipenv.py` contains exactly 4 tests:
  `test_deploy_works`, `test_update_locks`,
  `test_proper_names_unmanaged_virtualenv`,
  `test_directory_with_leading_dash`.

## Dependency Graph

```
Wave 1 (parallel):  T1  T2  T3  T4  T5  T6  T7  T8
                             │
Wave 2:             T10 (WS5, gate lands on code that merged in wave 1)
                             │
Wave 3:             T9 (WS2, after T2 renames + T10 gate)
                             │
Wave 4:             T11 (acceptance sweep) depends on T9, T10
```

## Tasks

### T1: HackedPythonVersion containment
- **depends_on**: []
- **location**: `pipenv/utils/dependencies.py`, `pipenv/utils/resolver.py`, `tests/unit/test_dependencies.py` (new or extend), `pipenv/utils/project.py` (read-only audit)
- **description**: (1) Make `HackedPythonVersion` restore prior `PIP_PYTHON_PATH` state on exit: if the var was unset on entry, unset on exit; if it had a value, restore it; if `__init__` got a falsy `python_path`, `__enter__` is a no-op and `__exit__` must also be a no-op (not "unset the existing var"). `__exit__` must not return truthy. Reword the docstring — remove the phrase "A hack, which allows…" so it doesn't trip the WS5 gate (use "Scoped override of the interpreter pip resolves against."). (2) Audit readers/writers of `PIP_PYTHON_PATH` outside `vendor/`/`patched/`; document why `project.py:99,186` (install-time, process-wide, intentional) is left unchanged. (3) Unit tests: set/unset/restore semantics, exception inside `with`, prior-unset case, falsy-path no-op case.
- **validation**: `python -m pytest tests/unit -o addopts='' -q` green; new tests fail before, pass after; `grep -rn 'PIP_PYTHON_PATH' pipenv --include='*.py'` output reviewed in PR.
- **status**: Not Completed
- **log**:
- **files edited/created**:

### T2: markers.py renames (hard, no aliases)
- **depends_on**: []
- **location**: `pipenv/utils/markers.py`
- **description**: Rename (grep-consistent), delete the TODO comments:
  - `_group_by_op` → `_group_specifier_sets_by_op`
  - `normalize_specifier_set` → `expand_and_normalize_specifiers`
  - `get_sorted_version_string` → `format_sorted_versions` (public; decided public-by-inspection, no underscore)
  - `cleanup_pyspecs` → `reduce_specifier_specs`; delete the deprecation-TODO comment (hard-rename decision; no decorator)
  Update call sites at L210, 243, 263–276, 427, 479, 513, 520, 553, 582, 614. Behavior byte-identical. News fragment explicitly calling out the breaking rename.
- **validation**: `python -m pytest tests/unit -k 'marker or specifier or pylock_group' -o addopts='' -q` green; `grep -rn -E '_group_by_op|normalize_specifier_set|get_sorted_version_string|cleanup_pyspecs' pipenv tests tasks` returns zero hits.
- **status**: Not Completed
- **log**:
- **files edited/created**:

### T3: environments.py HACK containment (items 7–9)
- **depends_on**: []
- **location**: `pipenv/environments.py`
- **description**: Replace three bare comments with failure-mode explanations; contain what is cheap: (1) `PYTHONDONTWRITEBYTECODE` import-time set — keep behavior, document why (patched-pip resolver imports without writing careless bytecode) cited to the in-code history; (2) `__PYVENV_LAUNCHER__` pop — cite bugs.python.org/issue22490; (3) `PIPENV_SHELL` vs `PIPENV_SHELL_EXPLICIT` — document the internal/external split at the definition site; do NOT rename the user-facing env var. No behavior changes.
- **validation**: `python -m pytest tests/unit -o addopts='' -q` green (baseline catch-all; `test_environments.py` if present); no `HACK` comments remain unexplained (each remaining one carries a citation or a "documented limitation" note).
- **status**: Not Completed
- **log**:
- **files edited/created**:

### T4: pipfile.py TOML prepend fix (item 10)
- **depends_on**: []
- **location**: `pipenv/utils/pipfile.py`, `tests/unit/test_pipfile_load.py` (new)
- **description**: Characterization FIRST: tests for (a) missing `[source]` with no leading newline, (b) missing `[source]` with leading blank lines, (c) `"sources"` (plural) present → `should_reload` round-trip path, (d) already-conformant file → byte-identical output. THEN replace the string splice (L~380) with tomlkit AST insertion of the default `[[source]]` block (or a minimal documented serializer fallback if tomlkit cannot round-trip); delete the HACK comment. (d) must hold for (a)–(c) inputs after the change.
- **validation**: characterization tests green before AND after; `python -m pytest tests/unit -k pipfile -o addopts='' -q` green.
- **status**: Not Completed
- **log**:
- **files edited/created**:

### T5: shells.py prompt FIXME (item 11)
- **depends_on**: []
- **location**: `pipenv/shells.py` (`Shell.fork`)
- **description**: Resolve honestly: try `prompt = ` from `pyvenv.cfg` when the venv's config sets one (cheap, robust); otherwise fall back to the current dirname behavior. If prompt detection proves unreliable cross-platform, replace the bare FIXME with a dated comment documenting the limitation and the fallback, and say so explicitly in the PR — that is a legitimate terminal state. Do NOT leave a bare FIXME either way. Full unit suite is the gate (there is no `tests/unit/test_shell*.py`).
- **validation**: `python -m pytest tests/unit -o addopts='' -q` green; `grep -n 'FIXME' pipenv/shells.py` → empty or dated-limitation comment.
- **status**: Not Completed
- **log**:
- **files edited/created**:

### T6: project.py argv-sniff chdir (item 12) — mechanism is known; do not improvise
- **depends_on**: []
- **location**: `pipenv/project.py` (L~153, L~199), `pipenv/cli/options.py`, `pipenv/cli/command.py` (`cmd_run`, L299+), `tests/integration/test_run.py`
- **description**: `Project(chdir=True)` is the default and `options.py:32` constructs it before the command is known; `pipenv run` must NOT chdir, every other command must. Replace the `"run" not in sys.argv` sniff with explicit intent threaded from the command layer: e.g., in `cmd_run`, after parsing, replace/rebind `state.project` with `Project(chdir=False)` (mirroring the existing `Project(chdir=False)` pattern in `pipenv/resolver/core.py:643`), or pass `chdir=` explicitly from the CLI entry once `cmd` is known. Keep `chdir` kwarg on `__init__`; only the sniff moves. Remove the HACK comment.
- **validation**: `tests/integration/test_run.py` passes (this is the gate — it specifically exercises `pipenv run` cwd behavior); unit suite green; `grep -rn '"run" in sys.argv' pipenv` → empty.
- **status**: Not Completed
- **log**:
- **files edited/created**:

### T7: test_pipenv.py junk drawer (item 13)
- **depends_on**: []
- **location**: `tests/integration/test_pipenv.py`
- **description**: Reality check: the module holds exactly 4 tests (`test_deploy_works`, `test_update_locks`, `test_proper_names_unmanaged_virtualenv`, `test_directory_with_leading_dash`). Plan: read each, move to the closest topical integration module (`test_deploy*` → `test_deploy` if present else `test_sync.py`; deploy-related → `test_lockfile.py`/`test_install_*.py` as fits; unmanaged-virtualenv → `test_venv`/adjacent; leading-dash dir → leave or move to a `test_cli.py`), delete the `XXX` banner, replace with an accurate module docstring if the file remains (else delete file). No test deletions without explicit justification in the PR.
- **validation**: `pytest tests/integration/test_pipenv.py --collect-only -q` before/after — the same 4 test IDs appear in their new modules; integration suite for the moved files passes (or `--collect-only` parity if integration env unavailable, with a note).
- **status**: Not Completed
- **log**:
- **files edited/created**:

### T8: tasks/vendoring pip#5739 TODO (item 14)
- **depends_on**: []
- **location**: `tasks/vendoring/__init__.py:467`
- **description**: Check pypa/pip#5739 status (repo search first; network fetch if permitted). If the workaround is still needed: replace the TODO with a dated comment citing the issue number and what it blocks. If obsolete: remove the workaround. If unable to verify (offline): keep the workaround, convert the TODO to a dated comment citing the issue and the verification gap. Either way the `TODO` tag disappears.
- **validation**: `grep -n '5739' tasks/vendoring/__init__.py` shows either a dated citation or nothing; `python -c "import tasks.vendoring"` succeeds.
- **status**: Not Completed
- **log**:
- **files edited/created**:

### T9: parse_marker_dict refactor (item 5)
- **depends_on**: [T2, T10]
- **location**: `pipenv/utils/markers.py`, `tests/unit/test_markers.py`
- **description**: (a) FIRST add characterization tests pinning current behavior of `parse_marker_dict`: AND/OR reduction, nested-mapping sides, specset union/intersection, `python_version` fast-path. (b) Split into `_partition_marker_sides(...)` → (spec sides, marker strings), `_merge_side_specs(sides, joiner)` → reduced specs, and a thin `parse_marker_dict` orchestrator. (c) Delete the `# TODO: Refactor this (reduce complexity)` comment. NO logic change riding along; characterization tests pass unchanged after the move. Runs AFTER T10 so the marker-gate is protecting the refactor.
- **validation**: new + existing marker tests green; `ruff check pipenv/utils/markers.py` shows no new C901; full unit suite green.
- **status**: Not Completed
- **log**:
- **files edited/created**:

### T10: Marker-tag governance gate (WS5)
- **depends_on**: [T1, T2, T3, T4, T5, T6, T7, T8]
- **location**: `.pre-commit-config.yaml`, `docs/dev/marker-tags.md` (new), `docs/dev/modernization-plan.md` (link)
- **description**: (1) `docs/dev/marker-tags.md`: list blessed tags (`TODO(pylock)`, `TODO(T_F.8)`, `TODO(swarm)`) with their gating initiative and sign-off date; state the "no untagged TODO/FIXME/HACK" rule; link from `modernization-plan.md`. (2) Add a `pygrep` pre-commit hook, case-insensitive, scoped to `^(pipenv|tasks)/` with `types: [python]` (the top-level `exclude: '^(pipenv/patched/|pipenv/vendor/|tests/)'` silences any hook targeting `tests/` — leave tests/ unprotected, same trade-off as the existing `no-pip-internal-in-resolver` hook). Pattern rejects `FIXME|HACK|TODO` without a parenthesized tag; allow only the blessed tags. (3) Verify: plant an untagged marker → hook fails; blessed-tag marker → passes; `pre-commit run --all-files` green on the merged wave-1 code.
- **validation**: negative-test marker fails the hook; full `pre-commit run --all-files` green; `tests/` exclusion explicitly documented in the PR body.
- **status**: Not Completed
- **log**:
- **files edited/created**:

### T11: Acceptance sweep + changelog consolidation
- **depends_on**: [T9, T10]
- **location**: `news/`, repo-wide verification
- **description**: Add final `news/` fragment covering the governance gate; verify per-wave fragments exist for T1–T9. Acceptance:
  (a) `grep -rniE 'todo|fixme|hack' pipenv tests tasks | grep -vE 'pylock|swarm|T_F\.8|pipenv/vendor/|pipenv/patched/|tests/pypi|tests/test_artifacts|tests/fixtures|\.patch'` — record every residual hit in the PR body; expected residuals: the `pip_finder_ignore_compatability.patch`-style hits are excluded via `\.patch`, and `pipenv/utils/dependencies.py` "scoped override" wording (reworded in T1) must NOT match — verify.
  (b) `python -m pytest tests/unit -o addopts='' -q` green.
  (c) `grep -rn -E 'TODO|FIXME|HACK' pipenv --include='*.py' | grep -vE 'pylock|swarm|T_F\.8'` → empty.
  (d) `pre-commit run --all-files` green.
- **validation**: PR body contains the four command outputs; all residual hits enumerated and justified.
- **status**: Not Completed
- **log**:
- **files edited/created**:

## Parallel Execution Groups

| Wave | Tasks | Can Start When |
|------|-------|----------------|
| 1 | T1, T2, T3, T4, T5, T6, T7, T8 | Immediately (disjoint file sets; verified) |
| 2 | T10 | All wave-1 tasks merged (gate must pass on merged code) |
| 3 | T9 | T2 (renames) + T10 (gate in place) merged |
| 4 | T11 | T9, T10 |

Wave-1 merge order is free, but note: until T10 lands, an untagged marker
can slip into any wave-1 PR — reviewers should check for it manually.
T2 and T9 both touch `markers.py`; the T2 → T10 → T9 ordering is mandatory.

## Testing Strategy

- Gate every task on `python -m pytest tests/unit -o addopts='' -q` (baseline: 2266 passed / 12 Windows-only skips).
- T2/T9: `-k 'marker or specifier'`; T4: characterization + `-k pipfile`; T1: env-restore unit tests; T6: `tests/integration/test_run.py`.
- `tests/integration` is not a general gate; T6 and T7 opt in where noted.
- T11 reproduces PRD §7 acceptance with the corrected grep (vendor/patched/pypi/.patch excluded).

## Risks & Mitigations

- **Hard rename breaks downstream importers** of `pipenv.utils.markers` helpers. Mitigation: user-approved hard rename; release notes + news fragment call it out; internal call sites updated in T2.
- **`parse_marker_dict` drift** (riskiest task). Mitigation: characterization tests written before any restructuring; gate (T10) lands before T9; no logic changes ride along.
- **T6 run-cwd regression** (`pipenv run` must execute in the caller's cwd, not the project dir). Mitigation: `tests/integration/test_run.py` gate; `Project(chdir=False)` pattern already exists in the codebase.
- **T4 corrupts hand-edited Pipfiles.** Mitigation: characterize all three load paths (missing source, plural `sources`, conformant file); byte-identical output required for conformant inputs.
- **Env-restore change in T1 surprises code relying on the leak.** Mitigation: no in-repo readers found; `project.py` writers deliberately untouched; PR documents the audit.
- **Marker gate false positives.** Mitigation: blessed-tag allowlist; case-insensitive match; `tests/` left unprotected by design (global pre-commit exclude); residual doc hits handled in T1/T3 rewording.
- **Wave-1 race with T10** (untagged markers merge before the gate exists). Mitigation: reviewers watch for it; T10 fails loudly on merge if slipped, forcing cleanup before T9.

## Out of scope

`TODO(pylock)` / `TODO(T_F.8)` / `TODO(swarm)` code changes; `pipenv/vendor`,
`pipenv/patched`, `tests/test_artifacts`, `tests/fixtures`, `tests/pypi`,
`*.patch` files (including `tasks/vendoring/patches/patched/pip_finder_ignore_compatability.patch`);
lint toolchain upgrades (`make lint` / ruff vs pre-commit version skew);
`docs/_build/`.
