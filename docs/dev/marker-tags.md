# Marker Tags: TODO / FIXME / HACK Governance

This page is the canonical reference for the marker-tag gate enforced by
pre-commit (hook `no-untagged-markers`). It lists the blessed tags, the rule
they belong to, and the sign-off that approved each one.

## The rule

`pipenv/` and `tasks/` Python files MUST NOT contain untagged `TODO`,
`FIXME`, or `HACK` markers. Every marker must carry a parenthesized tag from
the blessed set below. Untagged markers are rejected by the
`no-untagged-markers` pre-commit hook.

Matching is case-insensitive and whole-word. The gate only fires on the
standalone words `TODO`, `FIXME`, and `HACK`: plurals such as `TODOs` do not
match (`\b` requires a word boundary, and `s` is a word character). Note
that `-` is a word boundary, so hyphenated words like `todo-sweep` *do*
contain a `todo` match — avoid the bare word in code comments. Only a tag
from the blessed set is permitted as the parenthesized suffix; any other tag
— e.g. `TODO(foo)`, `TODO(P3)` — is rejected. A blessed tag licenses
arbitrary trailing text on the line (e.g. `# TODO(pylock): merge into a
single exists once the format- ...`).

## Blessed tags

| Tag | Gates | Gated on | Sign-off |
|-----|-------|----------|----------|
| `TODO(pylock)` | PEP 751 pylock format-detection redesign (T_D.1 §8.1) and the 2027 pylock follow-up | Maintainer sign-off, 2026-05-12 (`docs/dev/initiative-d-inventory.md` §8, item 1: pipenv also supports `pylock.toml` and may promote it to first-class in 2027) |
| `TODO(T_F.8)` | uv-backend follow-up (T_F.5 scaffolding → T_F.8): porting the uv backend and `[tool.pipenv] resolver = "..."` in `pylock.toml` / `[pipenv]` | Maintainer sign-off, 2026-05-12 (`docs/dev/initiative-f-backends-design.md` § Maintainer sign-off, 2026-05-12) |
| `TODO(swarm)` | RoutineContext / `upgrade()` migration (swarm initiative; `BatchInstall` in `install.py`, `upgrade` in `update.py`) | Maintainer sign-off, 2026-05-12 (`docs/dev/initiative-c-design.md` §9, RoutineContext) |

Current locations (as of this writing):

- `TODO(pylock)`: `pipenv/utils/lockfile.py` (format-detection seams),
  `pipenv/project.py` (lockfile branch), with a doc reference in
  `pipenv/utils/settings.py`.
- `TODO(T_F.8)`: `pipenv/utils/pylock.py` (surfaces
  `[tool.pipenv] resolver = "..."`); doc reference in
  `pipenv/utils/settings.py`.
- `TODO(swarm)`: `pipenv/routines/install.py` (`BatchInstall`),
  `pipenv/routines/update.py` (`upgrade`).

## Vocabulary decision

Only the three blessed tags above are recognized. No other tag is allowed,
and the list is deliberately small: adding a new blessed tag requires a
maintainer sign-off and a synchronized update to this document and the
`no-untagged-markers` hook regex in `.pre-commit-config.yaml`. Do not tag
markers with invented initiatives, issue numbers, or dates — if a marker
does not belong to one of the three gated initiatives above, it must be
resolved, removed, or reworded to drop the `TODO`/`FIXME`/`HACK` word.

## What the gate does and does not cover

The hook is scoped to `^(pipenv|tasks)/` with `types: [python]`:

- `pipenv/vendor/` and `pipenv/patched/` are excluded by the top-level
  pre-commit `exclude: '^(pipenv/patched/|pipenv/vendor/|tests/)'`, which
  applies to all hooks — vendored code is not ours to re-tag.
- `tests/` is **deliberately not covered** by the gate, for the same
  reason: the top-level `exclude` applies to every hook. This is the same
  trade-off as the existing `no-pip-internal-in-resolver` hook, whose
  `files: ^pipenv/resolver/` scoping likewise leaves `tests/` exempt.
  Tests may carry untagged markers; they are not held to this rule.

The marker must appear on the flagged line itself: the hook reports the
line containing the word, and the tag must immediately follow it as
`TAG(pylock)`, `TAG(T_F.8)`, or `TAG(swarm)`.

## The hook

`.pre-commit-config.yaml` (local repository, `language: pygrep`):

```yaml
- id: no-untagged-markers
  name: no untagged TODO/FIXME/HACK markers
  entry: '(?i)\b(TODO|FIXME|HACK)\b(?!\((pylock|T_F\.8|swarm)\))'
  language: pygrep
  types: [python]
  files: ^(pipenv|tasks)/
```

The negative lookahead `(?!\((pylock|T_F\.8|swarm)\))` rejects any marker
whose word is not immediately followed by one of the blessed parenthesized
tags. It is valid Python `re` and is evaluated per line by pygrep.

## History

Introduced by todo-sweep T10 (WS5 of the todo-sweep plan, see
`docs/dev/todo-sweep-prd.md` §5.3 and `docs/dev/modernization-plan.md`).
Wave-1 marker cleanup (T1–T8) tagged or removed the pre-existing markers;
`pipenv/utils/markers.py:488` (`parse_marker_dict` refactor note) was
reworded in T10 to drop the bare `TODO` token and is tracked by todo-sweep
T9.
