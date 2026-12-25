# Supply chain security and reproducible dependency inspection

**Status** Proposed for the [2027 roadmap](https://github.com/pypa/pipenv/discussions/6896).
Start with read-only checks. Changes to install or deploy policy require
separate review.

## Problem and outcome

A release engineer receiving a lock and a wheelhouse needs to answer three
different questions. Is the lock current for this project? Which dependencies
apply to this target? Do the supplied files match the recorded artifacts?
A vulnerability scan alone cannot answer all three.

Today [verify](https://github.com/pypa/pipenv/blob/main/pipenv/cli/command.py) checks manifest freshness.
[Locked audit selection](https://github.com/pypa/pipenv/blob/main/pipenv/routines/audit_lock.py) already filters
pins for audit, and audit can emit CycloneDX through its scanner. Reuse those
paths where compatible. Give CI an inventory and file check that work with
network disabled, without a virtual environment or execution of package code.

## Proposed workflow

```console
$ pipenv verify
$ pipenv sbom --lockfile pylock.toml --categories default --output-file inventory.json
$ pipenv verify --artifacts ./wheelhouse --lockfile pylock.toml --categories default
$ pipenv audit --locked --categories default
```

| Operation | Evidence | Limits |
| --- | --- | --- |
| Plain verify | Manifest matches the stored freshness value | Does not inspect downloaded bytes |
| sbom | Applicable locked components and available source evidence | Describes the planned environment only |
| verify --artifacts | Selected files match recorded digests | Assumes a trusted lock and does not authenticate a publisher |
| audit --locked | Known advisories from the selected service | May require network and depends on advisory coverage |

Keep plain verify and existing audit output compatible. Explicit file-only
operations work outside a project. With no manifest, report freshness as
unavailable and never synthesize a manifest to make it pass.

## Required behavior

### Select a dependency inventory

- Read [pylock.toml](https://packaging.python.org/en/latest/specifications/pylock-toml/)
  and Pipfile.lock using existing readers. An explicit path wins. Refuse
  ambiguous discovery, unsupported versions and invalid group selections.
- Record lock digest, selected groups, extras, Python, platform and marker
  environment. Start with the current interpreter. Fail clearly if the
  target is outside the lock's supported environments. Never silently omit
  an entry with an unevaluable marker.
- Preserve source identity, version, hashes and applicability. Do not merge
  same-name entries with incompatible sources. Mark mutable VCS references,
  editable paths and missing digests as unverifiable. Never fetch metadata,
  invoke a build backend, load project plugins or install a missing scanner.

### Produce a software bill of materials

Emit schema-valid CycloneDX JSON using a reviewed existing serializer where
possible. Include component identities, available hashes, sanitized provenance
and evidence gaps. Include dependency edges only where recorded. Keep
inspection findings separate from the standard document. Write diagnostics
to stderr and replace output atomically after validation.

Use stable ordering and stable identifiers for equal inputs. Exclude volatile
timestamps by default. Report incomplete coverage explicitly. A strict option
must fail on incomplete evidence. Do not include credentials, URL queries,
absolute home paths, environment contents or local usernames.

### Verify a wheelhouse

Start with a directory of wheels for the current target. Require a compatible
wheel for every applicable pinned distribution. Match name, version, target
tags and recorded filename where available. For a legacy hash set, explicitly
report that only package-level digest membership was established. Require a
supported strong digest such as SHA-256. Check every supplied candidate for
the selected release. Reject symlinks leaving the directory.

Report missing, mismatched, unverifiable and unrelated files separately.
Missing required evidence or any mismatch fails the check. Unrelated files
are warnings by default and errors in strict mode. Never install, unpack,
repair, delete or download a file. An sdist alone cannot satisfy this
wheel-only check. No claim of reproducible source builds follows from success.

## Acceptance and delivery

1. **Inventory.** Run equivalent native and legacy fixtures with network
   and subprocess creation blocked. Compare selected pins to locked audit
   for supported inputs. Cover platform markers, extras, custom categories,
   private indexes and stale or absent manifests.
2. **SBOM.** Validate output against the chosen CycloneDX schema. Generate
   twice in different directories and compare bytes. Verify incomplete
   evidence for an editable dependency and no leaked sentinel credentials.
3. **Integrity.** Test a complete wheelhouse, changed byte, missing wheel,
   wrong platform, unexpected file and missing hash. Verify nonzero failure
   and byte-identical inputs. Run on Linux, Windows and macOS.
4. **Policy and provenance.** After review, expose opt-in source allowlists,
   immutable-reference requirements and digest policy. Evaluate
   [PyPI attestations](https://docs.pypi.org/attestations/) separately.
   Distinguish absent, unverified and verified evidence. Require an explicit
   online operation for retrieval and an expected publisher identity for trust.

Decide which serializer and schema version to support before adding any
dependency. Defer cross-target simulation, automatic remediation and default
policy enforcement. [Publishing](publishing-prd.md) owns the project's
outgoing artifacts. [Diagnostics](developer-experience-and-diagnostics-prd.md)
owns the common reporting conventions for new commands.
