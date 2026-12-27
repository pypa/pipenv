Add ``pipenv sbom``, a CycloneDX 1.6 SBOM of the locked dependencies
(CycloneDX JSON to stdout or ``--output-file``, diagnostics on stderr).
``pipenv verify --artifacts DIR`` verifies a wheelhouse against the lock;
an sdist never satisfies a requirement and legacy ``Pipfile.lock`` entries
report package-level digest membership only. ``pipenv audit --locked``
accepts ``--lockfile PATH`` and works without a project. Opt-in policy
checks live in ``[tool.pipenv.supply-chain]`` (``pyproject.toml``) or
``[pipenv.supply-chain]`` (``Pipfile``): ``allow-source``,
``require-immutable-refs`` and ``require-hashes``, with CLI flags taking
precedence over configuration. Supply-chain commands share an exit-code
table: 0 for success, 1 for check failures, 2 for usage errors or
incomplete evaluation.
SBOMs and artifact checks use the default lock groups and project interpreter.
Use ``--all-groups`` or ``--target-python PATH`` to override the selection (#7035).
Verification requires a compatible wheel even for digest-only entries
and infers omitted pylock filenames from URLs or paths.
Inventory checks preserve distinct sources across lock sections
and recognize direct file URLs (#7035).
Wheel identities must match the locked package and version.
Source and revision policies also cover editable VCS dependencies.
Malformed SHA digests no longer count as usable evidence.
