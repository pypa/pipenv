Named installs and upgrades now keep shared dependencies compatible with
other packages in the same category (see #6281).
Pipenv tries to retain both direct and transitive pins, including the commits
of VCS dependencies, and reports other pins that change when resolving the
category together.
The pure-python resolver now reports a package that fails to build as a failed
resolution instead of an internal error.
Direct upgrades account for constraints enabled by a retained package's extras.
An edited VCS commit in a category left untouched by an upgrade keeps the lock
out of date until that category is locked again.
Checking a Git commit tolerates unrelated tags with non-UTF-8 names (#7238).
Named upgrades retain commits of Git branches with hexadecimal names and
preserve dependencies of retained releases even before the first sync.
A changed Git repository URL keeps the lock out of date until the new
repository is locked, even when both repositories share a branch or commit.
