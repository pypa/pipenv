Fix ``pipenv upgrade`` without arguments treating Pipfile entries whose names are not normalized,
such as ``Django`` or ``typing_extensions``,
as new packages and re-resolving them even though they are already locked.
