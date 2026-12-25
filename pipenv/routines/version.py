"""Stub for ``pipenv version``.

This module is a placeholder so the CLI can dispatch to the routine. The real
implementation lands with the ``version`` routine task (see the authoring
plan, T11). It is not available in this installation yet.
"""

import sys


def do_version(args, state):
    """Stub entry point for ``pipenv version``.

    Prints a not-available notice to stderr and returns 1. Replaced by the
    real version routine in T11.
    """
    print(
        "pipenv version is not available in this installation yet (routine not implemented).",
        file=sys.stderr,
    )
    return 1
