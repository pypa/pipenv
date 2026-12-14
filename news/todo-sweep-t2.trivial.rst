Breaking rename in ``pipenv.utils.markers``: the following module-level
functions were renamed and the old names were removed with no aliases or
deprecation shims. Code importing these helpers must be updated:

- ``_group_by_op`` -> ``_group_specifier_sets_by_op``
- ``normalize_specifier_set`` -> ``expand_and_normalize_specifiers``
- ``get_sorted_version_string`` -> ``format_sorted_versions``
- ``cleanup_pyspecs`` -> ``reduce_specifier_specs``

Behavior is unchanged; only the names and the associated TODO comments changed.
