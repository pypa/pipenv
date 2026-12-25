# Author Python applications and distributable packages

**Status** Proposed follow-up to [#6993](https://github.com/pypa/pipenv/pull/6993)
and [#6911](https://github.com/pypa/pipenv/issues/6911).

## Problem and outcome

The [current init routine](https://github.com/pypa/pipenv/blob/main/pipenv/routines/init.py) asks about an
application environment. The proposed standard manifest path can supply a
directory-derived name and initial version. Neither establishes that the
user intends to distribute a package.

A first-time library author should reach an importable wheel without editing
boilerplate. An application developer should be able to manage local tools
without creating a distribution. An existing maintainer should be able to
edit a single metadata field without losing backend configuration or comments.

## Proposed entry points

| Command | Result |
| --- | --- |
| `pipenv new my-library` | Create a package in a new directory with a src layout, smoke test, README and pyproject.toml. |
| `pipenv new my-service --app` | Create a dependency-group based application with a runnable entry file and no distribution metadata or build backend. |
| `pipenv init --package` | Preview and add package metadata in the current directory. Preserve existing source layout. |
| `pipenv init --package --non-interactive` | Use explicit arguments and documented defaults. Fail with a list of unresolved inputs instead of prompting. |
| `pipenv version` | Report the declared project version or identify its dynamic provider when known. Keep `pipenv --version` for Pipenv itself. |

Preserve plain init and existing Pipfile discovery. Keep conversion in
`pipenv migrate`. If a Pipfile exists, identify which file will receive
dependency edits before the user accepts package initialization. Never
silently copy application pins into distribution requirements.

## Scaffolding contract

1. Validate the distribution name and derive an import name. Show the mapping
   from my-library to my_library. Require an explicit valid import name for
   ambiguous or invalid identifiers, including Python keywords.
2. Propose setuptools as the initial default with hatchling as an explicit
   alternative via --backend. Each supported template must declare its build
   requirements and package discovery. Preserve arbitrary existing backends.
3. Start new libraries at 0.1.0. Ask for or show the Python compatibility
   range independently of the local interpreter pin. Never infer a license,
   author email or public repository from local account data.
4. Preflight every destination. Reject nonempty new targets and conflicting
   init edits. Stage changes and roll back files created by the operation on
   failure. Never remove pre-existing content.
5. Scaffold offline. Show the next command to create the environment and
   lock. Do not write an unresolved placeholder lock. For apps, require
   group-only manifest support before enabling the template.

## Dependency and version edits

```console
$ pipenv install requests
$ pipenv install --group test pytest
$ pipenv install --optional postgres psycopg
$ pipenv version minor
$ pipenv version 2.0.0rc1
```

For a library, write runtime dependencies to project.dependencies, test tools
to [dependency groups](https://packaging.python.org/en/latest/specifications/dependency-groups/)
and consumer extras to project.optional-dependencies. Reject simultaneous
group and extra selectors. Support matching uninstall and upgrade operations.
Preserve markers, included groups and unrelated tables. If an edit would
require flattening an included group, identify the owning group and stop.
For apps use the default application group for ordinary installs.

Use [standard metadata](https://packaging.python.org/en/latest/specifications/pyproject-toml/)
and PEP 440 validation. Support patch, minor and major increments on plain
three-part releases, resetting lower components. Require an explicit version
for other forms. Show old and new values. Refuse writes to dynamic fields
and never run a backend to infer a version. Do not tag, commit or upload.
After edits, apply the same lock freshness rules as ordinary manifest edits.

## Milestones and acceptance

1. **Package and application templates.** On Windows, macOS and Linux, create
   a hyphenated library, build it with each supported template, install the
   wheel outside the source tree and run the import test. Run the app without
   installing it as a package. Block network during scaffolding.
2. **Existing projects.** Exercise init against a tool-only file, a configured
   backend, mixed manifests and a conflicting source tree. Check byte-for-byte
   preservation on refusal, repeated invocation and simulated write failure.
3. **Metadata edits.** Inspect wheel metadata for the runtime requirement and
   optional extra. The test group must be absent. Verify version transitions
   1.2.3 to 1.3.0 and 2.0.0, invalid inputs and dynamic fields. Confirm readable
   diffs and unchanged unrelated comments.

Review the default backend and app group name with maintainers before freezing
templates. Defer remote templates, license generation, VCS automation and
version-provider plugins. [Publishing](publishing-prd.md) owns release
validation. [Workspaces](workspaces-monorepos-prd.md) owns member discovery.
