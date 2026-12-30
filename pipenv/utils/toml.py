import tomllib as toml
from typing import Any, TypeAlias, cast

from pipenv.utils.pipfile_models import Package, PackageCollection
from pipenv.vendor import tomlkit
from pipenv.vendor.tomlkit.container import Container, OutOfOrderTableProxy
from pipenv.vendor.tomlkit.items import AoT, Array, Bool, InlineTable, Item, String, Table
from pipenv.vendor.tomlkit.toml_document import TOMLDocument

TOML_DICT_TYPES: TypeAlias = Container | Package | PackageCollection | Table | InlineTable
TOML_DICT_OBJECTS = (Container, Package, Table, InlineTable, PackageCollection)
TOML_DICT_NAMES = [o.__class__.__name__ for o in TOML_DICT_OBJECTS]


def _scan_multiline_string_state(line, state):
    """Advance the multiline-string state across one line.

    ``state`` is the open delimiter (``\"\"\"`` or ``'''``) carried over
    from previous lines, or ``None``. Returns the state at end of line.
    Triple quotes inside comments and single-line strings do not open a
    multiline string, and escaped quotes inside a multiline basic string
    do not close it.
    """
    i = 0
    n = len(line)
    while i < n:
        if state is not None:
            if state == '"""' and line[i] == "\\":
                i += 2
                continue
            if line.startswith(state, i):
                # A run of 3-5 quotes closes the string; any quotes past
                # the first three are content, not a new string.
                quote = state[0]
                while i < n and line[i] == quote:
                    i += 1
                state = None
                continue
            i += 1
            continue
        ch = line[i]
        if ch == "#":
            break
        if line.startswith('"""', i) or line.startswith("'''", i):
            state = line[i : i + 3]
            i += 3
            continue
        if ch in "\"'":
            # Skip a single-line string so a triple quote inside it (for
            # example an escaped one) is not mistaken for a delimiter.
            i += 1
            while i < n and line[i] != ch:
                i += 2 if ch == '"' and line[i] == "\\" else 1
            i += 1
            continue
        i += 1
    return state


def cleanup_toml(tml):
    """Normalise whitespace in a serialised TOML string.

    * Collapse multiple consecutive blank lines into a single blank line,
      preserving intentional spacing (e.g. visual grouping of packages
      within a section) that the user placed in the Pipfile.
    * Ensure exactly one blank line appears before every section header
      (lines that start with ``[``).
    * Strip trailing blank lines and end the file with a single newline.

    Lines that are part of a multiline string are content, not layout:
    they are passed through untouched, so blank lines and ``[``-led lines
    inside a ``\"\"\"...\"\"\"`` or ``'''...'''`` value survive a rewrite.
    """
    lines = tml.split("\n")
    new_toml = []
    protected = []
    prev_blank = False
    state = None

    for i, line in enumerate(lines):
        in_string = state is not None
        state = _scan_multiline_string_state(line, state)
        # A line that starts or ends inside a multiline string belongs
        # to the string value; never collapse or pad around it.
        is_protected = in_string or state is not None
        is_blank = not line.strip()
        is_section_header = line.startswith("[")

        if is_blank and prev_blank and not is_protected:
            # Collapse consecutive blank lines into a single one.
            continue

        if is_section_header and i > 0 and not prev_blank and not is_protected:
            # Ensure there is exactly one blank line before every section header.
            new_toml.append("")
            protected.append(False)

        new_toml.append(line)
        protected.append(is_protected)
        prev_blank = is_blank and not is_protected

    # Remove trailing blank lines, then add exactly one newline at the end.
    while new_toml and not new_toml[-1].strip() and not protected[-1]:
        new_toml.pop()
        protected.pop()
    new_toml.append("")
    return "\n".join(new_toml)


