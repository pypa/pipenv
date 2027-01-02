Fixed ``pipenv graph`` repeating a dependency when its metadata listed
the same ``Requires-Dist`` entry more than once (including an
unconditional entry repeated under an extra), and fixed the outdated
check splitting a missing package into separate entries when parents
spelled its name with different case or separators.
