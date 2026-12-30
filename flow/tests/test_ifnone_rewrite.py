#!/usr/bin/env python3
"""Regression for the vendor-library ``ifnone`` edge-path rewrite (issue #1188).

Stdlib ``unittest``, no PDK and no simulator: the input is a hand-written
fragment in the vendor file's specify-block shape.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "flow"))

import gate_level_sim_tmds_encoder as gl  # noqa: E402


class IfnoneRewriteTests(unittest.TestCase):
    def test_rewrite_count_and_first_seen_dedupe(self) -> None:
        unmatched = "specify\n\t// keep \\1 this\n\t(B => Z) = (2.0,2.0);\n"
        text = (
            unmatched
            + "\tifnone\n"
            + "\t// comb arc posedge A1 --> (Z:A1)\n"
            + "\t (posedge A1 => (Z:A1)) = (1.0,1.0);\n\n"
            + "\tifnone\n"
            + "\t// comb arc negedge A1 --> (Z:A1)\n"
            + "\t (negedge A1 => (Z:A1)) = (3.0,3.0);\n\n"
            + "endspecify\n"
        )

        rewritten, count = gl.rewrite_ifnone_edge_paths(text)

        # Both arcs count, although they share one pin pair.
        self.assertEqual(count, 2)
        self.assertEqual(
            rewritten,
            unmatched
            + "\t(A1 => Z) = (1.0,1.0);\n\n"
            + "\t(A1 => Z) = (3.0,3.0);\n\n"
            + "endspecify\n",
        )
        self.assertEqual(
            gl.dedupe_module_paths(rewritten),
            unmatched + "\t(A1 => Z) = (1.0,1.0);\n\n\nendspecify\n",
        )


if __name__ == "__main__":
    unittest.main()
