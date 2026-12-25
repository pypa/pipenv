"""Broken on purpose: reading REQUIRED.txt fails when building from the sdist."""

from pathlib import Path

from setuptools import setup

setup(
    name="brokenpkg",
    version="1.0.0",
    py_modules=["brokenpkg"],
    long_description=Path("REQUIRED.txt").read_text(),
)
