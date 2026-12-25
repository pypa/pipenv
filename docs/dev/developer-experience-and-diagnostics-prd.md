# Developer experience and diagnostics

**Status** Proposed for the [2027 roadmap](https://github.com/pypa/pipenv/discussions/6896).
The first increment can land before either default changes.

## Problem and outcome

A developer sees an unexpected dependency or a failed sync. A maintainer
receives a large support dump without knowing which interpreter, manifest
or lock was selected. CI has to interpret prose to distinguish a stale lock
from a missing environment.

Give developers an explanation with evidence and a concrete next action.
Give automation stable results without changing existing scripts. Success
means a contributor can reproduce the diagnosis with one read-only command,
without exposing credentials or modifying the project.

## Doctor

```console
$ pipenv doctor
PASS  interpreter.compatible  Python 3.12 satisfies >=3.11
FAIL  lock.stale              pyproject.toml changed since pylock.toml was written
      Review dependency changes, then run pipenv lock.
SKIP  index.connectivity      Use --online to test configured indexes.
```

Use the same discovery and precedence rules as the operation being diagnosed.
Show paths relative to the project and identify the source of each selection.
Keep [existing support output](../diagnose.md) available. Do not include a
raw support dump in doctor.

| Check | Evidence and suggested response |
| --- | --- |
| Project | Show active and shadowed manifests and locks, including a sibling Pipfile. Explain how to preview migration when available. |
| Interpreter | Compare selected version with project constraints. Point to the setting or environment override that selected it. |
| Environment | Distinguish missing, broken and foreign environments. A fresh checkout without a virtualenv is informational. |
| Lock | Reuse freshness checks. Distinguish absent, unreadable, stale and unsupported locks. Suggest sync only for a usable lock. |
| Resolver | Show the effective backend and whether it came from a setting, environment or default. Do not resolve dependencies. |
| Packaging | On request, inspect declared backend and local build/upload tool availability. Missing optional tools do not fail normal app checks. |
| Connectivity | Only with --online, test configured index endpoints with bounded timeouts. Distinguish unreachable, TLS and authentication failures. Never upload or query package names. |

Run independent checks even after a failure. Mark dependent checks skipped
with a reason. Default checks must work offline. Never create environments,
write state, execute project scripts, import a build backend, prompt for
credentials or apply a suggested fix. Render untrusted strings as plain text
and redact secrets before formatting either output.

## Explain a dependency

```console
$ pipenv why urllib3
Source: installed environment
requests -> urllib3
$ pipenv why urllib3 --locked --categories default
```

Reuse the installed graph underlying `pipenv graph --reverse`. Normalize
the query and show a shortest path from each applicable direct requirement,
with versions and constraints when known. Sort equal paths deterministically.
Label direct requirements, shared dependencies, missing parents and cycles.
When the manifest is unavailable, label graph roots as inferred.

Locked mode must work without an environment. Filter by the same target and
groups as [locked inspection](supply-chain-security-and-reproducibility-prd.md).
Use only recorded edges and manifest declarations. The
[pylock specification](https://packaging.python.org/en/latest/specifications/pylock-toml/)
allows dependency edges to be absent. A flat lock may establish presence
without explaining the parent. Report that distinction, suggest the installed
graph and never substitute installed data silently. Never resolve or contact
an index to fill gaps.

## Automation contract

For new JSON modes emit one UTF-8 document on stdout, including expected
command failures after argument parsing. Keep progress on stderr, disable
color and avoid prompts. Example for `pipenv doctor --json`:

```json
{
  "schema_version": 1,
  "command": "doctor",
  "status": "fail",
  "results": [
    {
      "id": "lock.stale",
      "severity": "error",
      "message": "The lock is out of date.",
      "path": "pylock.toml",
      "suggestion": "Review changes and run pipenv lock."
    }
  ]
}
```

Treat identifiers, status values and field types as stable within a schema
version. Allow additional fields. Human messages may change. For doctor and
why, use exit 0 for success, 1 for a failed check or absent dependency and
2 for invalid usage or an incomplete evaluation. With mixed failures,
incomplete evaluation takes precedence. Warnings and intentional skips
alone succeed. A known pin with no available parent evidence returns
incomplete for a path query.

Apply the envelope to new [build and publish](publishing-prd.md) JSON
modes. Evaluate `pipenv update --outdated --json` separately. Preserve
graph JSON, audit scanner formats, existing exit codes and standard SBOM
documents. Do not introduce a second spelling for each existing command.

## Delivery and acceptance

1. **Doctor and schema.** Freeze example payloads in tests. Run with no
   project, mixed manifests, a moved environment, stale locks and missing
   optional tooling. Assert exit status, check IDs and next actions.
2. **Why.** Exercise direct, diamond, cyclic, marker-filtered, missing
   and flat-lock cases. Verify deterministic order and that locked mode
   never consults installed packages.
3. **Online and reporting.** Use a local test index for timeouts and
   authentication failures. Inject sentinel tokens into URLs, exceptions,
   environment values and subprocess output. Check both streams for leaks.
4. **Compatibility.** Test interactive and redirected output across supported
   systems. Block network for default commands, compare files before and after,
   and parse JSON even on failure. Preserve existing graph and audit fixtures.

Publish a troubleshooting guide indexed by check ID. Defer automatic repairs,
telemetry, remote support submission and IDE-specific integrations. Decide
whether to expose strict warning handling after collecting fixture feedback.
