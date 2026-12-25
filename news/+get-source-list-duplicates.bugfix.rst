``get_source_list`` no longer lists the same index twice when it
arrives via both the configured sources and ``index``/``extra_indexes``,
and ``trusted_hosts`` is forwarded so a trusted extra index gets
``verify_ssl`` false instead of always true.
