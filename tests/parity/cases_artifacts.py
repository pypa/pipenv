"""Source identity and artifact completeness expectations from fixture bytes."""

from functools import partial

from tests.parity.contract import Builder, Case, Pin
from tests.parity.sources import Index, digest


def _private(root):
    public = Index(root, "public")
    private = Index(root, "private")
    public.wheel("shared", "1.0")
    private_hash = digest(private.wheel("shared", "1.0"))
    tool = public.wheel("devtool", "1.0", requires=["shared"])
    return Case(
        "private_index",
        "private",
        public.source
        + private.source
        + '[packages]\nshared = {version = "==1.0", index = "private"}\n'
        '[dev-packages]\ndevtool = "==1.0"\n',
        pins=(
            Pin("shared", "1.0", hashes=(private_hash,), index="private"),
            Pin("shared", "1.0", "develop", hashes=(private_hash,), index="private"),
            Pin("devtool", "1.0", "develop", hashes=(digest(tool),), index="public"),
        ),
        forbidden=(("default", "devtool"),),
        install=(("shared", "1.0"),),
    )


def _multiple(root):
    index = Index(root)
    files = [
        index.wheel("bundle", "1.0"),
        index.wheel("bundle", "1.0", tag="py3-none-win_amd64"),
        index.sdist("bundle", "1.0"),
    ]
    return Case(
        "artifact_set",
        "artifacts",
        index.source + '[packages]\nbundle = "==1.0"\n',
        pins=(Pin("bundle", "1.0", hashes=tuple(sorted(map(digest, files)))),),
    )


def _missing(root, *, existing):
    index = Index(root)
    index.wheel("bundle", "1.0")
    index.missing("bundle", "bundle-1.0.tar.gz")
    return Case(
        "artifact_existing" if existing else "artifact_absent",
        "artifacts",
        index.source.replace("verify_ssl=true", "verify_ssl=false")
        + '[packages]\nbundle = "==1.0"\n',
        failure="artifact",
        packages=("bundle",),
        previous=(
            b'{"_meta": {"hash": {"sha256":"old"}}, "default": {}, "develop": {}}\n'
            if existing
            else None
        ),
    )


CASES = (
    Builder("private_index", "private", _private),
    Builder("artifact_set", "artifacts", _multiple),
    Builder("artifact_existing", "artifacts", partial(_missing, existing=True)),
    Builder("artifact_absent", "artifacts", partial(_missing, existing=False)),
)
