"""Pipenv's installed-package graph, adapted from pipdeptree 3.1.1 (MIT).

The model, graph reversal, explicit extras and renderers are maintained here.
See LICENSE for the original copyright and permission notice.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from functools import cached_property
from importlib.metadata import Distribution, PathDistribution
from pathlib import Path

from pipenv.patched.pip._vendor.packaging.requirements import (
    InvalidRequirement,
    Requirement,
)
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name


def graph_command(python, mode, *, reverse=False):
    """Evaluate environment markers with the project's Python."""
    command = [python, str(Path(__file__).parent), mode]
    if reverse:
        command.append("--reverse")
    return command


@dataclass
class _GraphDistribution(Distribution):
    """Share one metadata parse across version, requirements and extras.

    Keep the cache on this temporary view so another build sees new installs.
    Distribution.requires still handles legacy egg-info requires.txt files.
    """

    source: PathDistribution

    @cached_property
    def metadata(self):
        return self.source.metadata

    def read_text(self, filename):
        return self.source.read_text(filename)

    def locate_file(self, path):
        return self.source.locate_file(path)


@dataclass(eq=False)
class _Package:
    name: str
    version: str
    # None for a distribution, an empty string for an unconstrained requirement.
    spec: str | None = None
    extras: frozenset[str] = frozenset()
    extra: str | None = None
    # On a reverse edge, retain the original requirement and its constraint.
    req: _Package | None = None

    @cached_property
    def key(self):
        return canonicalize_name(self.name)

    @classmethod
    def requirement(cls, req, dist, extra=None):
        return cls(
            dist.name if dist else req.name,
            dist.version if dist else "?",
            ",".join(sorted(map(str, req.specifier), reverse=True)),
            frozenset(canonicalize_name(e) for e in req.extras),
            extra,
        )

    def as_dict(self):
        data = {
            "key": self.key,
            "package_name": self.name,
            "installed_version": self.version,
        }
        if self.spec is not None:
            data["required_version"] = self.spec or "Any"
        if self.extra:
            data["extra"] = self.extra
        return data

    def render(self):
        req = self.req or self
        extra = f", extra: {req.extra}" if req.extra else ""
        if self.req:
            return f"{self.name}=={self.version} [requires: {req.name}{req.spec}{extra}]"
        return f"{self.name} [required: {self.spec or 'Any'}, installed: {self.version}{extra}]"


