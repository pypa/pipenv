from types import SimpleNamespace
from unittest import mock

import pytest

from pipenv.patched.pip._vendor.packaging.version import Version
from pipenv.routines.outdated import _get_lockfile_entry_version, do_outdated


def test_get_lockfile_entry_version_uses_version_key():
    assert _get_lockfile_entry_version({"version": "==1.2.3"}) == Version("1.2.3")


def test_get_lockfile_entry_version_parses_wheel_file_path():
    lockfile_entry = {"file": "/tmp/wheels/ibm_db_sa_py3-0.3.1.post1-py3-none-any.whl"}
    assert _get_lockfile_entry_version(lockfile_entry) == Version("0.3.1.post1")


def test_get_lockfile_entry_version_parses_sdist_file_path():
    lockfile_entry = {"file": "/tmp/packages/ibm-db-sa-py3-0.3.1.post1.tar.gz"}
    assert _get_lockfile_entry_version(lockfile_entry) == Version("0.3.1.post1")


@pytest.mark.parametrize(
    "url",
    [
        "https://example.org/demo-1.2.3-py3-none-any.whl?download=1",
        "https://example.org/demo-1.2.3.tar.gz#sha256=abcd",
    ],
)
def test_get_lockfile_entry_version_parses_archive_urls(url):
    assert _get_lockfile_entry_version({"file": url}) == Version("1.2.3")


def test_get_lockfile_entry_version_returns_none_without_resolved_version():
    assert _get_lockfile_entry_version({"file": "/tmp/packages/local-package"}) is None


def test_skipped_update_message_names_the_required_version():
    project = mock.MagicMock()
    project.environment.get_installed_packages.return_value = [
        SimpleNamespace(name="requests", version="2.0.0")
    ]
    project.environment.get_outdated_packages.return_value = [
        SimpleNamespace(name="requests", version="2.0.0", latest_version="3.0.0")
    ]
    project.environment.reverse_dependencies.return_value = {
        "requests": {"required": ">=1.0,<3"}
    }
    project.pipfile.get_package_categories.return_value = ["default"]
    project.pipfile.get_package_name.return_value = "requests"
    project.pipfile.get_section.return_value = {"requests": "==2.0.0"}
    lockfile = {"default": {"requests": {"version": "==2.0.0"}}}

    with (
        mock.patch("pipenv.routines.outdated.do_lock", return_value=lockfile),
        mock.patch("pipenv.routines.outdated.err") as err,
        mock.patch("pipenv.routines.outdated.console"),
    ):
        with pytest.raises(SystemExit):
            do_outdated(project)

    message = err.print.call_args.args[0]
    assert ">=1.0,<3 required" in message
    assert "{rdeps" not in message


def test_package_with_local_version_is_up_to_date():
    project = mock.MagicMock()
    project.environment.get_installed_packages.return_value = [
        SimpleNamespace(name="torch", version="2.1.0+cu118")
    ]
    project.environment.get_outdated_packages.return_value = []
    project.environment.reverse_dependencies.return_value = {}
    project.pipfile.get_package_categories.return_value = ["default"]
    lockfile = {"default": {"torch": {"version": "==2.1.0+cu118"}}}

    with (
        mock.patch("pipenv.routines.outdated.do_lock", return_value=lockfile),
        mock.patch("pipenv.routines.outdated.console") as console,
    ):
        with pytest.raises(SystemExit) as exc_info:
            do_outdated(project)

    assert not exc_info.value.code
    assert "up to date" in console.print.call_args.args[0]


def test_outdated_uses_direct_parents_without_rendering_paths():
    from pipenv.environment import Environment
    from pipenv.utils.dependency_tree import PackageDAG

    env = Environment.__new__(Environment)
    env.get_installed_packages = lambda: [
        SimpleNamespace(metadata={"Name": name}, version="1.0", requires=requires)
        for name, requires in (("a", ["b"]), ("b", ["c<3"]), ("c", []))
    ]
    with mock.patch.object(PackageDAG, "nested", side_effect=AssertionError):
        reverse = env.reverse_dependencies()
    assert reverse["c"]["parents"] == {"b"}
    assert reverse["c"]["required"] == "<3"


@pytest.mark.parametrize(
    "pre, project_pre", [(True, False), (False, True), (False, False)]
)
def test_outdated_uses_same_policy_for_discovery_and_lock(pre, project_pre):
    project = mock.MagicMock()
    project.settings = {"allow_prereleases": project_pre}
    with mock.patch("pipenv.routines.outdated.do_lock") as lock:
        with pytest.raises(SystemExit):
            do_outdated(project, pre=pre)
    expected = pre or project_pre
    project.environment.get_outdated_packages.assert_called_once_with(pre=expected)
    assert lock.call_args.args[1].install_policy.pre is expected


@pytest.mark.parametrize(
    "pre, package, versions, expected",
    [
        (False, None, ["2.0rc1"], None),
        (True, None, ["2.0rc1"], "2.0rc1"),
        (False, None, ["1.1", "2.0rc1"], "1.1"),
        (True, None, ["1.1", "2.0rc1"], "2.0rc1"),
        (False, "my-pkg", ["1.1", "2.0rc1"], "2.0rc1"),
        (False, "other", ["1.1", "2.0rc1"], "1.1"),
        (True, None, [], None),
    ],
)
def test_outdated_candidate_policy(
    monkeypatch, tmp_path, pre, package, versions, expected
):
    from pipenv.environment import Environment
    from pipenv.patched.pip._internal.index.package_finder import PackageFinder
    from pipenv.patched.pip._internal.models.candidate import InstallationCandidate
    from pipenv.patched.pip._internal.models.link import Link

    if package:
        monkeypatch.setenv("PIP_ALL_RELEASES", package)
    env = Environment.__new__(Environment)
    env.pipfile = {}
    env.sources = [{"name": "test", "url": tmp_path.as_uri(), "verify_ssl": True}]
    env.project = SimpleNamespace(
        s=SimpleNamespace(PIPENV_CACHE_DIR=str(tmp_path), PIPENV_KEYRING_PROVIDER=None)
    )
    env.get_installed_packages = lambda: [
        SimpleNamespace(_normalized_name="my_pkg", version="1.0")
    ]
    candidates = [
        InstallationCandidate("my_pkg", version, Link(f"file:///my_pkg-{version}.tar.gz"))
        for version in versions
    ]
    with mock.patch.object(PackageFinder, "find_all_candidates", return_value=candidates):
        outdated = env.get_outdated_packages(pre=pre)
    assert [str(pkg.latest_version) for pkg in outdated] == (
        [expected] if expected else []
    )
