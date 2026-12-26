"""Extended release selection and direct origin cases."""

from functools import partial

from tests.parity.contract import Builder, Case, Pin
from tests.parity.sources import Index, digest, git_project, project


def _policy(root, case_id, expected, spec="*", args=()):
    index = Index(root)
    wheels = {
        "1.0": index.wheel("releasepkg", "1.0"),
        "2.0rc1": index.wheel("releasepkg", "2.0rc1"),
        "3.0": index.wheel("releasepkg", "3.0", yanked="broken build"),
    }
    return Case(
        case_id,
        "policy",
        index.source + f'[packages]\nreleasepkg="{spec}"\n',
        (
            Pin(
                "releasepkg",
                expected,
                hashes=(digest(wheels[expected]),),
                index=index.name,
            ),
        ),
        args=args,
        install=(("releasepkg", expected),),
    )


def _git(root):
    repo = root / "repository"
    ref = git_project(repo, "vcsdemo")
    url = repo.as_uri()
    return Case(
        "direct_git",
        "direct",
        Index(root).source + "[packages]\n"
        f'vcsdemo = {{git="{url}",ref="{ref}",subdirectory="src"}}\n',
        (Pin("vcsdemo", git=url, ref=ref, subdirectory="src", editable=False),),
        install=(("vcsdemo", "1.0"),),
    )


def _wheel(root):
    wheel = Index(root, "downloads").wheel("wheeldemo", "1.0")
    url = wheel.as_uri()
    return Case(
        "direct_wheel",
        "direct",
        Index(root).source + f'[packages]\nwheeldemo = {{file="{url}"}}\n',
        (Pin("wheeldemo", file=url, hashes=(digest(wheel),), editable=False),),
        install=(("wheeldemo", "1.0"),),
    )


def _editable(root):
    path = project(root / "editable", "editdemo").as_posix()
    return Case(
        "direct_editable",
        "direct",
        Index(root).source + f'[packages]\neditdemo = {{path="{path}",editable=true}}\n',
        (Pin("editdemo", path=path, editable=True),),
        install=(("editdemo", "1.0"),),
    )


def _release(case_id, expected, **options):
    return Builder(
        case_id, "policy", partial(_policy, case_id=case_id, expected=expected, **options)
    )


CASES = (
    _release("policy_stable", "1.0"),
    _release("policy_prerelease", "2.0rc1", args=("--pre",)),
    _release("policy_yanked", "3.0", spec="==3.0"),
    Builder("direct_git", "direct", _git),
    Builder("direct_wheel", "direct", _wheel),
    Builder("direct_editable", "direct", _editable),
)
