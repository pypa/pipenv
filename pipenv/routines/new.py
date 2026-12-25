"""Stub for ``pipenv new``.

This module is a placeholder so the CLI can dispatch to the routine. The real
implementation lands with the ``new`` routine task (see the authoring plan,
T8). It is not available in this installation yet.
"""

import sys


def do_new(args, state):
    """Stub entry point for ``pipenv new``.

    Prints a not-available notice to stderr and returns 1. Replaced by the
    real scaffolding routine in T8.
    """
    print(
        "pipenv new is not available in this installation yet (routine not implemented).",
        file=sys.stderr,
    )
    return 1
