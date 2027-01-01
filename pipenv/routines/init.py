"""Initialize a project in the current directory, optionally by dialog."""

import os
import shlex
import sys
from pathlib import Path

from pipenv.exceptions import RequirementsConflictError, RequirementsIndexError
from pipenv.patched.pip._vendor.packaging.requirements import (
    InvalidRequirement,
    Requirement,
)
from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name
from pipenv.patched.pip._vendor.rich.markup import escape as rich_escape
from pipenv.patched.pip._vendor.rich.prompt import Confirm, Prompt
from pipenv.utils import console, err
from pipenv.utils.internet import url_scheme


def parse_package_list(text):
    """Turn ``"requests flask>=3 'uvicorn[standard]'"`` into Pipfile entries.

    Returns ``(entries, rejected)`` where ``entries`` maps the canonical
    name to a Pipfile entry and ``rejected`` lists the tokens that are
    not plain PEP 508 requirements (URLs, paths, editables).  Those still
    work with ``pipenv install`` afterwards; they just need the full
    install machinery to build a correct Pipfile entry.
    """
    entries = {}
    rejected = []
    try:
        tokens = shlex.split(text)
    except ValueError:  # unbalanced quotes
        return entries, [text]
    for token in tokens:
        try:
            req = Requirement(token)
        except InvalidRequirement:
            rejected.append(token)
            continue
        if req.url:
            rejected.append(token)
            continue
        version = str(req.specifier) or "*"
        entry = {"version": version}
        if req.extras:
            entry["extras"] = sorted(req.extras)
        if req.marker:
            entry["markers"] = str(req.marker)
        entries[canonicalize_name(req.name)] = version if len(entry) == 1 else entry
    return entries, rejected


def _ask(question, default, interactive):
    if not interactive:
        return default
    return Prompt.ask(question, default=default, console=err)


def _confirm(question, default, interactive):
    if not interactive:
        return default
    return Confirm.ask(question, default=default, console=err)


def _ask_packages(question, interactive):
    if not interactive:
        return {}
    while True:
        entries, rejected = parse_package_list(
            Prompt.ask(question, default="", show_default=False, console=err)
        )
        if not rejected:
            return entries
        err.print(
            f"[yellow]Not a plain requirement: {rich_escape(', '.join(rejected))}.[/yellow] "
            "Add those afterwards with [bold]pipenv install[/bold]."
        )


def _install_or_discard(project, ctx, pipfile_path, do_install):
    """Run ``do_install``; if it fails, delete the Pipfile ``init`` just wrote.

    Otherwise a typo'd or nonexistent package is left in a Pipfile that
    blocks re-running ``init``.  ``do_install`` exits via ``SystemExit``
    on success too (code 0) and on lock failure (code 1), so a plain
    ``except Exception`` would miss the common failure path.
    """
    try:
        do_install(project, ctx)
    except SystemExit as exc:
        if exc.code in (None, 0):
            raise
        _discard_pipfile(pipfile_path)
        raise
    except Exception:
        _discard_pipfile(pipfile_path)
        raise


def _discard_pipfile(pipfile_path):
    pipfile_path.unlink(missing_ok=True)
    err.print(
        f"[bold red]Installation failed, so {rich_escape(str(pipfile_path))} was removed.[/bold red] "
        "Fix the problem above and run [bold]pipenv init[/bold] again."
    )


