Publish to PyPI and create the GitHub release from a single workflow, so the two no longer race to create the same release.
The changelog and release are generated only after the PyPI upload succeeds.
Maintainers can regenerate notes for an existing tag from the Upload Python Package workflow.
