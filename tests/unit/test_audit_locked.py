"""Unit tests for the explicit --lockfile audit path helpers."""

import pytest

from pipenv.routines.audit_lock import inventory_requirement_lines
from pipenv.utils.supply_chain import Inventory, InventoryEntry, SupplyChainError


def make_entry(name, version, hashes, markers=None, source_kind="index"):
    return InventoryEntry(
        name=name,
        version=version,
        source_kind=source_kind,
        source_ref="https://pypi.org/simple",
        hashes=hashes,
        wheels=[],
        sdist=None,
        markers=markers,
        categories=["default"],
    )


def make_inventory(entries):
    return Inventory(entries=entries, target={}, selected_groups=["default"])


def test_sha512_only_lock_keeps_hash_mode():
    digest = "ab" * 64
    inventory = make_inventory([make_entry("six", "1.11.0", {"sha512": [digest]})])
    lines, hashed = inventory_requirement_lines(inventory, require_hashes=True)
    assert hashed is True
    assert lines == [f"six==1.11.0 --hash=sha512:{digest}"]


def test_mixed_supported_and_unsupported_hashes_only_emits_supported():
    inventory = make_inventory(
        [make_entry("six", "1.11.0", {"sha256": ["a" * 64], "md5": ["b" * 32]})]
    )
    lines, hashed = inventory_requirement_lines(inventory, require_hashes=True)
    assert hashed is True
    assert "--hash=sha256:" + "a" * 64 in lines[0]
    assert "md5" not in lines[0]


def test_unsupported_digest_only_falls_back_to_no_hash_mode():
    inventory = make_inventory([make_entry("six", "1.11.0", {"md5": ["b" * 32]})])
    lines, hashed = inventory_requirement_lines(inventory, require_hashes=True)
    assert hashed is False
    assert "--hash" not in lines[0]


def test_unhashed_pin_fails_closed():
    inventory = make_inventory(
        [
            make_entry("six", "1.11.0", {"sha256": ["a" * 64]}),
            make_entry("tomli", "2.0.1", {}),
        ]
    )
    lines, hashed = inventory_requirement_lines(inventory, require_hashes=True)
    assert hashed is False
    assert all("--hash" not in line for line in lines)


def test_exact_version_required():
    inventory = make_inventory([make_entry("six", "^1.11.0", {"sha256": ["a" * 64]})])
    with pytest.raises(SupplyChainError):
        inventory_requirement_lines(inventory, require_hashes=False)


def test_missing_version_rejected():
    inventory = make_inventory([make_entry("six", "", {"sha256": ["a" * 64]})])
    with pytest.raises(SupplyChainError):
        inventory_requirement_lines(inventory, require_hashes=False)


def test_markers_are_preserved():
    inventory = make_inventory(
        [
            make_entry(
                "six", "1.11.0", {"sha256": ["a" * 64]}, markers="python_version < '3.12'"
            )
        ]
    )
    lines, _ = inventory_requirement_lines(inventory, require_hashes=False)
    assert "python_version < '3.12'" in lines[0]


def test_no_deps_disables_hash_mode():
    inventory = make_inventory([make_entry("six", "1.11.0", {"sha512": ["ab" * 64]})])
    lines, hashed = inventory_requirement_lines(
        inventory, require_hashes=False, no_deps=True
    )
    assert hashed is False
    assert "--hash" not in lines[0]
