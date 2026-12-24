Audit every lock category by default or select groups with ``--categories``.
Locked scans use exact pins without pip resolution and retain hashes by default for fully hashed inputs.
``--no-deps`` (alias ``--disable-pip``) sends only pins unless ``--require-hashes`` is also set.
Installed audits now reject ``--no-deps`` with exit status 2.
``--dry-run`` requires ``--fix`` so an empty scan cannot appear to pass.
Use ``--require-hashes`` to reject incomplete coverage.
``pipenv audit --locked --fix`` now resolves and audits a candidate before writing it,
so a reported fix survives the command.
Use ``--dry-run`` to preview the result without changing the lock.
Set temporary exceptions with reasons and expiry dates in ``[pipenv.audit_ignore]``.
Expired or unmatched IDs produce warnings on stderr, keeping stdout usable for reports.
Locked audits evaluate markers with the scanner's Python interpreter.
If writing the second lock fails with ``lock_format = "both"``,
Pipenv restores the previous ``Pipfile.lock`` (#6975).
