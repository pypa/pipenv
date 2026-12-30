"""CycloneDX SBOM emission for locked dependencies.

Emits a CycloneDX **1.6** document (the schema version emitted by the
``cyclonedx-python-lib`` dependency, >=11 <12) describing *locked* dependencies
selected for the current environment. The output describes the planned
environment recorded in the lock file, not the installed state.

Properties of the emitted document:

* Spec version is pinned to 1.6 (``SchemaVersion.V1_6``); the document is
  validated against the bundled 1.6 JSON schema in tests.
* No timestamps and no serial number are emitted, and there are no
  ``dependencies`` edges (dependency relationships are not recorded in the
  lock file). Emission is byte-identical across runs for the same inventory.
* Components carry no licenses, descriptions or external references: URLs
  never reach the BOM. The only URLs present are validated package URLs
  (``pkg:pypi/<name>@<version>``).
* Per component, two ``properties`` may be set:

  * ``pipenv:source`` — ``<kind> <host>`` where ``kind`` is the inventory's
    ``source_kind`` (``index``/``vcs``/``url``) and ``host`` is the host of
    the sanitized source reference. Userinfo, path and query never appear.
    For ``editable`` sources the value is ``editable``; for ``path`` sources
    the value is ``path <basename>`` (absolute paths never appear).
  * ``pipenv:evidence`` — comma-separated ``unverifiable`` reasons, present
    only when the entry carries unverifiable evidence.

* If any entry is unverifiable, one BOM-level ``metadata.properties`` entry
  ``pipenv:evidence-gaps`` is set to the number of affected components
  (a single integer, not per-gap entries).

Strict mode (``strict=True``): if the inventory has unverifiable entries no
output is produced and :class:`SbomError` is raised; callers (the CLI layer)
map that to exit code 2. Non-strict callers get the BOM regardless, with the
gap properties set.

This module performs no I/O and never calls ``sys.exit``.
"""

from urllib.parse import urlsplit

from cyclonedx.model import HashAlgorithm, HashType, Property
from cyclonedx.model.bom import Bom, BomMetaData
from cyclonedx.model.component import Component, ComponentType
from cyclonedx.output import make_outputter
from cyclonedx.schema import OutputFormat, SchemaVersion
from packageurl import PackageURL

from pipenv.utils.supply_chain import Inventory, InventoryEntry, usable_digests

__all__ = [
    "SbomError",
    "SUPPORTED_HASH_ALGORITHMS",
    "build_bom",
    "generate_sbom",
]

# CycloneDX 1.6 hash algorithm mapping. sha1/md5 (and anything else) are
# unsupported: the entries carrying them are already flagged unverifiable by
# the inventory core; they are never emitted.
SUPPORTED_HASH_ALGORITHMS = {
    "sha256": HashAlgorithm.SHA_256,
    "sha384": HashAlgorithm.SHA_384,
    "sha512": HashAlgorithm.SHA_512,
}

_SCHEMA_VERSION = SchemaVersion.V1_6


class SbomError(Exception):
    """The BOM cannot be emitted.

    Raised under strict mode when the inventory has unverifiable evidence;
    nothing is emitted in that case. CLI layers map this to exit code 2.
    """

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _make_bom() -> Bom:
    """Create a Bom that does not auto-register dependency edges.

    The stock ``Bom.validate()`` (invoked during serialization) registers one
    ``Dependency`` per component, which would serialize a ``dependencies``
    array. Dependency relationships are not recorded in lock files, so
    serialization is given a no-op ``validate`` on this instance.
    """
    bom = Bom()
    bom.validate = lambda: True  # type: ignore[method-assign]
    return bom


def _host_of(ref: str) -> str | None:
    """Extract a bare host from a (possibly sanitized) source reference."""
    if not ref:
        return None
    if "://" in ref:
        try:
            host = urlsplit(ref).hostname
        except ValueError:
            return None
        return host or None
    # scp-style references, e.g. git@host:path
    if ref.startswith("git@") and ":" in ref:
        return ref[4:].split(":", 1)[0] or None
    return None


def _source_property(entry: InventoryEntry) -> str:
    kind = entry.source_kind
    ref = entry.source_ref or ""
    if kind == "editable":
        return "editable"
    if kind == "path":
        # Lock files travel across platforms, so a path recorded on Windows
        # keeps its backslash separators when the SBOM is generated
        # elsewhere; split on both or the whole absolute path leaks.
        basename = ref.rstrip("/\\").replace("\\", "/").rsplit("/", 1)[-1]
        return f"path {basename}" if basename else "path"
    host = _host_of(ref)
    return f"{kind} {host}" if host else kind


def _entry_hashes(entry: InventoryEntry) -> list[HashType]:
    hashes: list[HashType] = []
    for algo, values in sorted(usable_digests(entry.hashes).items()):
        algorithm = SUPPORTED_HASH_ALGORITHMS[algo]
        hashes.extend(
            HashType(alg=algorithm, content=digest) for digest in sorted(set(values))
        )
    return hashes


def _purl(entry: InventoryEntry) -> PackageURL | None:
    try:
        if entry.version:
            return PackageURL(type="pypi", name=entry.name, version=entry.version)
        return PackageURL(type="pypi", name=entry.name)
    except Exception:
        return None


def _component_properties(entry: InventoryEntry) -> list[Property]:
    properties = [Property(name="pipenv:source", value=_source_property(entry))]
    if entry.unverifiable:
        properties.append(
            Property(name="pipenv:evidence", value=",".join(entry.unverifiable))
        )
    return properties


def _build_component(entry: InventoryEntry, occurrence: int = 1) -> Component:
    purl = _purl(entry)
    ref = str(purl) if purl else f"pipenv:{entry.name}@{entry.version}"
    if occurrence > 1:
        ref = f"{ref}#{occurrence}"
    component = Component(
        name=entry.name,
        type=ComponentType.LIBRARY,
        version=entry.version or None,
        bom_ref=ref,
        purl=purl,
        hashes=_entry_hashes(entry),
        properties=_component_properties(entry),
    )
    return component


def build_bom(inventory: Inventory) -> Bom:
    """Build the CycloneDX ``Bom`` model for ``inventory`` (unvalidated)."""
    gap_count = sum(1 for entry in inventory.entries if entry.unverifiable)

    bom = _make_bom()
    bom.serial_number = None
    metadata = BomMetaData()
    metadata.timestamp = None
    if gap_count:
        metadata.properties = [
            Property(name="pipenv:evidence-gaps", value=str(gap_count))
        ]
    bom.metadata = metadata
    # Different sources may share a package URL, but bom-ref must be unique.
    occurrences: dict[tuple[str, str], int] = {}
    for entry in inventory.entries:
        key = (entry.name, entry.version)
        occurrences[key] = occurrences.get(key, 0) + 1
        bom.components.add(_build_component(entry, occurrences[key]))
    return bom


def generate_sbom(inventory: Inventory, *, strict: bool = False) -> str:
    """Serialize ``inventory`` as a CycloneDX 1.6 JSON document.

    Raises :class:`SbomError` (without emitting anything) when ``strict`` is
    set and the inventory has unverifiable evidence.
    """
    if strict and inventory.has_gaps:
        gaps = "; ".join(inventory.gap_report())
        raise SbomError(f"Evidence gaps under --strict: {gaps}")
    bom = build_bom(inventory)
    outputter = make_outputter(bom, OutputFormat.JSON, _SCHEMA_VERSION)
    return outputter.output_as_string(indent=2)
