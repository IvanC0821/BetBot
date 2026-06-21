"""Pytest configuration — REDIRECT all vault writes to a throwaway temp dir.

Critical safety guard (added 2026-06-09 after an incident):
`edgefinder.vault` resolves `VAULT_ROOT` / `LEDGER_PATH` from the `EDGEFINDER_VAULT`
env var **at import time**, defaulting to the REAL Obsidian vault. Several tests call
`ingest_picks()` (e.g. test_io_json.py), which auto-runs `vault_sync_from_db()` — so
without this redirect, running the test suite OVERWRITES the real Bet Ledger /
Hypothesis Ledger with a 1-fixture-bet render. That is exactly what happened on
2026-06-09: a `pytest tests/` run during a code change clobbered the live ledger
(data was safe in the DB; only the markdown render was nuked, then regenerated via
`edgefinder vault-sync`).

Setting the env at MODULE LEVEL here guarantees it is in place BEFORE `edgefinder.vault`
is first imported by any test module (pytest imports conftest.py before the test
modules in its directory), so `VAULT_ROOT` resolves to the temp dir and no test can
ever touch the real vault. Forced assignment (not setdefault) — tests must NEVER write
the real vault, regardless of the ambient environment.
"""

import os
import tempfile

os.environ["EDGEFINDER_VAULT"] = tempfile.mkdtemp(prefix="edgefinder-test-vault-")
