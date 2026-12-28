"""Experimental NativeReader read-only implementation packages.

Strict separation of layers (NativeReader/AGENTS.md):
  - `research/` holds reverse-engineering (RE) evidence and proofs.
  - `impl/` holds clean, standalone read-only parsers implementing accepted
    6/6 scoped specifications. MUST NOT import from `research/`.
  - `valid/` holds independent validation harnesses verifying `impl/`.

Experimental parsers here are NOT declared primary until VALID acceptance.
"""