def convert_toml_outline_tables(parsed: TOMLDocument, project) -> TOMLDocument:
    """Converts all outline tables to inline tables."""

    def convert_tomlkit_table(section):
        result: Table = tomlkit.table()
        if isinstance(section, Table):
            body = section.value._body
        elif isinstance(section, OutOfOrderTableProxy):
            body = section._internal_container._body
        else:
            assert not hasattr(section, "_body")
            body = section

        index: int = 0
        for key, value in body:
            if key is None:
                # Preserve whitespace and comment items so that blank lines
                # intentionally placed by the user within a section survive
                # a Pipfile rewrite (Table.append(None, item) is supported
                # by tomlkit's Container and does not add a dict entry).
                result.append(key, value)
                continue
            if key.is_dotted():
                # `pkg.version` and `pkg.extras` are items of their own in the
                # body: write one inline table with all fields of the package.
                if key.key not in result:
                    table = tomlkit.inline_table()
                    table.update(section[key.key])
                    result.append(key.key, table)
            elif hasattr(value, "keys") and not isinstance(value, InlineTable):
                table = tomlkit.inline_table()
                table.update(value.value)
                key.sep = " = "  # add separator because it did not exist before
                result.append(key, table)
            else:
                result.append(key, value)
            index += 1

        return result

    def convert_toml_table(section):
        result = section.copy()
        for package, value in section.items():
            if hasattr(value, "keys") and not isinstance(
                value, toml.decoder.InlineTableDict
            ):
                table = toml.TomlDecoder().get_empty_inline_table()
                table.update(value)
                result[package] = table
        return result

    is_tomlkit_parsed = isinstance(parsed, Container)
    for section in project.pipfile.get_package_categories():
        table_data = parsed.get(section, {})
        if table_data is None:
            continue
        if is_tomlkit_parsed:
            result = convert_tomlkit_table(table_data)
        else:
            result = convert_toml_table(table_data)

        parsed[section] = result
    return parsed


def tomlkit_value_to_python(toml_value: Array | AoT | TOML_DICT_TYPES | Item) -> Any:
    value_type = type(toml_value).__name__
    if (
        isinstance(toml_value, TOML_DICT_OBJECTS + (dict,))
        or value_type in TOML_DICT_NAMES
    ):
        return tomlkit_dict_to_python(toml_value)
    elif isinstance(toml_value, AoT) or value_type == "AoT":
        return [tomlkit_value_to_python(val) for val in toml_value._body]
    elif isinstance(toml_value, Array) or value_type == "Array":
        return [tomlkit_value_to_python(val) for val in list(toml_value)]
    elif isinstance(toml_value, String) or value_type == "String":
        return f"{toml_value!s}"
    elif isinstance(toml_value, Bool) or value_type == "Bool":
        return toml_value.value
    elif isinstance(toml_value, Item):
        return toml_value.value
    return toml_value


def tomlkit_dict_to_python(toml_dict: TOML_DICT_TYPES) -> dict:
    value_type = type(toml_dict).__name__
    if toml_dict is None:
        raise TypeError("Invalid type NoneType when converting toml dict to python")
    converted: Any = None
    if isinstance(toml_dict, (InlineTable, Table)) or value_type in (
        "InlineTable",
        "Table",
    ):
        converted = cast(Any, toml_dict).value
    elif isinstance(toml_dict, (Package, PackageCollection)) or value_type in (
        "Package, PackageCollection"
    ):
        converted = toml_dict._data
        if isinstance(converted, Container) or type(converted).__name__ == "Container":
            converted = converted.value
    elif isinstance(toml_dict, Container) or value_type == "Container":
        converted = toml_dict.value
    elif isinstance(toml_dict, dict):
        converted = toml_dict.copy()
    else:
        raise TypeError(
            f"Invalid type for conversion: expected Container, Dict, or Table, got {toml_dict}"
        )
    if isinstance(converted, dict):
        return {k: tomlkit_value_to_python(v) for k, v in converted.items()}
    elif isinstance(converted, (TOML_DICT_OBJECTS)) or value_type in TOML_DICT_NAMES:
        return tomlkit_dict_to_python(converted)
    return converted
