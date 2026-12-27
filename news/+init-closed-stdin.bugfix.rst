``pipenv init`` no longer raises ``AttributeError`` when stdin is closed (for example with
fd 0 closed or no console) and ``--yes`` is not passed. A closed stdin is treated as
non-interactive, so the dialog uses the default answers instead of trying to prompt.
