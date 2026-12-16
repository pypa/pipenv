<!--
Thank you for contributing to Pipenv!

Fill in every section below. PRs that leave sections blank, or that omit
the "Models used" section, may be closed without review.

Before you push, run the lint hooks on your work:

    pip install pre-commit
    pre-commit install          # once per clone: runs the hooks on every commit
    pre-commit run --all-files

CI runs the same hooks in the "Check code linting" job. A PR that fails them
fails its gates and will not be reviewed until it passes. Do not bypass the
hooks with `--no-verify`.

Significant changes to the user interface or intended behavior should start
as an issue or discussion so we can agree on the approach first.
See CONTRIBUTING.md and AGENTS.md.
-->

## Summary

<!-- One or two sentences: what does this PR change? -->

## Related issue

<!-- "Fixes #1234" or "Refs #1234". If there is no issue, describe the bug
or need here, including steps to reproduce. -->

## Motivation and approach

<!-- Why is this change needed, and why this approach? What alternatives
did you consider, and why did you reject them? -->

## User-visible changes

<!-- Changes to CLI output, logging, exit codes, Pipfile / Pipfile.lock /
pylock.toml contents, or resolver results. Write "None" if there are none. -->

## Testing

<!-- How did you verify this? List the tests you added or ran, and any
manual reproduction (commands, platform, Python version). -->

## Models used

<!--
Required for every PR. List every AI model whose output appears in this
diff, including models used only for review or rewriting, with:
  - the model name and identifier/version,
  - the harness/toolchain (e.g. Claude Code, Codex CLI, Copilot, Cursor),
  - which part each model did, if work was split between several.
If you wrote everything yourself without AI assistance, write "None".
Agent-opened PRs may not write "None" or "Human".
Omitted or false disclosure is grounds for closing the PR without review.
-->

## Checklist

- [ ] The related issue is linked above, or the problem is described in full.
- [ ] A news fragment is added under `news/` as `<issue-or-PR-number>.<type>.rst`,
      where `<type>` is one of `feature`, `behavior`, `bugfix`, `vendor`, `doc`,
      `trivial`, `removal` or `process` (not needed for silent internal refactors).
- [ ] Tests cover the change (`python -m pytest tests/unit`, plus the integration
      tests for install/lock/resolver changes).
- [ ] I ran `pre-commit run --all-files` and it passes. CI runs the same lint hooks,
      and a PR that fails them fails its gates.
- [ ] I did not hand-edit `pipenv/vendor/`, `pipenv/patched/`,
      `pipenv/__version__.py` or `CHANGELOG.md`.
- [ ] The "Models used" section is filled in.

<!--
### Patches to `vendor` or `patched`

Please don't send patches to `pipenv/vendor/` or `pipenv/patched/`. Report the
problem to the upstream project, and tell us to upgrade once the fix is
released there. Pipenv upgrades vendored packages regularly, usually before a
release.

If a fix can't go upstream but is essential to Pipenv (discuss it with the
maintainers first), regenerate the vendored code with the tooling in
`tasks/vendoring/` and record the divergence as a patch file under
`tasks/vendoring/patched/`.
-->
