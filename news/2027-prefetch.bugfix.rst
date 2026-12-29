Reuse hash-verified prefetched wheels during locked installs by advertising
them through a local package index. Keep the configured index available
for source distributions and wheels that prefetch could not supply.
When a lock entry has one compatible wheel, install it directly from the
prefetch directory and fall back to the configured index on failure.
Installs with custom ``--extra-pip-args`` keep the original pip invocation
so options such as ``--target`` and ``--report`` apply to the entire batch (#7102).
