[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "{distribution_name}"
version = "{version}"
requires-python = "{requires_python}"
description = ""
readme = "README.md"
dependencies = []

[dependency-groups]
test = ["pytest"]

[tool.setuptools.packages.find]
where = ["src"]
