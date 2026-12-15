Internal refactor of ``pipenv.utils.markers.parse_marker_dict``: the
marker-dict side handling is split into ``_partition_marker_sides`` (which
builds the per-side specifier-set and marker-string pairs) and
``_merge_side_specs`` (which reduces the per-side spec sets, unioning for
``and`` and intersecting for ``or``), with ``parse_marker_dict`` remaining
as a thin orchestrator. The public function name, signature and behavior are
unchanged; the change reduces cyclomatic complexity without altering output.