def do_project_init(project, ctx, yes=False, install=None):
    """Create a Pipfile in the current directory.

    ``yes`` accepts every default without prompting (like ``npm init -y``);
    a non-interactive stdin implies it.  ``install`` forces (True) or
    skips (False) creating the virtualenv and locking afterwards; ``None``
    asks, defaulting to *yes* interactively and *no* under ``--yes``.
    """
    from pipenv.routines.install import do_install

    interactive = not yes and sys.stdin is not None and sys.stdin.isatty()

    # Always initialise in the directory pipenv was invoked from: a Pipfile
    # found by the usual parent-directory walk (which Project() has already
    # chdir'd into) belongs to some *other* project.
    if not project.s.PIPENV_PIPFILE:
        os.chdir(project._original_dir)
        from pipenv.utils.project_formats import default_manifest, manifest_in

        directory = project._original_dir
        project.pipfile._location = str(
            manifest_in(directory) or default_manifest(directory)
        )
        project.pipfile._parsed_cache = None
        project.pipfile._name = None
    pipfile_path = Path(project.pipfile.location)
    if pipfile_path.exists():
        err.print(
            f"[bold red]A project manifest already exists at {rich_escape(str(pipfile_path))}.[/bold red] "
            "Use [bold]pipenv install[/bold] to add packages to it."
        )
        sys.exit(1)

    # ``--python`` may be an interpreter path or a bare version like
    # ``3.12``; create_pipfile only understands the former.
    python = ctx.target_env.python
    python_path = python if python and Path(python).is_file() else None
    project.create_pipfile(python=python_path)

    requirements = pipfile_path.parent / "requirements.txt"
    if requirements.is_file() and _confirm(
        f"Import packages from [bold]{requirements.name}[/bold]?", True, interactive
    ):
        from pipenv.utils.dependencies import import_requirements

        try:
            import_requirements(project, r=str(requirements), replace_default_source=True)
        except (RequirementsConflictError, RequirementsIndexError):
            pipfile_path.unlink()  # So that `pipenv init` can run again.
            raise

    data = project.pipfile.parsed
    requires = data.setdefault("requires", {})
    current = requires.get("python_version", "")
    default = python if python and not python_path else current
    chosen = _ask("Python version", default, interactive).strip()
    if chosen and chosen != current:
        requires["python_version"] = ".".join(chosen.split(".")[:2])
        if len(chosen.split(".")) > 2:
            requires["python_full_version"] = chosen
        else:
            requires.pop("python_full_version", None)

    source = data["source"][0]
    url = _ask("Package index URL", source["url"], interactive).strip()
    if url and url != source["url"]:
        source["url"] = url
        source["verify_ssl"] = url_scheme(url) == "https"

    for category, label in (("packages", "Packages"), ("dev-packages", "Dev packages")):
        entries = _ask_packages(
            f"{label} [dim](space-separated, blank for none)[/dim]", interactive
        )
        data.setdefault(category, {}).update(entries)

    project.pipfile.write_toml(data)
    console.print(f"[bold green]Created {rich_escape(str(pipfile_path))}[/bold green]")

    if install is None:
        install = interactive and _confirm(
            "Create the virtualenv and lock now?", True, interactive
        )
    if install:
        _install_or_discard(project, ctx, pipfile_path, do_install)
    else:
        console.print(
            "Run [bold]pipenv install[/bold] when you're ready to create the "
            "virtualenv and lock."
        )


# ---------------------------------------------------------------------------
# pipenv init --package
# ---------------------------------------------------------------------------

_DEFAULT_VERSION = "0.1.0"
_DEFAULT_REQUIRES_PYTHON = ">=3.11"
_BACKENDS = {
    "setuptools": ("setuptools>=68", "setuptools.build_meta"),
    "hatchling": ("hatchling", "hatchling.build"),
}


def _package_interactive(args):
    if getattr(args, "non_interactive", False):
        return False
    if getattr(args, "yes", False):
        return False
    try:
        return bool(sys.stdin.isatty())
    except Exception:
        return False


def _report_problems(problems):
    err.print("[bold red]Cannot continue with `pipenv init --package`:[/bold red]")
    for problem in problems:
        err.print(f"  - {rich_escape(str(problem))}")
    return 2


def _resolve_name(args, root, interactive, problems):
    from pipenv.utils.package_names import (
        DistributionNameError,
        validate_distribution_name,
    )

    raw = getattr(args, "name", None)
    if raw:
        try:
            return validate_distribution_name(raw)
        except DistributionNameError as exc:
            problems.append(f"--name {raw!r}: {exc}")
            return None
    basename = root.name
    try:
        return validate_distribution_name(basename)
    except DistributionNameError as exc:
        if interactive:
            value = (
                Prompt.ask("Distribution name", console=err, default="") or ""
            ).strip()
            try:
                return validate_distribution_name(value)
            except DistributionNameError as prompt_exc:
                problems.append(f"name: {prompt_exc}")
                return None
        problems.append(
            f"name: cannot derive a distribution name from directory {basename!r} "
            f"({exc}); pass --name NAME"
        )
        return None


def _resolve_requires_python(args, problems):
    raw = getattr(args, "requires_python", None)
    if raw:
        from pipenv.patched.pip._vendor.packaging.specifiers import (
            InvalidSpecifier,
            SpecifierSet,
        )

        try:
            SpecifierSet(raw)
        except (InvalidSpecifier, TypeError) as exc:
            problems.append(f"--requires-python {raw!r}: {exc}")
            return None
        return raw
    return _DEFAULT_REQUIRES_PYTHON


