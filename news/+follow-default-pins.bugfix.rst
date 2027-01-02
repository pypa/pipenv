Named installs, updates and upgrades of ``[packages]`` now also update ``[dev-packages]``, custom categories and optional dependencies when they lock a shared dependency at its old version.
Before, ``pipenv sync --dev`` failed afterwards with "Conflicting pins", or installed a version that a development package does not support.
With ``pylock.toml``, the command itself failed with "Conflicting entries".
Other pins of those categories are kept if they are compatible, and so are their pins for other platforms.
But without a package name, ``pipenv upgrade`` locks the newest commit of a Git branch in them.
If a category cannot work with the new versions, the command fails and keeps the lock file.
This does not apply with ``use_default_constraints = false``.
