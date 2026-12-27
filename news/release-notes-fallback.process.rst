Fall back to GitHub release notes if Claude changelog generation fails
or returns no usable notes, as seen during the v2026.18.0 release.
Call Claude directly to avoid downloading Bun during release generation.
Maintainers can regenerate notes for an existing tag from the Generate Changelog workflow.
