Use only the default index for packages without an explicit source
when locking with the pure-Python resolver.
Omit the index field for transitive dependencies without a source pin
so a later upgrade can apply an explicit index.
