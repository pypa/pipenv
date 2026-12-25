"""Use independent platform, interpreter and feature-selection expectations."""

from tests.parity.contract import Builder, Case, Pin
from tests.parity.sources import Index, digest
from tests.parity.targets import HOST


def markers(root, target=HOST):
    index = Index(root)
    children = {
        "winleaf": "sys_platform == 'win32'",
        "posixleaf": "sys_platform != 'win32'",
    }
    releases = {"1.0": "<3.13", "2.0": ">=3.13"}
    wheels = {
        version: index.wheel(
            "chosen",
            version,
            requires=[f"{name}; {expr}" for name, expr in children.items()],
            requires_python=specifier,
        )
        for version, specifier in releases.items()
    }
    leaves = {name: index.wheel(name, "1.0") for name in children}
    version, marker = (
        ("1.0", "python_version < '3.13'")
        if tuple(map(int, target.env["python_version"].split("."))) < (3, 13)
        else ("2.0", "python_version >= '3.13'")
    )
    windows = target.env["sys_platform"] == "win32"
    active, excluded = ("winleaf", "posixleaf") if windows else ("posixleaf", "winleaf")
    return Case(
        "python_platform",
        "markers",
        index.source + '[packages]\nchosen="*"\n',
        pins=(
            Pin(
                "chosen",
                version,
                hashes=(digest(wheels[version]),),
                markers=marker,
            ),
            Pin(
                active, "1.0", markers=children[active], hashes=(digest(leaves[active]),)
            ),
        ),
        forbidden=(("default", excluded),),
    )


def extras(root):
    index = Index(root)
    shared = index.wheel("shared", "1.0")
    index.wheel("shared", "2.0")
    index.wheel("unused", "1.0")
    feature = index.wheel("featureleaf", "1.0")
    package = index.wheel(
        "rootpkg",
        "1.0",
        requires=[
            "shared; extra == 'feature'",
            "featureleaf; extra == 'feature'",
            "unused; extra == 'unused'",
        ],
        extras=["feature", "unused"],
    )
    request = 'rootpkg={version="*",extras=["feature"]}\n'
    categories = ("default", "develop", "docs")
    return Case(
        "extras_groups",
        "extras",
        index.source
        + f'[packages]\nshared="<2"\n{request}[dev-packages]\n{request}[docs]\n{request}',
        pins=tuple(
            pin
            for category in categories
            for pin in (
                Pin(
                    "rootpkg",
                    "1.0",
                    category,
                    hashes=(digest(package),),
                    extras=("feature",),
                ),
                Pin("shared", "1.0", category, hashes=(digest(shared),)),
                Pin("featureleaf", "1.0", category, hashes=(digest(feature),)),
            )
        ),
        forbidden=tuple((category, "unused") for category in categories),
    )


CASES = (
    Builder("python_platform", "markers", markers),
    Builder("extras_groups", "extras", extras),
)
