Fixed ``pipenv --where`` and ``pipenv scripts`` folding long lines at 80 columns when their output is redirected or captured, so ``cd "$(pipenv --where)"`` works with a long project path.
