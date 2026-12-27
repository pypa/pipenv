"""Verify a wheelhouse against the lock file.

Scans the top level of a directory of wheels and checks every recorded
artifact of the selected inventory against the bytes on disk.  No pip, no
network, no install: this module only reads files and hashes them.

Semantics (see the supply-chain plan, task T5):

* Only the top level of the wheelhouse directory is scanned; subdirectories
  are ignored entirely.
* Wheels whose tags are not compatible with the running interpreter are
  hash-checked but never satisfy the entry and never fail it; an entry whose
  recorded wheels are all foreign-platform is reported ``not-applicable``.
  Compatibility follows PEP 425 / pip semantics: a wheel is compatible when
  at least one of its tag triples appears in ``sys_tags()`` (an intersection,
  not a subset — a ``py2.py3-none-any`` wheel is installable on py3).
* An entry is satisfied when at least one compatible recorded wheel verifies.
* All recorded digests of a matched file must match (sha256/sha384/sha512;
  other algorithms are recorded but unusable).
* Legacy Pipfile.lock entries (no recorded filenames) are matched by
  package-level digest membership; they are never reported as filename
  verification.

Exit-code mapping (computed by :meth:`VerificationReport.exit_code`, surfaced
to the CLI by the caller):

* ``0`` — nothing failed; unverifiable/unrelated entries are reported but do
  not fail without ``--strict``.
* ``1`` — an entry is ``missing``/``mismatch``/``filename-mismatch``, or a
  candidate file was ``rejected`` (symlink escaping the wheelhouse), or
  ``--strict`` and unrelated/invalid files are present.
* ``2`` — ``--strict`` and at least one entry is ``unverifiable`` (incomplete
  evaluation).  Usage and I/O errors surface as :class:`SupplyChainError`,
  which callers map to exit 2.  When both a hard failure and a strict
  unverifiable gap exist, exit 2 wins (incomplete evaluation dominates).
"""

import hashlib
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from pipenv.patched.pip._vendor import packaging
from pipenv.patched.pip._vendor.packaging.tags import Tag, sys_tags
from pipenv.patched.pip._vendor.packaging.version import InvalidVersion, Version
from pipenv.utils import console, err
from pipenv.utils.supply_chain import (
    SUPPORTED_DIGEST_ALGORITHMS,
    InventoryEntry,
    SupplyChainError,
    select_inventory,
    usable_digests,
)
from pipenv.utils.wheel_filename import parse_wheel_filename

# Entry buckets
VERIFIED = "verified"
HASH_MEMBERSHIP = "hash-membership"
FILENAME_MISMATCH = "filename-mismatch"
MISMATCH = "mismatch"
MISSING = "missing"
UNVERIFIABLE = "unverifiable"
NOT_APPLICABLE = "not-applicable"

# File statuses
REJECTED = "rejected"
INVALID = "invalid"
UNRELATED = "unrelated"
CHECKED = "checked"

_BUCKET_ORDER = [
    VERIFIED,
    HASH_MEMBERSHIP,
    FILENAME_MISMATCH,
    MISMATCH,
    MISSING,
    UNVERIFIABLE,
    NOT_APPLICABLE,
    REJECTED,
    INVALID,
    UNRELATED,
]

_HASH_MEMBERSHIP_DISCLAIMER = "package-level digest membership (no filename recorded)"


@dataclass
class EntryResult:
    """Per-entry verification outcome."""

    entry: InventoryEntry
    bucket: str
    detail: str = ""

    @property
    def label(self) -> str:
        entry = self.entry
        version = f"=={entry.version}" if entry.version else ""
        return f"{entry.name}{version}"


@dataclass
class FileResult:
    """Per-file detail for the wheelhouse scan."""

    name: str
    status: str
    detail: str = ""