def _iter_candidate_packages(root):
    """Yield (display_path, import_name) for package dirs on disk."""
    from pipenv.utils.package_names import ImportNameError, validate_import_name

    candidates = []
    for base, prefix in ((root, ""), (root / "src", "src/")):
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            name = child.name
            if not child.is_dir() or name.startswith(".") or name == "__pycache__":
                continue
            try:
                validate_import_name(name)
            except ImportNameError:
                continue
            if (child / "__init__.py").is_file():
                candidates.append((prefix + name, name))
    return candidates


def _detect_layout(root, import_name):
    if (root / "src" / import_name / "__init__.py").is_file():
        return ("src", f"src/{import_name}")
    if (root / import_name / "__init__.py").is_file():
        return ("flat", import_name)
    return None


def _resolve_import_name_and_layout(args, root, name, interactive, problems):
    from pipenv.utils.package_names import (
        ImportNameError,
        derive_import_name,
        validate_import_name,
    )

    raw = getattr(args, "import_name", None)
    if raw:
        try:
            import_name = validate_import_name(raw)
        except ImportNameError as exc:
            problems.append(f"--import-name {raw!r}: {exc}")
            return None, None
    else:
        try:
            import_name = derive_import_name(name)
        except ImportNameError as exc:
            if interactive:
                value = (
                    Prompt.ask(f"Import name ({exc})", console=err, default="") or ""
                ).strip()
                try:
                    import_name = validate_import_name(value)
                except ImportNameError as prompt_exc:
                    problems.append(f"import-name: {prompt_exc}")
                    return None, None
            else:
                problems.append(
                    f"import-name: cannot derive one from {name!r}: {exc}; "
                    "pass --import-name"
                )
                return None, None

    layout = _detect_layout(root, import_name)
    if layout is not None:
        return import_name, layout
    candidates = _iter_candidate_packages(root)
    if not candidates:
        # Nothing on disk to point at; proceed without discovery config.
        return import_name, None
    listing = ", ".join(sorted(c[0] for c in candidates))
    if interactive:
        value = (
            Prompt.ask(
                f"No package matches {import_name!r} (found: {listing}); "
                "pass an import name",
                console=err,
                default="",
            )
            or ""
        ).strip()
        try:
            chosen = validate_import_name(value)
        except ImportNameError as exc:
            problems.append(f"import-name: {exc}")
            return None, None
        layout = _detect_layout(root, chosen)
        if layout is None:
            problems.append(
                f"import-name: no package directory matches {chosen!r} (found: {listing})"
            )
            return None, None
        return chosen, layout
    problems.append(
        f"import-name: no package matches {import_name!r}; found: {listing}; "
        "pass --import-name to choose one"
    )
    return None, None


def _existing_discovery_config(doc, family):
    tool = doc.get("tool") or {}
    if family == "setuptools":
        table = tool.get("setuptools")
        return bool(table) and len(table) > 0
    hatch = tool.get("hatch") or {}
    build = hatch.get("build") if isinstance(hatch, dict) else None
    targets = build.get("targets") if isinstance(build, dict) else None
    wheel = targets.get("wheel") if isinstance(targets, dict) else None
    return isinstance(wheel, dict) and "packages" in wheel


def _backend_family(build_backend):
    value = str(build_backend or "").lower()
    if value.startswith("setuptools"):
        return "setuptools"
    if value.startswith("hatchling"):
        return "hatchling"
    return None


def _make_mutator(
    *,
    name,
    version,
    requires_python,
    overwrite_project,
    add_build_system,
    backend_family,
    layout,
    discovery_action,
):
    from pipenv.vendor import tomlkit

    def mutate(doc):
        if "project" in doc:
            proj = doc["project"]
            if overwrite_project:
                proj["name"] = name
                proj["version"] = version
                proj["requires-python"] = requires_python
        else:
            proj = tomlkit.table()
            proj["name"] = name
            proj["version"] = version
            proj["requires-python"] = requires_python
            proj["dependencies"] = tomlkit.array()
            doc["project"] = proj
        if add_build_system and "build-system" not in doc:
            requires, build_backend = _BACKENDS[backend_family]
            bs = tomlkit.table()
            reqs = tomlkit.array()
            reqs.append(requires)
            bs["requires"] = reqs
            bs["build-backend"] = build_backend
            doc["build-system"] = bs
        if discovery_action == "add" and layout is not None:
            if backend_family == "setuptools":
                tool = doc.get("tool")
                if tool is None:
                    tool = tomlkit.table()
                    doc["tool"] = tool
                setuptools_table = tool.get("setuptools")
                if setuptools_table is None:
                    setuptools_table = tomlkit.table()
                    tool["setuptools"] = setuptools_table
                packages = setuptools_table.get("packages")
                if packages is None:
                    packages = tomlkit.table()
                    setuptools_table["packages"] = packages
                find = tomlkit.table()
                where = tomlkit.array()
                where.append("src")
                find["where"] = where
                packages["find"] = find
            elif backend_family == "hatchling":
                tool = doc.get("tool")
                if tool is None:
                    tool = tomlkit.table()
                    doc["tool"] = tool
                hatch = tool.get("hatch")
                if hatch is None:
                    hatch = tomlkit.table()
                    tool["hatch"] = hatch
                build = hatch.get("build")
                if build is None:
                    build = tomlkit.table()
                    hatch["build"] = build
                targets = build.get("targets")
                if targets is None:
                    targets = tomlkit.table()
                    build["targets"] = targets
                wheel = targets.get("wheel")
                if wheel is None:
                    wheel = tomlkit.table()
                    targets["wheel"] = wheel
                packages = tomlkit.array()
                packages.append(layout[1])
                wheel["packages"] = packages
        return doc

    return mutate


