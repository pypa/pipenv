"""Pipenv's installed-package graph, adapted from pipdeptree 3.1.1 (MIT).

The model, graph reversal, explicit extras and renderers are maintained here.
See LICENSE for the original copyright and permission notice.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path

from pipenv.vendor.packaging.requirements import InvalidRequirement, Requirement
from pipenv.vendor.packaging.utils import canonicalize_name


def graph_command(python, *options):
    """Evaluate environment markers with the project's Python."""
    return [python, str(Path(__file__).parent), *options]


@dataclass(eq=False)
class DistPackage:
    project_name: str
    installed_version: str
    # On reverse edges, retain the requirement that led to this dependent.
    req: ReqPackage | None = None

    @cached_property
    def key(self):
        return canonicalize_name(self.project_name)

    def as_dict(self):
        return {
            "key": self.key,
            "package_name": self.project_name,
            "installed_version": self.installed_version,
        }

    def render(self):
        label = f"{self.project_name}=={self.installed_version}"
        if self.req is None:
            return label
        req = self.req
        return (
            f"{label} [requires: {req.project_name}{req.version_spec}{req.extra_label}]"
        )


@dataclass(eq=False)
class ReqPackage(DistPackage):
    version_spec: str = ""
    requested_extras: frozenset[str] = frozenset()
    extra: str | None = None

    @classmethod
    def from_requirement(cls, req, dist, extra=None):
        # Preserve the spelling from installed metadata and put lower bounds first.
        specs = sorted(map(str, req.specifier), reverse=True)
        return cls(
            dist.project_name if dist else req.name,
            dist.installed_version if dist else "?",
            version_spec=",".join(specs),
            requested_extras=frozenset(canonicalize_name(e) for e in req.extras),
            extra=extra,
        )

    @property
    def extra_label(self):
        return f", extra: {self.extra}" if self.extra else ""

    def as_dict(self):
        result = super().as_dict()
        result["required_version"] = self.version_spec or "Any"
        if self.extra:
            result["extra"] = self.extra
        return result

    def render(self):
        return (
            f"{self.project_name} [required: {self.version_spec or 'Any'}, "
            f"installed: {self.installed_version}{self.extra_label}]"
        )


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
        metadata = {}
        for dist in pkgs:
            try:
                name = dist.metadata.get("Name")
            except (TypeError, FileNotFoundError):
                continue
            if not name:
                continue
            key = canonicalize_name(name)
            if key not in packages:
                packages[key] = DistPackage(name, dist.version)
                metadata[key] = dist

        edges = {pkg: [] for pkg in packages.values()}
        optional = defaultdict(list)
        pending = defaultdict(set)
        for key, pkg in packages.items():
            for raw in metadata[key].requires or ():
                try:
                    req = Requirement(raw)
                except InvalidRequirement:
                    continue
                target = packages.get(canonicalize_name(req.name))
                if req.marker and not req.marker.evaluate():
                    if explicit_extras and target:
                        optional[key].append((req, target))
                    continue
                child = ReqPackage.from_requirement(req, target)
                edges[pkg].append(child)
                if explicit_extras and child.requested_extras:
                    pending[child.key].update(child.requested_extras)

        if pending:
            cls._expand_extras(packages, metadata, edges, optional, pending)
        return cls(edges)

    @staticmethod
    def _expand_extras(packages, metadata, edges, optional, pending):
        # Follow name[extra] requests transitively, once per package and extra.
        # Keep the activating extra on each edge for path-specific rendering.
        processed = defaultdict(set)
        seen_edges = set()
        while pending:
            key, extras = pending.popitem()
            wanted = extras - processed[key]
            if not wanted or key not in optional:
                continue
            processed[key].update(wanted)
            provided = metadata[key].metadata.get_all("Provides-Extra") or ()
            for extra in sorted(provided):
                if canonicalize_name(extra) not in wanted:
                    continue
                for req, target in optional[key]:
                    edge = (key, target.key, extra)
                    if edge in seen_edges or not req.marker.evaluate({"extra": extra}):
                        continue
                    seen_edges.add(edge)
                    child = ReqPackage.from_requirement(req, target, extra)
                    edges[packages[key]].append(child)
                    if child.requested_extras:
                        pending[child.key].update(child.requested_extras)

    def reverse(self):
        reversed_dag = {}
        key_index = {}
        child_keys = {r.key for deps in self.edges.values() for r in deps}
        for parent, deps in self.edges.items():
            for dep in deps:
                node = key_index.setdefault(dep.key, dep)
                reversed_dag.setdefault(node, []).append(replace(parent, req=dep))
            if parent.key not in child_keys:
                node = ReqPackage(
                    parent.project_name,
                    parent.installed_version,
                    version_spec=f"=={parent.installed_version}",
                )
                reversed_dag[node] = []
        return PackageDAG(reversed_dag)

    def nodes(self, *, roots_only=False):
        nodes = sorted(self.edges, key=lambda node: node.key)
        if roots_only:
            branches = {r.key for deps in self.edges.values() for r in deps}
            return [node for node in nodes if node.key not in branches]
        return nodes

    def children(self, node):
        children = self._children.get(node.key, [])
        if isinstance(node, ReqPackage):
            return [
                c
                for c in children
                if not isinstance(c, ReqPackage)
                or not c.extra
                or canonicalize_name(c.extra) in node.requested_extras
            ]
        if node.req and node.req.extra:
            extra = canonicalize_name(node.req.extra)
            return [c for c in children if c.req and extra in c.req.requested_extras]
        return children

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
            parents = [p for p in reverse.children(node) if p.key != node.key]
            if not parents:
                continue
            deps = {(p.key, p.req.version_spec or "Any") for p in parents}
            direct = {p.key for p in parents}
            # Two incoming edges to the same package can enable different extras.
            seen = set(parents)
            while parents:
                for parent in reverse.children(parents.pop()):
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
            for node in self.nodes()
        ]

    def nested(self, package=None):
        def visit(node, ancestors):
            data = node.as_dict()
            if not ancestors:
                data["required_version"] = node.installed_version
            else:
                data.setdefault("required_version", "Any")
            path = ancestors | {node.key}
            data["dependencies"] = [
                visit(c, path) for c in self.children(node) if c.key not in path
            ]
            return data

        nodes = self.nodes(roots_only=package is None)
        return [
            visit(node, set())
            for node in nodes
            if package is None or node.key == canonicalize_name(package)
        ]

    def text(self, encoding):
        unicode_tree = encoding in {"utf-8", "utf-16", "utf-32"}

        def branches(node, prefix, path):
            children = self.children(node)
            for child in children:
                if child.key in path:
                    continue
                if unicode_tree:
                    last = child is children[-1]
                    bullet = "└── " if last else "├── "
                    indent = "    " if last else "│   "
                else:
                    bullet, indent = "  - ", "  "
                yield prefix + bullet + child.render()
                yield from branches(child, prefix + indent, path | {child.key})

        for root in self.nodes(roots_only=True):
            yield f"{root.project_name}=={root.installed_version}"
            yield from branches(root, "", {root.key})
