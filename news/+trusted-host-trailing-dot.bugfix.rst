Match ``--trusted-host`` entries against trailing-dot FQDN index hosts
(and vice versa), so ``private.repo.`` and ``private.repo`` are treated
as the same host when deciding whether to disable SSL verification.
