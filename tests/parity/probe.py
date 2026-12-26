"""Loaded as sitecustomize only in parity subprocesses."""

import os
import sys


def _local_only(event, args):
    if event == "socket.getaddrinfo":
        host = args[0]
    elif event == "socket.connect" and isinstance(args[1], tuple):
        host = args[1][0]
    else:
        return
    if host not in (None, "localhost", "127.0.0.1", "::1"):
        raise PermissionError("nonlocal parity request")


def _observe(frame, event, arg):
    # Observe entry into the implementation itself, including fallback calls.
    # Never read request arguments, URLs or credentials.
    if event == "call" and frame.f_code.co_name == "resolve":
        module = frame.f_globals.get("__name__", "")
        if module.startswith("pipenv.resolver.backends."):
            name = module.rsplit(".", 1)[-1].replace("_", "-")
            with open(os.environ["PARITY_TRACE"], "a", encoding="ascii") as trace:
                mode = "child" if "--request-file" in sys.argv else "parent"
                trace.write(f"{mode} {name}\n")


if __name__ == "sitecustomize":
    sys.addaudithook(_local_only)
    if "PARITY_TRACE" in os.environ and (
        "--request-file" in sys.argv
        or ("lock" in sys.argv and os.environ.get("PIPENV_RESOLVER_PARENT_PYTHON"))
    ):
        sys.setprofile(_observe)
