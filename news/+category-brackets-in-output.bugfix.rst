Escape the brackets around Pipfile section and lockfile category names in console output,
so Rich prints ``[packages]``, ``[develop]``, ``[dev-packages]``, ``[build-system]`` and ``[[source]]``
instead of dropping them as markup tags in ``pipenv lock``, ``pipenv install``, ``pipenv sync``,
``pipenv upgrade``, ``pipenv uninstall --all-dev``, the unknown ``--index`` hint,
the error for a ``[[source]]`` without a URL,
and the ``[pipenv]`` resolver setting hint shown for an unknown or unavailable resolver backend.
