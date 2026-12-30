import queue
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from pipenv.environment import Environment
from pipenv.patched.pip._internal.req.constructors import install_req_from_line
from pipenv.routines import install
from pipenv.routines.context import RoutineContext


def _pending_install_lines(monkeypatch, environment, lines):
    project = SimpleNamespace(
        environment=environment,
        settings={"install_search_all_sources": True},
        sources=SimpleNamespace(all=[]),
    )
    pending = []
    monkeypatch.setattr(
        install,
        "batch_install_iteration",
        lambda project, ctx, dependencies, *args: pending.extend(dependencies),
    )
    install.batch_install(
        project,
        RoutineContext.from_cli(system=True),
        [(install_req_from_line(line), line) for line in lines],
        {},
        queue.Queue(),
        None,
    )
    return pending


def test_batch_install_reuses_first_distribution_but_rechecks_each_requirement(
    monkeypatch,
):
    environment = Environment()
    visits = []

    def distributions():
        for name, version in [("demo_pkg", "1"), ("demo.pkg", "2"), ("other", "1")]:
            visits.append(name)
            yield SimpleNamespace(_normalized_name=name, version=version)

    monkeypatch.setattr(environment, "get_distributions", distributions)
    vcs = "demo-pkg @ git+https://example.com/demo.git@main"
    lines = ["other==1", "Demo.Pkg==1", "demo-pkg==2", "missing", vcs, "missing"]
    assert _pending_install_lines(monkeypatch, environment, lines) == [
        "demo-pkg==2",
        "missing",
        vcs,
        "missing",
    ]
    assert visits == ["demo_pkg", "demo.pkg", "other"]


def test_batch_install_scans_lazily_and_starts_fresh_each_time(monkeypatch):
    environment = Environment()
    versions = iter(["1", "2"])

    def distributions():
        yield SimpleNamespace(_normalized_name="demo", version=next(versions))
        pytest.fail("No requirement needs a later distribution")

    monkeypatch.setattr(environment, "get_distributions", distributions)
    unnamed = "https://example.com/archive.zip"
    lines = ['ignored; python_version < "1"', unnamed, "demo==1", "demo==1"]
    assert _pending_install_lines(monkeypatch, environment, lines) == [unnamed]
    assert _pending_install_lines(monkeypatch, environment, lines) == lines[1:]


def test_batch_install_reports_missing_index_without_masking_error(monkeypatch):
    project = MagicMock()
    project.settings = {}
    project.sources.default = {"name": "missing"}
    project.environment.is_satisfied.return_value = False

    dependency = MagicMock()
    dependency.name = "example"
    dependency.markers = None

    monkeypatch.setattr(install, "get_source_list", lambda *args, **kwargs: [])

    with pytest.raises(SystemExit):
        install.batch_install(
            project,
            RoutineContext.from_cli(system=True),
            [(dependency, "example==1.0")],
            {},
            queue.Queue(maxsize=1),
            None,
        )


@pytest.mark.parametrize(
    ("source_count", "extra_pip_args"),
    [
        (2, ()),
        (1, ("--no-binary", ":all:")),
        (1, ("--target", "vendor")),
        (1, ("--report=install.json",)),
    ],
)
def test_batch_install_keeps_custom_pip_invocation_intact(
    monkeypatch, source_count, extra_pip_args
):
    project = MagicMock()
    project.settings = {}
    project.environment.is_satisfied.return_value = False
    sources = [
        {"name": f"index-{i}", "url": f"https://index-{i}.example/simple"}
        for i in range(source_count)
    ]
    project.sources.default = sources[0]
    dependency = MagicMock()
    dependency.name = "example"
    dependency.markers = None
    calls = []
    monkeypatch.setattr(install, "get_source_list", lambda *args, **kwargs: sources)
    monkeypatch.setattr(
        install,
        "batch_install_iteration",
        lambda project, ctx, dependencies, sources, procs, requirements_dir: calls.append(
            (dependencies, ctx.execution_options.extra_pip_args)
        ),
    )
    monkeypatch.setattr(
        "pipenv.utils.prefetch.prefetch_wheels",
        lambda *args, **kwargs: pytest.fail(
            "prefetch must keep the ordinary source path"
        ),
    )

    install.batch_install(
        project,
        RoutineContext.from_cli(system=True, no_deps=True, extra_pip_args=extra_pip_args),
        [(dependency, "example==1.0")],
        {"example": {"version": "==1.0", "hashes": ["sha256:abc"]}},
        queue.Queue(maxsize=1),
        None,
    )
    assert calls == [(["example==1.0"], extra_pip_args)]


