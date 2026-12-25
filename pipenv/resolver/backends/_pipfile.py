"""Pipfile-only context shared by resolver backends."""


def pipfile_context(category: str) -> tuple[dict, dict]:
    """Best-effort read of the project's Pipfile, mirroring what the pip
    backend's ``Resolver.create`` reads inside the resolver subprocess.

    Returns ``(entries, foreign_pins)``: the Pipfile entries of
    ``category`` (for ``editable`` / ``file`` / ``path`` /
    ``skip_resolver`` details the wire spec doesn't carry), and, for
    non-default categories, the ``index`` pins declared in *other*
    categories so their transitive use resolves from the right index.
    """
    try:
        from pipenv.project import Project

        project = Project(chdir=False)
        if not project.pipfile.exists:
            return {}, {}
        pipfile = project.pipfile
        entries = dict(pipfile.get_section(category) or {})
        foreign: dict[str, str] = {}
        if category and category != "packages":
            for other in pipfile.get_package_categories():
                if other == category:
                    continue
                for name, entry in (pipfile.get_section(other) or {}).items():
                    if isinstance(entry, dict) and entry.get("index"):
                        foreign.setdefault(name, entry["index"])
        return entries, foreign
    except Exception:  # noqa: BLE001 — no project on disk → spec-only
        return {}, {}
