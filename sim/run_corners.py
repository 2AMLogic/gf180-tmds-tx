#!/usr/bin/env python3
"""PVT (and, for a transient bench, bit-rate) corner runner for gf180-tmds-tx.

    python3 sim/run_corners.py --check-env
    python3 sim/run_corners.py --list
    python3 sim/run_corners.py smoke-cml-pair

Stdlib only, no virtualenv required. See sim/README.md.
"""

if __package__:  # imported as sim.run_corners, or launched with -m
    from .harness.cli import main
else:  # launched by file path
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent))

    from harness.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
