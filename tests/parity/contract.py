"""Interfaces shared by offline case builders, the CLI runner and the gate."""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Protocol

from pipenv.patched.pip._vendor.packaging.markers import default_environment

BACKENDS = ("pip", "pure-python")
CORE = ("backtracking", "unsatisfiable", "markers", "extras", "private")
EXTENDED = (*CORE, "policy", "direct", "artifacts", "repeatability")


@dataclass(frozen=True)
class Target:
    id: str
    env: Mapping[str, str]

    def __post_init__(self):
        if not self.id or not default_environment().keys() <= self.env.keys():
            raise ValueError("incomplete target")
        object.__setattr__(self, "env", MappingProxyType(dict(self.env)))


@dataclass(frozen=True)
class Pin:
    """Bare version, Pipfile.lock category and sha256-prefixed digests.

    None leaves a field unspecified in the independent expectation.
    """

    name: str
    version: str | None = None
    category: str = "default"
    hashes: tuple[str, ...] | None = None
    index: str | None = None
    markers: str | None = None
    extras: tuple[str, ...] | None = None
    git: str | None = None
    ref: str | None = None
    subdirectory: str | None = None
    path: str | None = None
    file: str | None = None
    editable: bool | None = None


@dataclass(frozen=True)
class Case:
    id: str
    family: str
    manifest: str
    pins: tuple[Pin, ...] = ()
    forbidden: tuple[tuple[str, str], ...] = ()  # category, name
    failure: str | None = None
    packages: tuple[str, ...] = ()
    previous: bytes | None = None
    args: tuple[str, ...] = ()
    install: tuple[tuple[str, str], ...] = ()  # distribution, version
    targets: tuple[Target, ...] = ()

    def __post_init__(self):
        if not re.fullmatch(r"[a-z][a-z0-9_]*", self.id) or self.family not in EXTENDED:
            raise ValueError("invalid case identity")
        if self.failure not in (None, "conflict", "artifact"):
            raise ValueError("invalid failure class")
        expectations = self.packages if self.failure else self.pins
        if not self.manifest or not expectations:
            raise ValueError("missing expectations")


@dataclass(frozen=True)
class Builder:
    id: str
    family: str
    build: Callable[[Path], Case]

    def __call__(self, root: Path) -> Case:
        root.mkdir(parents=True, exist_ok=True)
        case = self.build(root)
        if (case.id, case.family) != (self.id, self.family):
            raise ValueError("case identity changed")
        return case


def select(builders: Sequence[Builder], suite: str) -> list[Builder]:
    if suite not in ("core", "extended"):
        raise ValueError("unknown suite")
    if len({b.id for b in builders}) != len(builders):
        raise ValueError("duplicate case ID")
    return sorted(
        (b for b in builders if b.family in CORE or suite == "extended"),
        key=lambda b: b.id,
    )


@dataclass(frozen=True)
class Outcome:
    backend: str
    lock: bytes | None
    failure: str | None = None  # also allows runner faults, never expected
    packages: tuple[str, ...] = ()
    dispatched: tuple[str, ...] = ()
    root: str = ""


@dataclass(frozen=True)
class Observation:
    backend: str
    pins: tuple[Pin, ...]


@dataclass(frozen=True)
class Difference:
    case: str
    target: str
    category: str
    package: str
    field: str
    expected: str
    actual: str
    backend: str = "pair"


class Run(Protocol):
    def __call__(
        self, case: Case, backend: str, root: Path, *, implicit: bool = False
    ) -> Outcome: ...


class Compare(Protocol):
    def __call__(self, case: Case, outcomes: Sequence[Outcome]) -> list[Difference]: ...


class Report(Protocol):
    def __call__(
        self,
        case: Case,
        outcomes: Sequence[Outcome],
        differences: Sequence[Difference],
        directory: Path,
    ) -> None: ...


def example():
    case = Case("backtracking", "backtracking", "[packages]", (Pin("leaf", "1"),))
    lock = b'{"default":{"leaf":{"version":"==1"}}}'
    return (
        case,
        tuple(Outcome(b, lock, dispatched=(b,)) for b in BACKENDS),
        Outcome("pip", None, "crash"),
    )
