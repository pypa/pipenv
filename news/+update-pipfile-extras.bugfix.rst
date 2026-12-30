``pipenv update --extras`` without package names now locks and installs
the selected Pipfile categories alongside the default packages.
Both ``update`` and ``sync`` keep categories selected by
``PIPENV_DEFAULT_CATEGORIES`` when adding extras.
Before installing, ``sync`` and ``update`` without package arguments now
report incompatible pins across selected ``Pipfile.lock`` categories
when both pins apply to the target environment.
