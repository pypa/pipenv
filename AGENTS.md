# AGENTS.md — Guidance for AI coding agents

Read this before making changes. It restates the rules in `CONTRIBUTING.md`,
`docs/dev/contributing.md`, and `docs/dev/swarm-ops.md`, plus the constraints
that only apply to machine-authored contributions. `CONTRIBUTING.md` wins on
conflict.

## Repository layout and ownership

- **Project-owned code** (`pipenv/`, `pipenv/cli/`, `pipenv/utils/`,
  `pipenv/resolver/`, `tests/`): refactor freely, but keep the linters and
  tests green.
- **Vendored code** (`pipenv/vendor/`, `pipenv/patched/`): never hand-edit.
  Regenerate via `tasks/vendoring/` (invoke) and record divergences as patch
  files under `tasks/vendoring/patched/`. Upstream fixes belong in the
  upstream project, not here.
- **Release-owned files**: never hand-edit `pipenv/__version__.py` or
  `CHANGELOG.md` (Towncrier generates it from `news/`).
- `pipenv/resolver/` must not import `pip._internal`; the pre-commit hook
  `no-pip-internal-in-resolver` enforces this.

## Working agreement

- One task, one branch, one worktree. Never commit to `main`; never
  force-push; push only when the maintainer asked.
- Branch off `origin/main` (or the branch the task specifies). Isolated
  worktrees (`git worktree add ../<dir> -b <branch> origin/main`) are the
  default when other agents are active — do not touch or borrow their
  worktrees.
- No submodules are required for docs/meta changes; avoid `git submodule
  update` unless the tests need it.

## Before you commit

1. `ruff check pipenv/ tests/` and `black --check .` (line length 90).
2. `python -m pytest tests/unit -x` for unit-level changes; for anything
   touching install/lock/resolver behavior, run the relevant suite — see
   `docs/dev/contributing.md`.
3. `pre-commit run --all-files` (ruff, mypy, trailing-whitespace,
   news-fragment filename check).
4. If the change has user-visible surface (logging, messages, exit codes),
   call it out explicitly in the commit body so a reviewer can verify intent.

## News fragments (Towncrier)

- Fragments live in `news/`, named `<issue-or-name>.<type>.rst` with type one
  of `feature`, `behavior`, `bugfix`, `vendor`, `doc`, `trivial`, `removal`,
  `process`. Pre-commit rejects any other extension/name.
- User-visible change: fragment required in the same commit. Silent internal
  refactor: no fragment. Repo meta/process changes (like this file): `trivial`
  or `doc`.
- Semantic line breaks; reference the issue or PR number.

## Commits and PRs

- Subject: imperative, under 70 chars, matching repo prefixes (`fix:`,
  `feat:`, `docs:`, `refactor:`, `chore:`, `vendor:`, `test:`).
- Body: explain *why*, not *what*.
- A news fragment for user-visible changes, in the same commit.
- Fill in the PR template: associated issue, the motivation, alternatives
  considered, and the checklist.

## Model disclosure (required)

Any agent that opens a PR against this repository MUST state which model(s)
produced the work in the PR description, under a `## Models used` heading:

- Model name and identifier/version (e.g. `Inkling 2 Small
  (basalt-inkling2-small/Inkling 2 Small IQ2 XXS mix)`),
- The harness/toolchain (e.g. Kilo, Claude Code, Codex CLI),
- Multiple models if work was split between them (e.g. planning vs.
  implementation vs. review), and which did which.

Rules:

- Disclosure must be complete and honest — list every model whose output
  appears in the diff, including ones used only for review or rewriting.
- "Human" is not an acceptable answer for agent-opened PRs; if unsure whether
  a model contributed, list it.
- Omitted or false disclosure is grounds for closing the PR without review.
- Agents should not merge their own PRs; a maintainer merges.

## House style for agents

- Read before editing: `AGENTS.md`, `CONTRIBUTING.md`, the file, and recent
  history (`git log` / `git blame`) before changing anything.
- Prefer small, reviewable diffs; no drive-by refactors.
- Match surrounding style; this repo predates heavy type annotation and
  intentionally does not rewrite it cosmetically (see `pyproject.toml` ruff
  ignores).
- Do not add dependencies without maintainer sign-off.
- Do not bypass hooks (`--no-verify`) or disable checks to make CI pass.
- If a task is ambiguous, stop and ask rather than guessing; if you can't ask
  (autonomous run), make the conservative choice and say so in the PR body.
