Add ``pipenv attest`` to verify PEP 740 attestations for local wheels and
sdists against a simple repository index (default: PyPI). The command checks
each file against the attestations published for it (sigstore-verified, SLSA
provenance), reporting per-file ``verified``/``absent``/``unverified`` status
with exit codes 0/1/2; ``--strict`` requires verified SLSA provenance.
Install ``pipenv[attest]`` for Sigstore support. Use ``--require-attestation`` for
publisher enforcement, ``--require-slsa`` for provenance and ``--json`` for CI (#7036).
