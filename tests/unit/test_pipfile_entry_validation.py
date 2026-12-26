import pytest

from pipenv.exceptions import PipenvUsageError
from pipenv.utils.dependencies import install_req_from_pipfile
from pipenv.utils.pipfile_models import DataValidationError, PackageSpecfiers


def test_package_specifiers_accept_skip_resolver():
    PackageSpecfiers.validate({"path": ".", "editable": True, "skip_resolver": True})


def test_package_specifiers_accept_per_package_pip_args():
    PackageSpecfiers.validate(
        {
            "path": ".",
            "editable": True,
            "pip_args": ["--config-settings", "editable_mode=strict"],
        }
    )


def test_install_requirement_accepts_skip_resolver():
    _, _, requirement = install_req_from_pipfile(
        "example", {"version": "*", "skip_resolver": True}
    )

    assert requirement == "example"


def test_install_requirement_accepts_per_package_pip_args():
    _, _, requirement = install_req_from_pipfile(
        "example",
        {
            "path": ".",
            "editable": True,
            "pip_args": ["--config-settings", "editable_mode=strict"],
        },
    )

    assert requirement == "-e ."


def test_package_specifiers_reject_unrecognized_key():
    with pytest.raises(DataValidationError, match=r"Unrecognized.*commit"):
        PackageSpecfiers.validate(
            {"git": "https://example.test/repo.git", "commit": "abc"}
        )


def test_install_requirement_rejects_unrecognized_key():
    with pytest.raises(
        PipenvUsageError,
        match=r"Unrecognized option\(s\).*'example'.*commit",
    ):
        install_req_from_pipfile(
            "example",
            {"git": "https://example.test/repo.git", "commit": "abc"},
        )