@dataclass
class VerificationReport:
    """Structured result of :func:`verify_artifacts`.

    The CLI layer decides what to do with it; :meth:`exit_code` implements
    the shared exit-code mapping and :meth:`summarize` the one-line summary.
    """

    entries: list[EntryResult]
    files: list[FileResult]
    strict: bool = False

    def counts(self) -> dict[str, int]:
        counts = dict.fromkeys(_BUCKET_ORDER, 0)
        for result in self.entries:
            counts[result.bucket] = counts.get(result.bucket, 0) + 1
        for file_result in self.files:
            if file_result.status in (REJECTED, INVALID, UNRELATED):
                counts[file_result.status] = counts.get(file_result.status, 0) + 1
        return counts

    def summarize(self) -> str:
        counts = self.counts()
        parts = [
            f"{bucket}={counts[bucket]}" for bucket in _BUCKET_ORDER if counts[bucket]
        ]
        return "verify: " + (" ".join(parts) if parts else "ok")

    def exit_code(self) -> int:
        counts = self.counts()
        if self.strict and counts[UNVERIFIABLE]:
            # Strict mode: incomplete evidence is exit 2, not a pass.
            return 2
        failure = (
            counts[MISMATCH]
            + counts[MISSING]
            + counts[FILENAME_MISMATCH]
            + counts[REJECTED]
        )
        if failure:
            return 1
        if self.strict and (counts[UNRELATED] + counts[INVALID]):
            return 1
        return 0

    def render(self) -> None:
        """Print per-entry/per-file detail to stderr and the summary line."""
        for result in self.entries:
            detail = f" ({result.detail})" if result.detail else ""
            err.print(f"{result.label}: {result.bucket}{detail}", markup=False)
        for file_result in self.files:
            detail = f" ({file_result.detail})" if file_result.detail else ""
            err.print(f"{file_result.name}: {file_result.status}{detail}", markup=False)
        console.print(self.summarize(), markup=False)


def _file_digests(path) -> dict[str, str]:
    digests = {algo: hashlib.new(algo) for algo in sorted(SUPPORTED_DIGEST_ALGORITHMS)}
    try:
        with open(path, "rb") as handle:
            while True:
                chunk = handle.read(65536)
                if not chunk:
                    break
                for digest in digests.values():
                    digest.update(chunk)
    except OSError as error:
        raise SupplyChainError(f"Could not read {path}: {error}") from error
    return {algo: digest.hexdigest() for algo, digest in digests.items()}


def _digests_all_match(usable, actual) -> bool:
    """True when every usable recorded digest matches the file's digest."""
    if not usable:
        return False
    for algo, wanted in usable.items():
        if algo not in actual:
            return False
        for digest in wanted:
            if actual[algo] != digest.lower():
                return False
    return True


def _digest_overlap(usable, actual) -> bool:
    """True when at least one usable recorded digest matches (set membership)."""
    for algo, wanted in usable.items():
        if algo in actual and actual[algo] in {d.lower() for d in wanted}:
            return True
    return False


def _contained(root_real: str, candidate: str) -> bool:
    root = os.path.normcase(os.path.normpath(root_real))
    cand = os.path.normcase(os.path.normpath(candidate))
    try:
        return os.path.commonpath([root, cand]) == root
    except ValueError:
        return False


def _hard_reasons(entry) -> list[str]:
    """Inventory unverifiable reasons, ignoring unusable-algorithm notes."""
    return [
        reason
        for reason in entry.unverifiable
        if not reason.startswith("unsupported-digest-")
    ]


def _matches_pin(wheel, entry):
    # Both distribution names are already canonicalized. A direct archive
    # may omit its version, but a recorded version must match under PEP 440.
    if wheel.name != entry.name:
        return False
    if not entry.version:
        return True
    try:
        return Version(wheel.version) == Version(entry.version)
    except InvalidVersion:
        return False


def _classify_wheels(entry, compatible_tags):
    """Separate identity errors from valid wheels for other platforms."""
    compatible = []
    mismatches = []
    for wheel in entry.wheels:
        parsed = parse_wheel_filename(wheel.filename)
        if parsed is None:
            continue
        if not _matches_pin(parsed, entry):
            mismatches.append(wheel.filename)
        elif parsed.tags & compatible_tags:
            compatible.append(wheel)
    return compatible, mismatches


def _scan_top_level(root_real: str):
    """Return (files, rejected) for the top level of the wheelhouse.

    Subdirectories are ignored entirely.  ``files`` maps the base name to
    the resolved absolute path.
    """
    files: dict[str, str] = {}
    rejected: list[FileResult] = []
    try:
        children = list(os.scandir(root_real))
    except OSError as error:
        raise SupplyChainError(
            f"Could not scan wheelhouse {root_real}: {error}"
        ) from error
    for child in children:
        resolved = os.path.realpath(child.path)
        if not _contained(root_real, resolved):
            rejected.append(
                FileResult(
                    child.name,
                    REJECTED,
                    "symlink escapes the wheelhouse directory",
                )
            )
            continue
        try:
            if os.path.isdir(resolved):
                continue  # subdirectories ignored entirely
            if not os.path.isfile(resolved):
                continue  # not a regular file; nothing to verify
        except OSError:
            continue
        files[child.name] = resolved
    return files, rejected


