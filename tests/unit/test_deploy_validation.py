"""A matching Pipfile hash cannot certify unrelated lockfile edits."""

from pipenv.project import Project
from pipenv.utils.deploy_validation import lock_conflicts_with_manifest


def test_deploy_rejects_changed_sources_and_direct_package(tmp_path, monkeypatch):
    (tmp_path / "Pipfile").write_text(
        '[[source]]\nname = "trusted"\nurl = "https://trusted.example/simple"\n'
        'verify_ssl = true\n[packages]\ndemo = "<2"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    project = Project(chdir=False)
    lock = {
        "_meta": project.lockfile.meta(),
        "default": {"demo": {"version": "==1.0", "index": "trusted"}},
        "develop": {},
    }
    assert lock_conflicts_with_manifest(project, lock) is None

    lock["_meta"]["sources"][0]["url"] = "https://other.example/simple"
    assert "sources differ" in lock_conflicts_with_manifest(project, lock)
    lock["_meta"] = project.lockfile.meta()

    lock["default"]["demo"] = {
        "file": "https://other.example/demo-1.0-py3-none-any.whl",
        "hashes": ["sha256:" + "0" * 64],
    }
    assert "different locked source" in lock_conflicts_with_manifest(project, lock)

    lock["default"]["demo"] = {"version": "==2.0", "index": "trusted"}
    assert "outside its Pipfile range" in lock_conflicts_with_manifest(project, lock)
