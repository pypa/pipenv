``pipenv uninstall`` now keeps a dependency installed after removing its
direct pin if it remains in the lock and another installed package in
that group still needs it without extras.
