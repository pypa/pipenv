# Manage workspaces and monorepos

**Status** Proposed in stages for the [2027 roadmap](https://github.com/pypa/pipenv/discussions/6896).
The first stage depends on standard project discovery in
[#6993](https://github.com/pypa/pipenv/pull/6993). Shared locking has a
separate release decision.

## Problem and outcome

A repository contains two services and a library. Both services import the
library. Today a contributor has to know which directory, environment and
lock belong to each command. Running tests against an older installed copy
of the library can hide a breaking change.

Make project selection explicit and repeatable from the repository root.
First preserve each member's environment. Then let compatible projects
opt into testing and deploying a single resolved set together.

## Proposed workspace

A root pyproject.toml declares membership explicitly. These keys are
Pipenv extensions. Each member retains its own standard project metadata.

```toml
[tool.pipenv.workspace]
members = ["packages/*", "services/*"]
exclude = ["services/archive"]
```

| Directory | Project name | Requires |
| --- | --- | --- |
| packages/core | acme-core | httpx |
| services/api | acme-api | acme-core>=1 |
| services/worker | acme-worker | acme-core>=1 |

```console
$ pipenv workspace list
$ pipenv run --package acme-api pytest -q
$ pipenv build --package acme-core
```

### Stage 1. Discovery and delegation

- Find the nearest ancestor declaring a workspace. Resolve globs relative
  to that root and apply exclusions before reading members. Require named
  projects initially. Reject missing literal paths, unmatched includes,
  nested workspace roots, paths escaping the root through symlinks and
  duplicate normalized project names. Report both paths for a collision.
- Deduplicate overlapping matches by canonical path. List names and relative
  paths in stable name order without creating environments or running code.
  A root project participates only if explicitly included as a member.
- From a member, retain normal single-project operation. At a workspace-only
  root require a selector for member commands. An unknown selector fails
  before initialization. Outside a workspace preserve existing discovery.
- Consume --package before the run command and forward the rest unchanged.
  Use the member's working directory, interpreter, environment, scripts,
  index settings and lock. Reject conflicting explicit project overrides.
  Delegate build to [publishing](publishing-prd.md) with member-local output.
- Membership alone never substitutes a local directory for an index dependency.
  Continue honoring explicit local dependencies in independent projects.

### Stage 2. Local development

Propose an explicit mapping in the consuming member's pyproject.toml.

```toml
[tool.pipenv.workspace-dependencies]
acme-core = { member = "acme-core", editable = true }
```

Keep the public requirement in project.dependencies. Validate the local
distribution identity and version against the declared specifier before
installing it. Refuse unknown members, ambiguous sources and unsatisfied
versions without trying a public index. Report cycles with the full path
and initially reject cycles involving local builds.

Record relative paths in development locks. Verify an edited library is
visible in the service environment. Inspect the service wheel to ensure its
metadata still contains the portable requirement. A release pipeline must
test that wheel against a built dependency outside the workspace.

### Stage 3. Shared resolution, opt-in

```console
$ pipenv lock --workspace
$ pipenv sync --workspace
```

Reserve a root pylock.toml for the shared mode. Require an explicit mode
selection and refuse to overwrite an unrelated root lock. Keep member locks
independent. Explain which lock each command reads and writes. Initially
support one compatible Python target and one combined environment per root.
Defer partial sync until member closures can be identified unambiguously.

Resolve the union of selected member requirements together. Include member
identity, relevant dependency metadata, local mappings, groups and source
constraints in freshness checks. Ignore unrelated README changes. Reject
incompatible Python ranges, conflicting index pins and unsatisfiable
requirements with the contributing members named. Publish the new lock
atomically only after validation. A stale sync must stop before installation.

## Acceptance and rollout

| Fixture | Required result |
| --- | --- |
| Same repository checked out at two paths | Identical member ordering and portable local references. Environments stay separate. |
| Duplicate acme_core and acme-core, escaping symlink or empty glob | Actionable discovery error with no filesystem writes. |
| Root and nested invocations | Selected test prints the same working directory and interpreter. A child command's --package argument survives. |
| Local core 0.9 with a >=1 consumer | Resolution fails without querying an index for core. Existing locks survive unchanged. |
| Two independent services pin incompatible versions | Independent runs succeed. Shared locking names both constraints and preserves the last good lock. |
| Fresh checkout with a shared lock | Sync without resolving. Editing a member requirement makes sync fail until relocked. |

Gate shared mode on [resolver parity](resolver-parity-prd.md) fixtures and a
documented external-reader experiment for local references. If member
selection would require nonportable lock semantics, ship independent mode
first. Decide how to address unnamed applications and a root that is itself
a package before widening scope. Defer bulk publishing, coordinated versions,
parallel task scheduling and repository-wide migration.