def _discovery_decision(doc, backend_family, layout):
    """Decide whether to add build-discovery configuration.

    Returns ``(action, note)`` where action is ``"add"`` or ``None`` and
    ``note`` is a human-readable explanation to show the user (or None).
    """
    if layout is None:
        return None, "no package layout detected; skipping build discovery configuration"
    if backend_family == "setuptools":
        if layout[0] != "src":
            return None, "flat layout; no discovery configuration needed for setuptools"
        if _existing_discovery_config(doc, "setuptools"):
            return None, "existing [tool.setuptools] configuration kept as-is"
        return "add", None
    if backend_family == "hatchling":
        if _existing_discovery_config(doc, "hatchling"):
            return None, "existing [tool.hatch.build.targets.wheel] packages kept as-is"
        return "add", None
    label = backend_family or "unknown"
    return None, f"backend '{label}': no discovery configuration added"


def _canonical(value):
    from pipenv.patched.pip._vendor.packaging.utils import canonicalize_name

    try:
        return canonicalize_name(str(value))
    except Exception:
        return str(value)


def _project_matches(proj, name, version, requires_python):
    from pipenv.patched.pip._vendor.packaging.specifiers import (
        InvalidSpecifier,
        SpecifierSet,
    )
    from pipenv.patched.pip._vendor.packaging.version import (
        InvalidVersion,
        Version,
    )

    if proj is None:
        return False
    if _canonical(proj.get("name", "")) != name:
        return False
    try:
        if Version(str(proj.get("version", ""))) != Version(version):
            return False
    except InvalidVersion:
        return False
    try:
        if SpecifierSet(str(proj.get("requires-python", ""))) != SpecifierSet(
            requires_python
        ):
            return False
    except (InvalidSpecifier, TypeError):
        return False
    return True


def _copy_table(table):
    from pipenv.vendor import tomlkit

    new = tomlkit.table()
    for key, value in table.items():
        new[key] = value
    return new


def _project_snippet(table):
    from pipenv.vendor import tomlkit

    doc = tomlkit.document()
    doc["project"] = _copy_table(table)
    return tomlkit.dumps(doc)


def _proposed_project_snippet(existing, name, version, requires_python):
    from pipenv.vendor import tomlkit

    proposed = _copy_table(existing)
    proposed["name"] = name
    proposed["version"] = version
    proposed["requires-python"] = requires_python
    doc = tomlkit.document()
    doc["project"] = proposed
    return tomlkit.dumps(doc)


