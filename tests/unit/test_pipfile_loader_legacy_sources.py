import io

from pipenv.utils.pipfile import PipfileLoader

LEGACY_SOURCES_PIPFILE = """\
[[sources]]
name = "internal"
url = "https://internal.example.com/simple"
verify_ssl = true

[packages]
"""


def test_legacy_sources_are_exposed_as_source():
    loaded = PipfileLoader.load(io.StringIO(LEGACY_SOURCES_PIPFILE))
    source_names = [entry["name"] for entry in loaded._data["source"]]
    assert source_names == ["internal"]
    assert "sources" not in loaded._data
