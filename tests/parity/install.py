"""Inspect real installations from the generated locks in their own environments."""

import json
import os
import sys
from pathlib import Path

from tests.parity.report import fault
from tests.parity.runner import command

_INVENTORY = """
import json
import importlib.metadata as metadata
print(json.dumps({
    d.name: [d.version, json.loads(d.read_text("direct_url.json") or "{}")]
    for d in metadata.distributions()
    if d.name.lower() not in {"pip", "setuptools", "wheel"}
}))
"""


def inspect_install(case, outcome):
    root = Path(outcome.root)
    code, _ = command(root, [sys.executable, "-m", "pipenv", "sync"])
    if code or (root / "Pipfile.lock").read_bytes() != outcome.lock:
        return [fault(case, "sync", outcome.backend)]
    python = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    code, output = command(root, [str(python), "-I", "-c", _INVENTORY])
    if code:
        return [fault(case, "inspect", outcome.backend)]
    installed = json.loads(output)
    if {name: item[0] for name, item in installed.items()} != dict(case.install):
        return [fault(case, "inventory", outcome.backend)]
    for pin in case.pins:
        if pin.category != "default":
            continue
        info = installed[pin.name][1]
        if pin.git:
            good = (
                info.get("url") == pin.git
                and info.get("vcs_info", {}).get("commit_id") == pin.ref
                and info.get("subdirectory") == pin.subdirectory
            )
        elif pin.file:
            good = info.get("url") == pin.file
        elif pin.path:
            good = (
                info.get("url") == Path(pin.path).as_uri()
                and info.get("dir_info", {}).get("editable") == pin.editable
            )
        else:
            # Index wheels from Index.wheel carry their fixture origin in the module.
            code, label = command(
                root,
                [
                    str(python),
                    "-I",
                    "-c",
                    "import importlib,sys; print(importlib.import_module(sys.argv[1]).ORIGIN)",
                    pin.name.replace("-", "_"),
                ],
            )
            good = not code and label.strip() == (pin.index or "local")
        if not good:
            return [fault(case, "installed_origin", outcome.backend)]
    return []
