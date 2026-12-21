Replace a Pipfile entry whose key spells the name with ``_`` or ``.``,
such as ``my_pkg`` or ``zope.interface``, when ``pipenv install`` adds the same package again.
The command used to add a second ``my-pkg`` entry next to the old one,
and locking then failed with ``ResolutionImpossible`` when the two versions differed.
