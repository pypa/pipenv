Requirements import now removes surrounding quotes from index URLs
and trusted hosts and preserves spaces inside quoted values,
such as ``--index-url "file:///tmp/my wheels/simple/"`` (#7000).
