``pipenv check`` and ``pipenv check --scan`` no longer crash when safety is missing and
nobody can answer the prompt, such as in CI with a closed or empty stdin.
With ``PIPENV_YES`` set they install safety without asking; otherwise they skip the scan
instead of raising ``EOFError``.