def _normalize_newlines(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _render(old_text, mutator):
    from pipenv.vendor import tomlkit

    doc = tomlkit.parse(_normalize_newlines(old_text))
    new_doc = mutator(doc)
    new_doc = new_doc if new_doc is not None else doc
    rendered = tomlkit.dumps(new_doc)
    return rendered if rendered.endswith("\n") else rendered + "\n"


def _diff(old_text, new_text, old_label, new_label):
    from pipenv.utils.toml_edit import unified_diff

    return unified_diff(_normalize_newlines(old_text), new_text, old_label, new_label)


def do_package_init(args, state=None):
    """Entry point for ``pipenv init --package``."""
    from pipenv.utils import toml_edit

    root = Path.cwd()
    pyproject = root / "pyproject.toml"
    pipfile = root / "Pipfile"
    interactive = _package_interactive(args)

    problems = []
    name = _resolve_name(args, root, interactive, problems)
    requires_python = _resolve_requires_python(args, problems)
    if name is not None:
        _, layout = _resolve_import_name_and_layout(
            args, root, name, interactive, problems
        )
    else:
        layout = None
    if problems:
        return _report_problems(problems)

    from pipenv.vendor import tomlkit

    existed = pyproject.is_file()
    existed_nonempty = existed and pyproject.stat().st_size > 0
    old_text = pyproject.read_text(encoding="utf-8-sig") if existed else ""
    try:
        doc = tomlkit.parse(_normalize_newlines(old_text))
    except Exception as exc:
        err.print(f"Cannot parse {pyproject}: {exc}")
        return 2

    project = doc.get("project")
    has_project = project is not None
    has_build_system = "build-system" in doc
    existing_backend = None
    if has_build_system:
        try:
            existing_backend = str(doc["build-system"].get("build-backend") or "") or None
        except Exception:
            existing_backend = None
    from_backend_family = _backend_family(existing_backend)
    requested_backend = getattr(args, "backend", None)

    if has_build_system:
        backend_family = from_backend_family
        add_build_system = False
        backend_note = f"backend kept: {existing_backend}"
        if requested_backend and requested_backend != backend_family:
            backend_note += f" (--backend {requested_backend} ignored)"
    else:
        backend_family = requested_backend or "setuptools"
        add_build_system = True
        _, build_backend = _BACKENDS[backend_family]
        backend_note = f"backend: {backend_family} (added: {build_backend})"

    discovery_action, discovery_note = _discovery_decision(doc, backend_family, layout)

    # --- case: [project] already present -----------------------------------
    overwrite_project = False
    if has_project:
        if _project_matches(project, name, _DEFAULT_VERSION, requires_python):
            console.print("already a package; nothing to do")
            return 0
        existing_snippet = _project_snippet(project)
        proposed_snippet = _proposed_project_snippet(
            project, name, _DEFAULT_VERSION, requires_python
        )
        if existing_snippet != proposed_snippet:
            print(
                _diff(
                    existing_snippet,
                    proposed_snippet,
                    f"{pyproject} (existing)",
                    f"{pyproject} (proposed)",
                )
            )
        if interactive:
            if not Confirm.ask(
                "Apply these changes to [project]?", default=True, console=err
            ):
                err.print("Aborted; no changes made.")
                return 2
            overwrite_project = True
        elif getattr(args, "yes", False):
            overwrite_project = True
        else:
            err.print(
                "Refusing to modify an existing [project] table without "
                "confirmation; pass --yes to accept the proposed changes."
            )
            return 2

    mutator = _make_mutator(
        name=name,
        version=_DEFAULT_VERSION,
        requires_python=requires_python,
        overwrite_project=overwrite_project,
        add_build_system=add_build_system,
        backend_family=backend_family,
        layout=layout,
        discovery_action=discovery_action,
    )

    new_text = _render(old_text, mutator)
    diff_text = _diff(
        old_text,
        new_text,
        str(pyproject) if existed else "/dev/null",
        str(pyproject),
    )
    print(diff_text)

    pipfile_present = pipfile.is_file()
    pipfile_note = (
        "Pipfile remains the dependency-edit target: yes"
        if pipfile_present
        else "Pipfile remains the dependency-edit target: no (no Pipfile present)"
    )
    print(f"{'Update' if existed_nonempty else 'Create'} {pyproject}")
    print(f"  {backend_note}")
    layout_note = (
        f"layout: {layout[1]} ({layout[0]} layout)"
        if layout is not None
        else "layout: none detected"
    )
    print(f"  {layout_note}")
    if discovery_note:
        print(f"  note: {discovery_note}")
    print(f"  {pipfile_note}")
    if pipfile_present:
        print(
            "  [project] carries distribution metadata only; "
            "no pins are copied from the Pipfile or [dependency-groups]"
        )

    if interactive:
        if not Confirm.ask("Apply these changes?", default=True, console=err):
            err.print("Aborted; no changes made.")
            return 2

    staged = toml_edit.stage([pyproject])
    try:
        if not existed:
            pyproject.touch()
        toml_edit.edit_toml(pyproject, mutator)
    except Exception as exc:
        staged.rollback()
        err.print(f"Failed to write {pyproject}: {exc}")
        return 1
    staged.commit()

    verb = "Updated" if existed_nonempty else "Created"
    console.print(f"[bold green]{verb} {rich_escape(str(pyproject))}[/bold green]")
    console.print(f"  {backend_note}")
    console.print(f"  {layout_note}")
    if discovery_note:
        console.print(f"  note: {discovery_note}")
    console.print(f"  {pipfile_note}")
    if pipfile_present:
        console.print(
            "  \\[project] carries distribution metadata only; "
            "no pins are copied from the Pipfile or \\[dependency-groups]"
        )
    return 0
