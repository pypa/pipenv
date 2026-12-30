[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "{distribution_name}"
version = "{version}"
requires-python = "{requires_python}"
description = ""
readme = "README.md"
dependencies = []

[dependency-groups]
test = ["pytest"]

[tool.hatch.build.targets.wheel]
packages = ["src/{import_name}"]
