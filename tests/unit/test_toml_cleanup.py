import tomlkit

from pipenv.utils.toml import cleanup_toml


def roundtrip_description(body):
    source = (
        "[packages]\n"
        'foo = {version = "*", description = """' + body + '"""}\n'
    )
    text = tomlkit.dumps(tomlkit.parse(source))
    return tomlkit.parse(cleanup_toml(text))["packages"]["foo"]["description"]


def test_cleanup_toml_preserves_bracket_line_inside_multiline_string():
    assert (
        roundtrip_description("line one\n[not a section]\nline three")
        == "line one\n[not a section]\nline three"
    )


def test_cleanup_toml_preserves_blank_lines_inside_multiline_string():
    assert (
        roundtrip_description("line one\n\n\nline three")
        == "line one\n\n\nline three"
    )
