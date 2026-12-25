"""Authoring templates for ``pipenv new`` / ``pipenv init --package``.

Templates live in ``pipenv/templates/<template>/`` as a static file tree.
Files are stored with a ``.tpl`` suffix (stripped at render time) so the
repository's lint/format hooks do not parse placeholder contents as Python
or TOML. The library templates store the package directory literally named
``import_name`` (e.g. ``src/import_name/__init__.py.tpl``); the renderer
renames that directory (and substitutes the token in contents) to the
requested import name.

Substitution uses plain :meth:`str.replace` chains, never ``str.format``
(TOML braces would break it) and no template engine -- there are no new
dependencies. Placeholders:

- ``{distribution_name}``
- ``{import_name}``
- ``{requires_python}``
- ``{version}``

Rendering is deterministic: paths are walked in sorted order, files are
written UTF-8 with LF newlines, and an existing non-empty destination
directory raises :class:`TemplateError` before anything is written.
"""

from pathlib import Path

from pipenv.utils.package_names import (
    DistributionNameError,
    ImportNameError,
    validate_distribution_name,
    validate_import_name,
)

TEMPLATES = ("library_setuptools", "library_hatchling", "application")

TEMPLATE_ROOT = Path(__file__).resolve().parent.parent / "templates"

_IMPORT_NAME_DIR = "import_name"
_TOKENS = ("distribution_name", "import_name", "requires_python", "version")


class TemplateError(Exception):
    """Raised when a template cannot be rendered (unknown template,
    invalid names, or a non-empty destination directory)."""


def _replace_tokens(text, mapping):
    for key, value in mapping.items():
        text = text.replace("{" + key + "}", value)
    return text


def render_template(
    template_name,
    dest_dir,
    *,
    dist_name,
    import_name,
    requires_python,
    version="0.1.0",
):
    """Render *template_name* into *dest_dir*.

    ``dest_dir`` must not exist yet or be empty; anything else raises
    :class:`TemplateError` and leaves it untouched. Returns the list of
    written paths in sorted order.
    """
    if template_name not in TEMPLATES:
        raise TemplateError(
            f"unknown template {template_name!r}; "
            f"known templates: {', '.join(TEMPLATES)}"
        )
    try:
        dist_name = validate_distribution_name(dist_name)
    except DistributionNameError as exc:
        raise TemplateError(str(exc)) from exc
    try:
        import_name = validate_import_name(import_name)
    except ImportNameError as exc:
        raise TemplateError(str(exc)) from exc
    if not isinstance(requires_python, str) or not requires_python.strip():
        raise TemplateError("requires_python must be a non-empty string")
    if not isinstance(version, str) or not version.strip():
        raise TemplateError("version must be a non-empty string")

    source_root = TEMPLATE_ROOT / template_name
    if not source_root.is_dir():
        raise TemplateError(f"template {template_name!r} is missing from {TEMPLATE_ROOT}")

    dest = Path(dest_dir)
    if dest.exists():
        if not dest.is_dir():
            raise TemplateError(f"destination {dest} exists and is not a directory")
        if any(dest.iterdir()):
            raise TemplateError(f"destination directory {dest} is not empty")
    else:
        dest.mkdir(parents=True)

    mapping = {
        "distribution_name": dist_name,
        "import_name": import_name,
        "requires_python": requires_python,
        "version": version,
    }

    written = []
    for source in sorted(source_root.rglob("*")):
        if source.is_dir():
            continue
        rel = source.relative_to(source_root)
        parts = []
        for part in rel.parts:
            part = import_name if part == _IMPORT_NAME_DIR else part
            if part.endswith(".tpl"):
                part = part[: -len(".tpl")]
            parts.append(part)
        target = dest.joinpath(*parts)
        content = source.read_text(encoding="utf-8")
        content = _replace_tokens(content, mapping)
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
        written.append(target)
    return written
