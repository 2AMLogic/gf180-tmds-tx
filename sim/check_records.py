#!/usr/bin/env python3
"""Evidence-record format checker for gf180-tmds-tx.

    python3 sim/check_records.py
    python3 sim/check_records.py --require-append-only

Checks every sim/<slug>/records/<record-id>.md against the ratified format in
sim/README.md, and enforces the append-only rule against the merge base.
Stdlib only, no virtualenv required. See sim/harness/evidence_lint.py.
"""

from harness.evidence_lint import main

if __name__ == "__main__":
    raise SystemExit(main())
