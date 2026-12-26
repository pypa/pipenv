import zipfile


def write_wheel(directory, name, version, *, requires=(), extras=()):
    """Write a minimal importable wheel and return its path."""
    directory.mkdir(parents=True, exist_ok=True)
    module = name.replace("-", "_")
    wheel = directory / f"{module}-{version}-py3-none-any.whl"
    dist_info = f"{module}-{version}.dist-info"
    metadata = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
    metadata += "".join(f"Provides-Extra: {extra}\n" for extra in extras)
    metadata += "".join(f"Requires-Dist: {requirement}\n" for requirement in requires)
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(f"{module}.py", "")
        archive.writestr(f"{dist_info}/METADATA", metadata)
        archive.writestr(
            f"{dist_info}/WHEEL",
            "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\n"
            "Tag: py3-none-any\n",
        )
        archive.writestr(f"{dist_info}/RECORD", "")
    return wheel


def add_to_index(root, name, version, *, requires=(), extras=()):
    """Add a wheel and write its project's Simple API page."""
    directory = root / name
    wheel = write_wheel(directory, name, version, requires=requires, extras=extras)
    links = "".join(
        f'<a href="{file.name}">{file.name}</a>'
        for file in sorted(directory.glob("*.whl"))
    )
    (directory / "index.html").write_text(f"<html><body>{links}</body></html>")
    return wheel
