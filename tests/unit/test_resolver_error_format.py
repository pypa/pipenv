"""Regression tests for ``_format_resolution_error`` (#7192).

The pip-path formatter must name the package pip identified, keep a
generic fallback for blank details, and leave ordinary installation
errors and chained resolution conflicts intact. All offline.
"""

from __future__ import annotations

from types import SimpleNamespace

from pipenv.patched.pip._internal.exceptions import (
    InstallationError,
    MetadataGenerationFailed,
)
from pipenv.utils.resolver import _format_resolution_error


def test_metadata_failure_names_the_package():
    error = MetadataGenerationFailed(package_details="demo-1.2")
    message = _format_resolution_error(error)
    assert message.splitlines()[0] == "Metadata generation failed for demo-1.2."
    assert "--verbose" in message


def test_metadata_failure_blank_detail_keeps_generic_fallback():
    for detail in ("", "   "):
        error = MetadataGenerationFailed(package_details=detail)
        message = _format_resolution_error(error)
        assert message.splitlines()[0] == "Metadata generation failed for a package."


def test_metadata_failure_detail_markup_stays_literal():
    import io

    from pipenv.exceptions import ResolutionFailure

    error = MetadataGenerationFailed(package_details="[red]demo[/red]")
    message = _format_resolution_error(error)
    # pip escapes the detail for Rich and ResolutionFailure escapes the
    # whole message again; the formatter returns plain text so the final
    # rendered output shows the brackets literally, with no backslashes.
    assert message.splitlines()[0] == ("Metadata generation failed for [red]demo[/red].")
    out = io.StringIO()
    ResolutionFailure(message).show(file=out)
    rendered = out.getvalue()
    assert "[red]demo[/red]" in rendered
    assert r"\[red]" not in rendered


def test_metadata_failure_link_keeps_only_safe_filename():
    from pipenv.patched.pip._internal.models.link import Link

    link = Link(
        "https://user:secret@example.org/path/demo-1.2.tar.gz?download=example#section"
    )
    error = MetadataGenerationFailed(package_details=f"from {link}")
    message = _format_resolution_error(error)
    assert message.splitlines()[0] == ("Metadata generation failed for demo-1.2.tar.gz.")
    for leaked in ("user", "secret", "download=example", "section", "for from"):
        assert leaked not in message


def test_metadata_failure_link_without_filename_falls_back():
    error = MetadataGenerationFailed(
        package_details="from https://example.org/?token=example#section"
    )
    message = _format_resolution_error(error)
    assert message.splitlines()[0] == "Metadata generation failed for a package."
    assert "token" not in message


def test_ordinary_installation_error_keeps_its_message():
    error = InstallationError("No matching distribution found for demo")
    assert _format_resolution_error(error) == ("No matching distribution found for demo")


def test_chained_conflict_names_request_and_parent():
    from pipenv.patched.pip._vendor.resolvelib import ResolutionImpossible
    from pipenv.patched.pip._vendor.resolvelib.structs import (
        RequirementInformation,
    )

    def requirement(text):
        return SimpleNamespace(format_for_error=lambda: text)

    causes = [
        RequirementInformation(requirement=requirement("demo<2"), parent=None),
        RequirementInformation(
            requirement=requirement("demo>=2"),
            parent=SimpleNamespace(name="parentpkg", version="1.0"),
        ),
    ]
    error = InstallationError("Resolution impossible")
    error.__cause__ = ResolutionImpossible(causes)
    message = _format_resolution_error(error)
    assert "The user requested demo<2" in message
    assert "parentpkg 1.0 depends on demo>=2" in message