def _target_tags(python):
    if not python or python == sys.executable:
        return set(sys_tags())

    # Use the same packaging version on both interpreters, even in a pip-less venv.
    vendor = Path(packaging.__file__).resolve().parent.parent
    script = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "from packaging.tags import sys_tags; "
        "print(*sys_tags(), sep=chr(10))"
    )
    try:
        result = subprocess.run(
            [python, "-I", "-S", "-c", script, str(vendor)],
            capture_output=True,
            check=True,
            text=True,
            timeout=15,
        )
        tags = {Tag(*line.split("-")) for line in result.stdout.splitlines()}
    except (OSError, subprocess.SubprocessError, TypeError, ValueError) as error:
        raise SupplyChainError(
            f"Could not determine compatible wheels for {python}: {error}"
        ) from error
    if not tags:
        raise SupplyChainError(f"No compatible wheel tags reported by {python}")
    return tags


def verify_artifacts(
    artifacts_dir,
    *,
    inventory=None,
    target_python=None,
    lock_path=None,
    project=None,
    categories=None,
    extras=None,
    environment=None,
    skip_editable=False,
    strict=False,
) -> VerificationReport:
    """Verify the wheelhouse at ``artifacts_dir`` against the lock.

    Raises :class:`SupplyChainError` when the directory is missing/not a
    directory or the lock cannot be read; callers map that to exit code 2.
    """
    root = Path(artifacts_dir)
    if not root.exists():
        raise SupplyChainError(f"Wheelhouse directory not found: {artifacts_dir}")
    if not root.is_dir():
        raise SupplyChainError(f"Not a directory: {artifacts_dir}")
    root_real = os.path.realpath(str(root))

    inventory = inventory or select_inventory(
        lock_path=lock_path,
        project=project,
        categories=categories,
        extras=extras,
        environment=environment,
        skip_editable=skip_editable,
    )

    compatible_tags = _target_tags(target_python)
    files, rejected = _scan_top_level(root_real)
    file_digests: dict[str, dict[str, str]] = {}
    file_status: dict[str, FileResult] = {}

    def digests_of(name):
        if name not in file_digests:
            file_digests[name] = _file_digests(files[name])
        return file_digests[name]

    def mark(name, status, detail=""):
        file_status[name] = FileResult(name, status, detail)

    # Filenames recorded by any selected entry (wheels and sdists).
    recorded_names: dict[str, list] = {}
    for entry in inventory.entries:
        for artifact in [*entry.wheels, getattr(entry, "sdist", None)]:
            if artifact is not None and artifact.filename:
                recorded_names.setdefault(artifact.filename, []).append(entry)

    entry_results: list[EntryResult] = []

    for entry in inventory.entries:
        artifacts = list(entry.wheels)
        if getattr(entry, "sdist", None) is not None:
            artifacts.append(entry.sdist)
        has_filenames = any(a.filename for a in artifacts)

        if not has_filenames:
            result, consumed = _verify_legacy(entry, files, digests_of, compatible_tags)
            for name in consumed:
                mark(name, "hash-membership", "matches recorded digests")
            entry_results.append(result)
            continue

        # Check every recorded artifact whose filename is present, before
        # any satisfaction decision (guards swapped duplicates).
        mismatches = []
        matched_wheel_ids = set()
        for artifact in artifacts:
            if not artifact.filename:
                continue
            if artifact.filename not in files:
                continue
            usable = usable_digests(artifact.hashes)
            if not usable:
                mark(artifact.filename, CHECKED, "no usable digest recorded")
                continue
            actual = digests_of(artifact.filename)
            if _digests_all_match(usable, actual):
                matched_wheel_ids.add(id(artifact))
                mark(artifact.filename, CHECKED, "matches recorded digests")
            else:
                mismatches.append(artifact.filename)
                mark(artifact.filename, MISMATCH, "does not match recorded digests")

        if mismatches:
            entry_results.append(
                EntryResult(
                    entry,
                    MISMATCH,
                    ", ".join(sorted(mismatches)) + " does not match recorded digests",
                )
            )
            continue

        compatible_wheels, mismatches = _classify_wheels(entry, compatible_tags)
        if mismatches:
            for name in mismatches:
                if name in files:
                    mark(name, MISMATCH, "wheel identity differs from lock")
            entry_results.append(
                EntryResult(
                    entry,
                    MISMATCH,
                    ", ".join(mismatches) + " does not match the locked name or version",
                )
            )
            continue

        # An unrelated artifact's evidence gap cannot hide a known absence.
        # An undecidable marker still leaves applicability unknown.
        hard = _hard_reasons(entry)
        absent = any(usable_digests(w.hashes) for w in compatible_wheels) and not any(
            w.filename in files for w in compatible_wheels
        )
        if hard and ("marker-unevaluatable" in hard or not absent):
            entry_results.append(EntryResult(entry, UNVERIFIABLE, ", ".join(hard)))
            continue

        if not entry.wheels:
            if entry.sdist is not None:
                entry_results.append(
                    EntryResult(entry, MISSING, "no wheel recorded (sdist-only entry)")
                )
            else:
                entry_results.append(EntryResult(entry, MISSING, "no wheel recorded"))
            continue

        matched_compatible = [w for w in compatible_wheels if id(w) in matched_wheel_ids]
        if matched_compatible:
            entry_results.append(
                EntryResult(
                    entry,
                    VERIFIED,
                    "satisfied by " + ", ".join(w.filename for w in matched_compatible),
                )
            )
            continue

        if compatible_wheels:
            renamed = _find_renamed(
                compatible_wheels, files, digests_of, recorded_names, file_status
            )
            if renamed is not None:
                recorded, actual = renamed
                mark(actual, FILENAME_MISMATCH, f"bytes match recorded {recorded}")
                entry_results.append(
                    EntryResult(
                        entry,
                        FILENAME_MISMATCH,
                        f"recorded filename {recorded} absent; bytes match {actual}",
                    )
                )
                continue
            if any(usable_digests(w.hashes) for w in compatible_wheels):
                entry_results.append(
                    EntryResult(
                        entry,
                        MISSING,
                        "compatible recorded wheel not present or not matching",
                    )
                )
            else:
                entry_results.append(
                    EntryResult(
                        entry,
                        UNVERIFIABLE,
                        "no usable digest recorded for any compatible wheel",
                    )
                )
            continue

        # No compatible wheels recorded: all recorded wheels are
        # foreign-platform for this environment.
        entry_results.append(
            EntryResult(
                entry,
                NOT_APPLICABLE,
                "no recorded wheel is compatible with this environment",
            )
        )

    # Per-file results: consumed files keep their status; the rest are
    # classified as invalid (unparseable wheel filename) or unrelated.
    file_results = list(rejected)
    for name in sorted(files):
        if name in file_status:
            file_results.append(file_status[name])
            continue
        if parse_wheel_filename(name) is None:
            file_results.append(FileResult(name, INVALID, "not a valid wheel filename"))
        else:
            file_results.append(FileResult(name, UNRELATED, "not referenced by the lock"))

    report = VerificationReport(entries=entry_results, files=file_results, strict=strict)
    for result in entry_results:
        if result.bucket == HASH_MEMBERSHIP:
            err.print(_HASH_MEMBERSHIP_DISCLAIMER, markup=False)
    return report


