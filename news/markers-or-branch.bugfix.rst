Fix broken OR handling for marker-derived specifiers. ``parse_marker_dict``
crashed with ``TypeError`` whenever a marker used ``or`` (e.g. ``python_version >= '3.6' or python_version >= '3.8'``)
because it tried to join the side marker sets directly. The OR branch now
keeps the disjunction as verbatim residual marker text instead of reducing it
to a specifier set, and non-python-version comparisons (e.g. ``sys_platform ==
'linux'``) are kept as residual text instead of being silently dropped. Markers
with a python constraint under an ``or`` are likewise kept verbatim by
``normalize_marker_str`` rather than being collapsed into an ``and``.