@pytest.mark.parametrize("local_failure", [False, True])
def test_batch_install_uses_single_prefetched_wheel_then_falls_back(
    monkeypatch, tmp_path, local_failure
):
    project = MagicMock()
    project.settings = {}
    project.environment.is_satisfied.return_value = False
    source = {"name": "pypi", "url": "https://index.example/simple"}
    project.sources.default = source
    dependencies = []
    for name in ("covered", "other"):
        dep = MagicMock()
        dep.name = name
        dep.markers = None
        dep.link = None
        dependencies.append((dep, f"{name}==1.0"))

    prefetch_dir = tmp_path / "prefetched"
    marker = prefetch_dir / "single-wheel" / "covered"
    marker.parent.mkdir(parents=True)
    marker.touch()
    calls = []

    def fake_iteration(project, ctx, dependencies, sources, procs, requirements_dir):
        calls.append((dependencies, ctx.execution_options.extra_pip_args))
        if local_failure and "--no-index" in ctx.execution_options.extra_pip_args:
            raise install.exceptions.InstallError("covered")

    monkeypatch.setattr(install, "get_source_list", lambda *args, **kwargs: [source])
    monkeypatch.setattr(install, "batch_install_iteration", fake_iteration)
    monkeypatch.setattr(
        "pipenv.utils.prefetch.prefetch_wheels",
        lambda *args, **kwargs: str(prefetch_dir),
    )

    install.batch_install(
        project,
        RoutineContext.from_cli(system=True, no_deps=True),
        dependencies,
        {
            name: {"version": "==1.0", "hashes": ["sha256:abc"]}
            for name in ("covered", "other")
        },
        queue.Queue(maxsize=1),
        None,
    )

    assert calls[0] == (
        ["covered==1.0"],
        ("--no-index", "--find-links", str(prefetch_dir)),
    )
    assert calls[1][0] == (
        ["covered==1.0", "other==1.0"] if local_failure else ["other==1.0"]
    )
    assert "--extra-index-url" in calls[1][1]
    assert Path(prefetch_dir).exists() is False


REMOTE_REQUIREMENTS_URL = "https://example.com/requirements.txt"


def _remote_requirements_project():
    project = MagicMock()
    project.pipfile.exists = True
    project.s.PIPENV_USE_SYSTEM = False
    project.s.PIPENV_MAX_RETRIES = 0
    project.path_to.side_effect = lambda path: path
    return project


def test_install_validations_imports_remote_requirements(monkeypatch, tmp_path):
    """`pipenv install -r <url>` imports the file it downloads.

    download_file() opens the temporary file by name, which Windows refuses
    while the file is still open, and the file must still exist when
    import_requirements() reads it.
    """

    def fake_download_file(url, filename, max_retries=1):
        with open(filename, "wb") as f:
            f.write(b"six\n")

    imported = []

    def fake_import_requirements(project, r=None, dev=False, categories=None):
        with open(r, "rb") as f:
            imported.append(f.read())

    monkeypatch.setattr(install, "download_file", fake_download_file)
    monkeypatch.setattr(install, "import_requirements", fake_import_requirements)

    install.do_install_validations(
        _remote_requirements_project(),
        RoutineContext.from_cli(requirementstxt=REMOTE_REQUIREMENTS_URL),
        tmp_path,
    )

    assert imported == [b"six\n"]


def test_install_validations_reports_failed_remote_download(monkeypatch, tmp_path):
    def failing_download_file(url, filename, max_retries=1):
        raise OSError("Unable to download file")

    monkeypatch.setattr(install, "download_file", failing_download_file)

    with pytest.raises(SystemExit) as exc_info:
        install.do_install_validations(
            _remote_requirements_project(),
            RoutineContext.from_cli(requirementstxt=REMOTE_REQUIREMENTS_URL),
            tmp_path,
        )

    assert exc_info.value.code == 1
    assert list(tmp_path.iterdir()) == []
