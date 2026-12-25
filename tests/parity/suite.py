"""Discover fixture builders and collect both sides even when one backend fails."""

import importlib
import subprocess
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path

from tests.parity import runner
from tests.parity.cases_search import CASES as SEARCH
from tests.parity.compare import compare, replay
from tests.parity.contract import BACKENDS, CORE, EXTENDED, Builder, Outcome, select
from tests.parity.install import inspect_install
from tests.parity.report import fault, report
from tests.parity.sources import serve


def repeatability(root):
    diamond = next(b for b in SEARCH if b.id == "backtracking")
    return replace(diamond(root), id="repeatability", family="repeatability")


def discover(suite):
    builders = [Builder("repeatability", "repeatability", repeatability)]
    for path in sorted(Path(__file__).parent.glob("cases_*.py")):
        builders.extend(importlib.import_module(f"tests.parity.{path.stem}").CASES)
    selected = select(builders, suite)
    expected = CORE if suite == "core" else EXTENDED
    if {b.family for b in selected} != set(expected):
        raise ValueError("missing parity family")
    return selected


def _run(case, backend, directory, **options):
    try:
        return runner.run(case, backend, directory, **options)
    except (OSError, ValueError, subprocess.SubprocessError):
        return Outcome(backend, None, "crash")


def exercise(case, root, *, extended, candidate):
    outcomes = []
    differences = []
    for backend in BACKENDS:
        directory = root / backend
        first = _run(case, backend, directory)
        outcomes.append(first)
        if case.family == "repeatability":
            for label, path in (("warm", directory), ("cold", root / f"{backend}-cold")):
                repeated = _run(case, backend, path)
                if replay(case, first, repeated):
                    differences.append(fault(case, label, backend))
        if candidate and backend == "pure-python" and case.family in CORE:
            implicit = _run(case, backend, root / "implicit", implicit=True)
            differences.extend(replay(case, first, implicit))
        if extended and case.install and not first.failure:
            try:
                differences.extend(inspect_install(case, first))
            except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                differences.append(fault(case, "inspect", backend))
    differences.extend(compare(case, outcomes))
    # The candidate replay checks the same independent pins again.
    return outcomes, list(dict.fromkeys(differences))


def execute(builder, root, reports, *, extended, candidate):
    sources = root / "sources"
    case = builder(sources)
    with ExitStack() as stack:
        if case.failure == "artifact":
            url = stack.enter_context(serve(sources))
            case = replace(case, manifest=case.manifest.replace(sources.as_uri(), url))
        outcomes, differences = exercise(
            case, root, extended=extended, candidate=candidate
        )
    report(case, outcomes, differences, reports)