class PackageDAG:
    """Map distributions to requirements, or requirements to dependents."""

    def __init__(self, edges):
        self.edges = edges
        self._children = {
            node.key: sorted(children, key=lambda c: c.key)
            for node, children in edges.items()
        }

    @classmethod
    def from_pkgs(cls, pkgs, *, explicit_extras=False):
        packages = {}
        requirements = {}
        provided_extras = {}
        for package in pkgs:
            dist = (
                _GraphDistribution(package)
                if isinstance(package, PathDistribution)
                else package
            )
            try:
                info = dist.metadata
                name = info.get("Name")
            except (TypeError, FileNotFoundError):
                continue
            if not name:
                continue
            key = canonicalize_name(name)
            if key not in packages:
                packages[key] = _Package(name, dist.version)
                # Retain only graph inputs, not entire metadata descriptions.
                requirements[key] = dist.requires or ()
                if explicit_extras and "Provides-Extra" in info:
                    provided_extras[key] = info.get_all("Provides-Extra")

        edges = {pkg: [] for pkg in packages.values()}
        # Identical Requires-Dist entries (including case/separator
        # spellings of the same name) are one edge, not several. An
        # unconditional edge also subsumes an identical extra-activated
        # copy, but copies activated by different extras are distinct:
        # each extra must be able to reveal the dependency on its own.
        # Unconditional edges are all added before extra expansion, so a
        # subsuming edge is always recorded first.
        seen_edges = {key: defaultdict(set) for key in packages}

        def add_edge(parent_key, child):
            identity = (child.key, child.spec, child.extras)
            marker = canonicalize_name(child.extra) if child.extra else None
            markers = seen_edges[parent_key][identity]
            if None in markers or marker in markers:
                return False
            markers.add(marker)
            edges[packages[parent_key]].append(child)
            return True

        optional = defaultdict(list)
        pending = []
        for key in packages:
            for raw in requirements[key]:
                try:
                    req = Requirement(raw)
                except InvalidRequirement:
                    continue
                target = packages.get(canonicalize_name(req.name))
                if req.marker and not req.marker.evaluate():
                    if explicit_extras and target:
                        optional[key].append((req, target))
                    continue
                child = _Package.requirement(req, target)
                if add_edge(key, child) and explicit_extras and child.extras:
                    pending.append(child)

        # An extra can request further extras, including itself. Expand each
        # package/extra once, retaining the activating extra for traversal.
        expanded = set()
        while pending:
            child = pending.pop()
            if child.key not in optional:
                continue
            for extra in sorted(provided_extras.get(child.key, ())):
                if (
                    canonicalize_name(extra) not in child.extras
                    or (child.key, extra) in expanded
                ):
                    continue
                expanded.add((child.key, extra))
                for req, target in optional[child.key]:
                    if not req.marker.evaluate({"extra": extra}):
                        continue
                    dep = _Package.requirement(req, target, extra)
                    # One extra can specify separate bounds or request different
                    # nested extras on the same distribution; add_edge keeps
                    # those distinct while dropping identical copies.
                    if add_edge(child.key, dep) and dep.extras:
                        pending.append(dep)
        return cls(edges)

    def reverse(self):
        reversed_dag = {}
        key_index = {}
        for parent, deps in self.edges.items():
            for dep in deps:
                node = key_index.setdefault(dep.key, dep)
                reversed_dag.setdefault(node, []).append(replace(parent, req=dep))
        for parent in self._roots():
            reversed_dag[replace(parent, spec=f"=={parent.version}")] = []
        return PackageDAG(reversed_dag)

    def _roots(self):
        branches = {r.key for deps in self.edges.values() for r in deps}
        return [node for node in self.edges if node.key not in branches]

    def _display_roots(self):
        """Choose one entry per source component without adding structural roots."""
        # Kosaraju's algorithm visits strongly connected components in source
        # order. An ordinary root is a singleton with no incoming edges.
        nodes = {node.key: node for node in self.edges}
        parents = defaultdict(list)
        seen = set()
        order = []

        def visit(key):
            seen.add(key)
            for child in self._children[key]:
                if child.key not in nodes:
                    continue
                parents[child.key].append(key)
                if child.key not in seen:
                    visit(child.key)
            order.append(key)

        for key in nodes:
            if key not in seen:
                visit(key)

        while order:
            key = order.pop()
            if key not in seen:
                continue
            component = {key}
            pending = [key]
            source = True
            while pending:
                for parent in parents[pending.pop()]:
                    if parent not in seen:
                        # An earlier component already reaches this one.
                        source = False
                    elif parent not in component:
                        component.add(parent)
                        pending.append(parent)
            seen.difference_update(component)
            if source:
                root = nodes[min(component)]
                if parents[root.key]:
                    # Entering a cycle skips the incoming requirement that
                    # activated this package's optional dependencies.
                    extras = frozenset(
                        canonicalize_name(c.extra)
                        for c in self._children[root.key]
                        if c.extra
                    )
                    root = replace(root, extras=extras)
                yield root

    def _children_of(self, node):
        children = self._children.get(node.key, [])
        if node.req and node.req.extra:
            # In reverse, follow only parents that asked for this extra.
            extra = canonicalize_name(node.req.extra)
            return [c for c in children if extra in c.req.extras]
        return [
            c
            for c in children
            if not c.extra or canonicalize_name(c.extra) in node.extras
        ]

    def direct_parents(self):
        """Summarize incoming edges for outdated checks without expanding paths."""
        # Key by canonical name so parents spelling a missing package
        # with different case/separators share one entry (and its
        # combined constraints) instead of splitting it per spelling.
        # The display name stays the installed spelling when present,
        # otherwise the first spelling a parent used.
        display = {}
        versions = {}
        for node in self.edges:
            display[node.key] = node.name
            versions[node.key] = node.version
        parents = defaultdict(set)
        constraints = defaultdict(set)
        for parent, children in self.edges.items():
            for child in children:
                if child.key == parent.key:
                    continue
                # Missing dependencies still appear with installed version "?".
                display.setdefault(child.key, child.name)
                versions.setdefault(child.key, child.version)
                parents[child.key].add(parent.name)
                if child.spec:
                    constraints[child.key].add(child.spec)

        result = {}
        for key, version in versions.items():
            required = version
            if key in parents:
                required = ",".join(sorted(constraints[key])) or "Any"
            result[display[key]] = {
                "installed": version,
                "required": required,
                "parents": parents.get(key, ()),
            }
        return result

    def dependents(self):
        """Keep direct constraints for update, even in graphs with no roots.

        The public reverse JSON tree describes installed parents, so it omits
        their constraints. Walk the edges themselves before formatting instead.
        """
        reverse = self.reverse()
        installed = {pkg.key for pkg in self.edges}
        result = {}
        for node in reverse.edges:
            if node.key not in installed:
                continue
            parents = [p for p in reverse._children_of(node) if p.key != node.key]
            if not parents:
                continue
            deps = {(p.key, p.req.spec or "Any") for p in parents}
            direct = {p.key for p in parents}
            # Two incoming edges to the same package can enable different extras.
            seen = set(parents)
            while parents:
                for parent in reverse._children_of(parents.pop()):
                    if parent.key == node.key or parent in seen:
                        continue
                    seen.add(parent)
                    parents.append(parent)
                    if parent.key not in direct:
                        deps.add((parent.key, "Any"))
            result[node.key] = sorted(deps)
        return result

    def flat(self):
        return [
            {
                "package": node.as_dict(),
                "dependencies": [c.as_dict() for c in self._children[node.key]],
            }
            for node in sorted(self.edges, key=lambda p: p.key)
        ]

    def nested(self, package=None):
        def visit(node, ancestors):
            data = node.as_dict()
            if not ancestors:
                data["required_version"] = node.version
            else:
                data.setdefault("required_version", "Any")
            path = ancestors | {node.key}
            data["dependencies"] = [
                visit(c, path) for c in self._children_of(node) if c.key not in path
            ]
            return data

        nodes = self._display_roots() if package is None else self.edges
        return [
            visit(node, set())
            for node in sorted(nodes, key=lambda p: p.key)
            if package is None or node.key == canonicalize_name(package)
        ]

    def text(self, *, unicode_tree):
        def branches(node, prefix, path):
            children = [c for c in self._children_of(node) if c.key not in path]
            for child in children:
                if unicode_tree:
                    last = child is children[-1]
                    bullet = "└── " if last else "├── "
                    indent = "    " if last else "│   "
                else:
                    bullet, indent = "  - ", "  "
                yield prefix + bullet + child.render()
                yield from branches(child, prefix + indent, path | {child.key})

        for root in sorted(self._display_roots(), key=lambda p: p.key):
            yield f"{root.name}=={root.version}"
            yield from branches(root, "", {root.key})
