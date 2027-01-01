import pytest

from pipenv.exceptions import ResolutionFailure
from pipenv.routines import update


def _resolver(names, rejected, calls):
    def resolve(packages, constraints):
        calls.append(constraints)
        if rejected & constraints.keys():
            raise ResolutionFailure("conflict")
        return {name: constraints.get(name, {"version": "==2"}) for name in names}

    return resolve


def _retain(names, rejected):
    calls = []
    result = update._retain_pins(
        _resolver(names, rejected, calls),
        dict.fromkeys(names, "*"),
        {name: {"version": "==2"} for name in names},
        {},
        {name: {"version": "==1"} for name in names},
    )
    return {name for name in names if result[name]["version"] == "==1"}, len(calls)


def test_only_rejected_pin_is_released():
    names = [f"p{number:02}" for number in range(50)]
    kept, calls = _retain(names, {"p20"})
    assert kept == set(names) - {"p20"}
    assert calls < update._MAX_RETAIN_ATTEMPTS


def test_attempts_are_limited(capsys):
    names = [f"p{number:03}" for number in range(200)]
    rejected = set(names[1::5])
    kept, calls = _retain(names, rejected)
    assert calls == update._MAX_RETAIN_ATTEMPTS
    # What was accepted before the limit stays.
    assert kept
    assert not kept & rejected
    assert "Not trying to keep the rest" in capsys.readouterr().err


def test_explicit_names_include_vcs_arguments():
    requested = {
        "My_Package": {"git": "https://example.com/repo.git"},
        "parent": {"my-package": "*"},
    }
    args = ["-e git+https://example.com/repo.git#egg=my-package"]
    names = update._get_explicit_names(args, requested)
    assert "my-package" in names
    assert "parent" not in names


def test_explicit_commit_is_not_replaced_by_the_locked_one(monkeypatch):
    monkeypatch.setattr(
        update, "_list_git_refs", lambda url: {"refs/heads/deadbeef": "b" * 40}
    )
    url = "https://example.com/repo.git"
    old = {"pkg": {"git": url, "ref": "a" * 40}}

    def preferred(ref):
        return update._get_preferred_pins({"Pkg": {"git": url, "ref": ref}}, old, set())

    assert preferred("main") == preferred("deadbeef") == {"pkg": {"ref": "a" * 40}}
    assert preferred("b" * 40) == preferred("bbbbbbb") == {}
    monkeypatch.setattr(update, "_list_git_refs", lambda url: None)
    assert preferred("deadbeef") == {}


def test_unresolved_category_accepts_matching_commit_prefix(monkeypatch):
    monkeypatch.setattr(update, "_list_git_refs", lambda url: {})
    url = "https://example.com/repo.git"
    locked = {"pkg": {"git": url, "ref": "a" * 40}}

    def unlocked(ref):
        return update._get_unlocked_entries(
            None, {"Pkg": {"git": url, "ref": ref}}, locked, default={}
        )

    assert not unlocked("A" * 8)
    assert not unlocked("main")
    assert unlocked("b" * 8) == {"Pkg"}


@pytest.mark.parametrize(
    "ref, edited",
    [
        ("20240101", False),
        ("20240202", True),
        ("c" * 40, False),
        ("d" * 40, True),
        ("deadbeef", False),
        ("e" * 40, True),
    ],
    ids=["tag", "other-tag", "tag-hash", "other-tag-hash", "branch", "commit"],
)
def test_ref_that_looks_like_a_commit_is_looked_up(monkeypatch, ref, edited):
    refs = {
        "refs/heads/deadbeef": "b" * 40,
        "refs/tags/20240101": "a" * 40,
        "refs/tags/20240202": "d" * 40,
        "refs/tags/20240202^{}": "b" * 40,
        "refs/tags/v1": "c" * 40,
        "refs/tags/v1^{}": "a" * 40,
    }
    monkeypatch.setattr(update, "_list_git_refs", lambda url: refs)
    entry = {"git": "https://example.com/repo.git", "ref": ref}
    assert update._is_edited_commit(entry, "a" * 40) is edited


def test_only_a_full_hash_is_certain_without_the_repository(monkeypatch, tmp_path):
    entry = {"git": (tmp_path / "missing").as_uri()}
    assert update._list_git_refs(entry["git"]) is None
    assert not update._is_edited_commit({**entry, "ref": "20240101"}, "a" * 40)
    assert update._is_edited_commit({**entry, "ref": "b" * 40}, "a" * 40)


def test_moved_branch_with_a_hexadecimal_name_is_not_an_edit(monkeypatch):
    monkeypatch.setattr(
        update, "_list_git_refs", lambda url: {"refs/heads/deadbeef": "b" * 40}
    )
    url = "https://example.com/repo.git"
    locked = {"pkg": {"git": url, "ref": "a" * 40}}
    resolved = {"pkg": {"git": url, "ref": "b" * 40}}

    def unlocked(ref):
        return update._get_unlocked_entries(
            None, {"Pkg": {"git": url, "ref": ref}}, locked, default={}, resolved=resolved
        )

    assert not unlocked("deadbeef")
    assert unlocked("b" * 8) == unlocked("b" * 40) == {"Pkg"}


@pytest.mark.parametrize("ref", ["main", "deadbeef"])
def test_changed_git_repository_is_stale_even_at_the_same_commit(ref):
    locked = {"pkg": {"git": "https://example.com/old.git", "ref": "a" * 40}}
    url = "https://example.com/new.git"
    entries = {"pkg": {"git": url, "ref": ref}}
    resolved = {"pkg": {"git": url, "ref": "a" * 40}}
    for solution in (None, resolved):
        assert update._get_unlocked_entries(
            None, entries, locked, default={}, resolved=solution
        ) == {"pkg"}
