#!/usr/bin/env python3
"""Spot campaign front end: one bench's full PVT grid as a single repo-script
job on the Spot batch fleet, recorded manifest-forward on the submitting
worker.

    python3 sim/run_spot_campaign.py run <experiment>
    python3 sim/run_spot_campaign.py record <experiment> --collected <shard dir> \\
        --stage <staged shard dir>

`run` is what the Spot job executes; `record` is what the submitting worker
runs after it collects the shard. Stdlib only, no virtualenv required. See
sim/README.md ("Spot campaigns").
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness.spot_campaign import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