def _find_renamed(compatible_wheels, files, digests_of, recorded_names, file_status):
    """Locate a compatible wheel's bytes under an unrecorded filename."""
    for wheel in compatible_wheels:
        recorded = wheel.filename
        if recorded in files:
            continue
        usable = usable_digests(wheel.hashes)
        if not usable:
            continue
        for name in sorted(files):
            if name in recorded_names:
                continue  # never claim a file recorded under another name
            if name in file_status:
                continue  # already consumed by an earlier check
            if parse_wheel_filename(name) is None:
                continue
            if _digests_all_match(usable, digests_of(name)):
                return recorded, name
    return None


def _verify_legacy(entry, files, digests_of, compatible_tags):
    """Verify a legacy (no recorded filenames) entry by digest membership."""
    hard_reasons = _hard_reasons(entry)
    usable = usable_digests(entry.hashes)
    if hard_reasons:
        return EntryResult(entry, UNVERIFIABLE, ", ".join(hard_reasons)), []
    if not usable:
        return (
            EntryResult(entry, UNVERIFIABLE, "no usable digest recorded for the entry"),
            [],
        )
    matched = []
    compatible = False
    for name in sorted(files):
        wheel = parse_wheel_filename(name)
        if wheel is not None and not _matches_pin(wheel, entry):
            continue
        if _digest_overlap(usable, digests_of(name)):
            matched.append(name)
            if wheel is not None and wheel.tags & compatible_tags:
                compatible = True
    if compatible:
        return (
            EntryResult(entry, HASH_MEMBERSHIP, "matched " + ", ".join(matched)),
            matched,
        )
    return EntryResult(
        entry, MISSING, "no compatible wheel matches a recorded digest"
    ), matched
