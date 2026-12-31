"""Flag-routing tests for ``do_install`` consuming ``RoutineContext``.

Pins the T_C.5 migration: every flag the CLI passes via
``RoutineContext.from_cli`` must reach the right helper kwarg with the
right value. Helpers are mocked so the tests stay in-process and do
not touch the network / filesystem (apart from the temp-dir scaffold
that ``do_install`` creates unconditionally via ``fileutils``).

See ``docs/dev/initiative-c-design.md`` sections 2 and 6, and the
T_C.5 task description in ``docs/dev/modernization-plan.md``.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

import pytest

from pipenv.project import Project
from pipenv.routines.context import RoutineContext
from pipenv.routines.install import do_init


@pytest.fixture
def project_stub(tmp_path):
    """Minimal project stub: only attributes ``do_install`` interrogates.

    The mocked helpers below absorb everything else, so all
    ``do_install`` needs from ``project`` is settings hooks for failure
    handlers (none triggered in the happy path).
    """
    proj = mock.MagicMock()
    proj.s.PIPENV_USE_SYSTEM = False
    proj.pipfile.exists = True
    proj.lockfile.location = str(tmp_path / "Pipfile.lock")
    proj.settings.use_pylock = False
    return proj


@pytest.fixture
def patch_install_pipeline(monkeypatch):
    """Replace every helper ``do_install`` calls with a MagicMock.

    Also patches ``sys.exit`` so the routine returns normally instead of
    terminating the test process. Returns the dict of patched mocks for
    assertions.
    """
    patches: dict[str, mock.MagicMock] = {}
    for name in (
        "ensure_project",
        "do_install_validations",
        "do_init",
        "handle_new_packages",
        "do_install_dependencies",
    ):
        m = mock.MagicMock()
        # handle_new_packages historically returns (new_packages, _).
        if name == "handle_new_packages":
            m.return_value = ([], False)
        monkeypatch.setattr(f"pipenv.routines.install.{name}", m)
        patches[name] = m
    # Don't let sys.exit terminate pytest.
    monkeypatch.setattr("pipenv.routines.install.sys.exit", mock.MagicMock())
    return patches


class TestDoInstallSignature:
    """The migrated do_install has a two-parameter shape."""

    def test_signature_is_project_then_ctx(self):
        import inspect

        from pipenv.routines.install import do_install

        sig = inspect.signature(do_install)
        params = list(sig.parameters)
        assert params == ["project", "ctx"]


class TestDoInstallFlagRouting:
    """Each field of ``ctx`` routes to the expected helper kwarg."""

    def test_defaults_route_to_packages_category(
        self, project_stub, patch_install_pipeline
    ):
        from pipenv.routines.install import do_install

        ctx = RoutineContext.from_cli()
        do_install(project_stub, ctx)

        # ensure_project receives the defaults.
        ep = patch_install_pipeline["ensure_project"]
        ep_kwargs = ep.call_args.kwargs
        assert ep_kwargs["system"] is False
        assert ep_kwargs["python"] is None
        assert ep_kwargs["pypi_mirror"] is None
        assert ep_kwargs["site_packages"] is None
        assert ep_kwargs["deploy"] is False
        assert ep_kwargs["lockfile_only"] is False
        # Default category is "packages" when dev=False and user passed none.
        assert ep_kwargs["pipfile_categories"] == ["packages"]

    def test_dev_defaults_to_dev_packages_category(
        self, project_stub, patch_install_pipeline
    ):
        from pipenv.routines.install import do_install

        ctx = RoutineContext.from_cli(dev=True)
        do_install(project_stub, ctx)

        ep = patch_install_pipeline["ensure_project"]
        assert ep.call_args.kwargs["pipfile_categories"] == ["dev-packages"]

        # Post T_C.7: do_install_dependencies receives a context whose
        # package_selection carries both categories under --dev and dev=True.
        did = patch_install_pipeline["do_install_dependencies"]
        deps_ctx = did.call_args.args[1]
        assert deps_ctx.package_selection.categories == (
            "packages",
            "dev-packages",
        )
        assert deps_ctx.package_selection.dev is True

    def test_dev_installs_selected_categories_too(
        self, project_stub, patch_install_pipeline
    ):
        from pipenv.routines.install import do_install

        ctx = RoutineContext.from_cli(dev=True, categories=("dev-packages", "web"))
        do_install(project_stub, ctx)

        def categories(helper):
            helper_ctx = patch_install_pipeline[helper].call_args.args[1]
            return helper_ctx.package_selection.categories

        assert categories("do_install_dependencies") == (
            "packages",
            "dev-packages",
            "web",
        )
        # A new package must not be added to [packages].
        assert categories("handle_new_packages") == ("dev-packages", "web")

    def test_explicit_categories_override_default(
        self, project_stub, patch_install_pipeline
    ):
        from pipenv.routines.install import do_install

        ctx = RoutineContext.from_cli(categories=("custom-cat",))
        do_install(project_stub, ctx)

        ep = patch_install_pipeline["ensure_project"]
        assert ep.call_args.kwargs["pipfile_categories"] == ["custom-cat"]

    def test_target_env_fields_route_to_helpers(
        self, project_stub, patch_install_pipeline
    ):
        from pipenv.routines.install import do_install

        ctx = RoutineContext.from_cli(
            system=True,
            python="3.12",
            pypi_mirror="https://mirror.example.org/simple",
            site_packages=True,
        )
        do_install(project_stub, ctx)

        ep_kwargs = patch_install_pipeline["ensure_project"].call_args.kwargs
        assert ep_kwargs["system"] is True
        assert ep_kwargs["python"] == "3.12"
        assert ep_kwargs["pypi_mirror"] == "https://mirror.example.org/simple"
        assert ep_kwargs["site_packages"] is True

        # Post T_C.7: do_init takes (project, ctx); target_env fields
        # travel via ctx.target_env. allow_global defaults to system.
        di_ctx = patch_install_pipeline["do_init"].call_args.args[1]
        assert di_ctx.target_env.system is True
        assert di_ctx.target_env.allow_global is True
        assert di_ctx.target_env.pypi_mirror == "https://mirror.example.org/simple"

    def test_install_policy_fields_route_to_helpers(
        self, project_stub, patch_install_pipeline
    ):
        from pipenv.routines.install import do_install

        ctx = RoutineContext.from_cli(
            pre=True,
            deploy=True,
            skip_lock=True,
            ignore_pipfile=True,
        )
        do_install(project_stub, ctx)

        # ensure_project sees deploy and ignore_pipfile-as-lockfile_only.
        ep = patch_install_pipeline["ensure_project"].call_args.kwargs
        assert ep["deploy"] is True
        assert ep["lockfile_only"] is True

        # Post T_C.7: do_install_validations / do_init / do_install_dependencies
        # all take (project, ctx, ...) — every install_policy field travels
        # via ctx.install_policy.
        div_ctx = patch_install_pipeline["do_install_validations"].call_args.args[1]
        assert div_ctx.install_policy.pre is True
        assert div_ctx.install_policy.deploy is True
        assert div_ctx.install_policy.skip_lock is True
        assert div_ctx.install_policy.ignore_pipfile is True

        di_ctx = patch_install_pipeline["do_init"].call_args.args[1]
        assert di_ctx.install_policy.deploy is True
        assert di_ctx.install_policy.skip_lock is True
        assert di_ctx.install_policy.ignore_pipfile is True

        # deploy=True suppresses handle_new_packages entirely.
        assert not patch_install_pipeline["handle_new_packages"].called

        # do_install_dependencies sees skip_lock via ctx.install_policy.
        did_ctx = patch_install_pipeline["do_install_dependencies"].call_args.args[1]
        assert did_ctx.install_policy.skip_lock is True

    def test_deploy_false_runs_handle_new_packages(
        self, project_stub, patch_install_pipeline
    ):
        from pipenv.routines.install import do_install

        ctx = RoutineContext.from_cli(
            packages=("requests",),
            index="https://pypi.example.org/simple",
        )
        do_install(project_stub, ctx)

        hnp = patch_install_pipeline["handle_new_packages"]
        assert hnp.called
        # Post T_C.6: handle_new_packages takes (project, ctx, *,
        # perform_upgrades). The user-facing fields (packages, index,
        # categories) travel via ctx.
        positional = hnp.call_args.args
        assert positional[0] is project_stub
        hnp_ctx = positional[1]
        assert hnp_ctx.package_selection.packages == ("requests",)
        assert hnp_ctx.package_selection.editable_packages == ()
        assert hnp_ctx.package_selection.index == "https://pypi.example.org/simple"
        assert hnp_ctx.package_selection.categories == ("packages",)
        kwargs = hnp.call_args.kwargs
        assert kwargs["perform_upgrades"] is True  # skip_lock=False default

    def test_skip_lock_disables_upgrades_in_handle_new_packages(
        self, project_stub, patch_install_pipeline
    ):
        from pipenv.routines.install import do_install

        ctx = RoutineContext.from_cli(
            packages=("requests",),
            skip_lock=True,
        )
        do_install(project_stub, ctx)

        hnp = patch_install_pipeline["handle_new_packages"].call_args.kwargs
        assert hnp["perform_upgrades"] is False

    def test_extra_pip_args_threaded_through(self, project_stub, patch_install_pipeline):
        from pipenv.routines.install import do_install

        ctx = RoutineContext.from_cli(
            packages=("requests",),
            extra_pip_args=("--no-build-isolation",),
        )
        do_install(project_stub, ctx)

        # Post T_C.6: handle_new_packages reads extra_pip_args via ctx.
        hnp_ctx = patch_install_pipeline["handle_new_packages"].call_args.args[1]
        assert hnp_ctx.execution_options.extra_pip_args == ("--no-build-isolation",)
        # Post T_C.7: do_install_dependencies reads extra_pip_args via ctx.
        did_ctx = patch_install_pipeline["do_install_dependencies"].call_args.args[1]
        assert did_ctx.execution_options.extra_pip_args == ("--no-build-isolation",)

    def test_requirementstxt_routed_to_validations(
        self, project_stub, patch_install_pipeline
    ):
        from pipenv.routines.install import do_install

        ctx = RoutineContext.from_cli(requirementstxt="reqs.txt")
        do_install(project_stub, ctx)

        # Post T_C.7: do_install_validations takes (project, ctx, requirements_dir);
        # requirementstxt travels via ctx.package_selection.
        div_ctx = patch_install_pipeline["do_install_validations"].call_args.args[1]
        assert div_ctx.package_selection.requirementstxt == "reqs.txt"

    def test_editable_packages_are_normalised(self, project_stub, patch_install_pipeline):
        """``do_install`` runs editable paths through
        ``normalize_editable_path_for_pip`` before handing them to
        ``handle_new_packages``. The exact transform is the
        normaliser's contract; here we only assert the helper sees a
        non-empty editable list via ``ctx.package_selection``.
        """
        from pipenv.routines.install import do_install

        ctx = RoutineContext.from_cli(editable_packages=("./local-pkg",))
        do_install(project_stub, ctx)

        # Post T_C.6: editables travel via ctx.package_selection.
        hnp_ctx = patch_install_pipeline["handle_new_packages"].call_args.args[1]
        editables = hnp_ctx.package_selection.editable_packages
        assert editables  # non-empty
        assert len(editables) == 1


class TestHandleNewPackagesSignature:
    """Post T_C.6 the helper takes (project, ctx, *, perform_upgrades)."""

    def test_signature(self):
        import inspect

        from pipenv.routines.install import handle_new_packages

        sig = inspect.signature(handle_new_packages)
        params = list(sig.parameters)
        assert params == ["project", "ctx", "perform_upgrades"]
        assert sig.parameters["perform_upgrades"].kind == inspect.Parameter.KEYWORD_ONLY


class TestHandleLockfileSignature:
    """Post T_C.6 the helper takes (project, ctx)."""

    def test_signature(self):
        import inspect

        from pipenv.routines.install import handle_lockfile

        sig = inspect.signature(handle_lockfile)
        params = list(sig.parameters)
        assert params == ["project", "ctx"]


class TestDoInitSignature:
    """Post T_C.7 the helper takes (project, ctx)."""

    def test_signature(self):
        import inspect

        from pipenv.routines.install import do_init

        sig = inspect.signature(do_init)
        params = list(sig.parameters)
        assert params == ["project", "ctx"]


class TestDoInstallValidationsSignature:
    """Post T_C.7 the helper takes (project, ctx, requirements_directory)."""

    def test_signature(self):
        import inspect

        from pipenv.routines.install import do_install_validations

        sig = inspect.signature(do_install_validations)
        params = list(sig.parameters)
        assert params == ["project", "ctx", "requirements_directory"]


class TestDoInstallDependenciesSignature:
    """Post T_C.7 the helper takes (project, ctx, requirements_dir)."""

    def test_signature(self):
        import inspect

        from pipenv.routines.install import do_install_dependencies

        sig = inspect.signature(do_install_dependencies)
        params = list(sig.parameters)
        assert params == ["project", "ctx", "requirements_dir"]


class TestHandleOutdatedLockfileSignature:
    """Post T_C.7 the helper takes (project, ctx, *, old_hash, new_hash)."""

    def test_signature(self):
        import inspect

        from pipenv.routines.install import handle_outdated_lockfile

        sig = inspect.signature(handle_outdated_lockfile)
        params = list(sig.parameters)
        assert params == ["project", "ctx", "old_hash", "new_hash"]
        assert sig.parameters["old_hash"].kind == inspect.Parameter.KEYWORD_ONLY
        assert sig.parameters["new_hash"].kind == inspect.Parameter.KEYWORD_ONLY


class TestHandleMissingLockfileSignature:
    """Post T_C.7 the helper takes (project, ctx)."""

    def test_signature(self):
        import inspect

        from pipenv.routines.install import handle_missing_lockfile

        sig = inspect.signature(handle_missing_lockfile)
        params = list(sig.parameters)
        assert params == ["project", "ctx"]


class TestBatchInstallSignature:
    """Post T_C.7 the helper takes a ctx plus only data-flow args.

    Per design doc section 3, ``deps_list`` / ``lockfile_section`` / ``procs`` /
    ``requirements_dir`` / ``sequential_deps`` / ``lockfile_sources`` are batch-install bookkeeping
    and stay as direct parameters rather than going on ``RoutineContext``.
    """

    def test_signature(self):
        import inspect

        from pipenv.routines.install import batch_install

        sig = inspect.signature(batch_install)
        params = list(sig.parameters)
        assert params == [
            "project",
            "ctx",
            "deps_list",
            "lockfile_section",
            "procs",
            "requirements_dir",
            "sequential_deps",
            "lockfile_sources",
        ]
        assert sig.parameters["sequential_deps"].kind == inspect.Parameter.KEYWORD_ONLY
        assert sig.parameters["lockfile_sources"].kind == inspect.Parameter.KEYWORD_ONLY


class TestBatchInstallIterationSignature:
    """Post T_C.7 the helper takes a ctx plus only data-flow args."""

    def test_signature(self):
        import inspect

        from pipenv.routines.install import batch_install_iteration

        sig = inspect.signature(batch_install_iteration)
        params = list(sig.parameters)
        assert params == [
            "project",
            "ctx",
            "deps_to_install",
            "sources",
            "procs",
            "requirements_dir",
            "editable_project",
        ]


class TestDoInstallRestoresPipfileOnFailure:
    """A failed install puts the Pipfile back byte-for-byte."""

    @pytest.mark.parametrize(
        "failing, failure",
        [
            ("handle_new_packages", SystemExit(1)),
            ("handle_new_packages", RuntimeError("boom")),
            ("do_install_dependencies", SystemExit(1)),
            ("do_install_dependencies", KeyboardInterrupt()),
        ],
    )
    def test_failure_restores_snapshot(
        self, project_stub, patch_install_pipeline, failing, failure
    ):
        from pipenv.routines.install import do_install

        project_stub.pipfile.snapshot.return_value = b"original"
        patch_install_pipeline[failing].side_effect = failure
        with pytest.raises(type(failure)) as caught:
            do_install(project_stub, RoutineContext.from_cli(packages=("x",)))
        assert caught.value is failure
        project_stub.pipfile.restore.assert_called_once_with(b"original")

    def test_success_leaves_pipfile_alone(self, project_stub, patch_install_pipeline):
        from pipenv.routines.install import do_install

        do_install(project_stub, RoutineContext.from_cli(packages=("x",)))
        project_stub.pipfile.restore.assert_not_called()


@pytest.fixture
def install_project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PIPENV_PIPFILE", raising=False)
    return Project(chdir=False)


@pytest.mark.parametrize(
    "flags",
    [{"packages": ("x",)}, {"editable_packages": ("./x",)}],
    ids=["named", "editable"],
)
def test_failed_skip_lock_addition_restores_pipfile_without_reading_locks(
    install_project, patch_install_pipeline, flags
):
    from pipenv.routines.install import do_install

    pipfile = Path(install_project.pipfile.location)
    original = b'[pipenv]\nuse_pylock = true\npylock_name = "ci"\n'
    pipfile.write_bytes(original)

    def add_packages(*args, **kwargs):
        pipfile.write_bytes(original + b"\n[packages]\nx = '*'\n")

    patch_install_pipeline["handle_new_packages"].side_effect = add_packages
    patch_install_pipeline["do_install_dependencies"].side_effect = RuntimeError(
        "installation failed"
    )
    ctx = RoutineContext.from_cli(skip_lock=True, **flags)
    with mock.patch("pipenv.routines.install._read_lock_bytes") as read_lock_bytes:
        with pytest.raises(RuntimeError, match="installation failed"):
            do_install(install_project, ctx)

    assert pipfile.read_bytes() == original
    read_lock_bytes.assert_not_called()


@pytest.mark.parametrize("lock_before", [b'{\r\n "default": {}\r\n}', None])
@pytest.mark.parametrize("pylock_before", [b"", None])
def test_failed_addition_restores_configured_locks(
    install_project, tmp_path, patch_install_pipeline, lock_before, pylock_before
):
    from pipenv.routines.install import do_install

    pipfile = Path(install_project.pipfile.location)
    original = b'# Original\r\n[pipenv]\r\nuse_pylock = true\r\npylock_name = "ci"\r\n'
    pipfile.write_bytes(original)
    lock = tmp_path / "Pipfile.lock"
    pylock = tmp_path / "pylock.ci.toml"
    unrelated = tmp_path / "pylock.toml"
    unrelated_lock_bytes = b"# Separate lock\r\n"
    unrelated.write_bytes(unrelated_lock_bytes)
    locks = {lock: lock_before, pylock: pylock_before}
    for path, before in locks.items():
        if before is not None:
            path.write_bytes(before)

    def add_packages(*args, **kwargs):
        pipfile.write_bytes(original + b"\r\n[packages]\r\nx = '*'\r\n")
        for path in locks:
            path.write_bytes(b"new lock")

    patch_install_pipeline["handle_new_packages"].side_effect = add_packages
    patch_install_pipeline["do_install_dependencies"].side_effect = SystemExit(1)
    with pytest.raises(SystemExit) as caught:
        do_install(install_project, RoutineContext.from_cli(editable_packages=("./x",)))
    assert caught.value.code == 1
    assert pipfile.read_bytes() == original
    for path, before in locks.items():
        if before is None:
            assert not path.exists()
        else:
            assert path.read_bytes() == before
    assert unrelated.read_bytes() == unrelated_lock_bytes


def test_failed_addition_removes_first_pipfile_and_lock(
    install_project, monkeypatch, patch_install_pipeline
):
    from pipenv.routines.install import do_install

    pipfile = Path(install_project.pipfile.location)
    lock = Path(install_project.lockfile.location)
    patch_install_pipeline["ensure_project"].side_effect = lambda *args, **kwargs: (
        pipfile.write_bytes(b"[packages]\n")
    )
    patch_install_pipeline["do_init"].side_effect = do_init
    monkeypatch.setattr("pipenv.routines.install.ensure_pipfile", mock.Mock())
    monkeypatch.setattr(
        "pipenv.routines.install.do_lock",
        lambda project, ctx: lock.write_bytes(b"{}"),
    )

    def fail_install(*args, **kwargs):
        assert pipfile.is_file()
        assert lock.is_file()
        raise RuntimeError("installation failed")

    patch_install_pipeline["do_install_dependencies"].side_effect = fail_install
    with pytest.raises(RuntimeError, match="installation failed"):
        do_install(install_project, RoutineContext.from_cli(packages=("x",)))
    assert not pipfile.exists()
    assert not lock.exists()


@pytest.mark.parametrize("success", [None, SystemExit(0), SystemExit(None)])
def test_successful_addition_keeps_files(
    install_project, patch_install_pipeline, success
):
    from pipenv.routines.install import do_install

    pipfile = Path(install_project.pipfile.location)
    lock = Path(install_project.lockfile.location)
    pipfile.write_bytes(b"[packages]\n")
    lock.write_bytes(b"{}")
    new_pipfile = b"[packages]\nx = '*'\n"
    new_lock_bytes = b'{"default": {"x": {}}}'

    def install_packages(*args, **kwargs):
        pipfile.write_bytes(new_pipfile)
        lock.write_bytes(new_lock_bytes)
        if success is not None:
            raise success

    patch_install_pipeline["do_install_dependencies"].side_effect = install_packages
    ctx = RoutineContext.from_cli(packages=("x",))
    if success is None:
        do_install(install_project, ctx)
    else:
        with pytest.raises(SystemExit) as caught:
            do_install(install_project, ctx)
        assert caught.value is success
    assert pipfile.read_bytes() == new_pipfile
    assert lock.read_bytes() == new_lock_bytes


@pytest.mark.parametrize(
    "flags, failing",
    [
        ({"packages": ("x",)}, "ensure_project"),
        ({"packages": ("x",), "skip_lock": True}, "do_install_dependencies"),
        ({"deploy": True}, "do_install_dependencies"),
        ({}, "do_install_dependencies"),
    ],
)
def test_failed_install_does_not_rewrite_untouched_locks(
    install_project, tmp_path, patch_install_pipeline, flags, failing
):
    from pipenv.routines.install import do_install

    Path(install_project.pipfile.location).write_bytes(b"[pipenv]\nuse_pylock = true\n")
    locks = (Path(install_project.lockfile.location), tmp_path / "pylock.toml")
    for path in locks:
        path.write_bytes(b"original")
        os.utime(path, (1_000_000_000, 1_000_000_000))
    before = [path.stat().st_mtime_ns for path in locks]

    patch_install_pipeline[failing].side_effect = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        do_install(install_project, RoutineContext.from_cli(**flags))
    assert [path.stat().st_mtime_ns for path in locks] == before
    assert [path.read_bytes() for path in locks] == [b"original", b"original"]


@pytest.mark.parametrize("resolver", ["uv", "pure-python", None])
def test_install_forwards_resolver_to_package_update(tmp_path, monkeypatch, resolver):
    from pipenv.routines.install import handle_new_packages

    monkeypatch.chdir(tmp_path)
    (tmp_path / "Pipfile").write_text("[packages]\n")
    project = Project(chdir=False)
    ctx = RoutineContext.from_cli(packages=("six",), resolver=resolver)
    with mock.patch("pipenv.routines.update.do_update") as update:
        handle_new_packages(project, ctx, perform_upgrades=True)

    assert update.call_args.args[1].execution_options.resolver == resolver
