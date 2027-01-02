"""Tests for PDK model paths and version discovery."""

from __future__ import annotations

import ast
import os
import sys
import unittest
from pathlib import Path, PurePosixPath
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _dir in (SIM_DIR, TESTS_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

from _harness_fixtures import (  # noqa: E402
    LEGACY_SOURCES,
    NAMED_SOURCES,
    counted_sources_reads,
    make_temp_dir,
    metadata_pdk,
)
from harness import batch as batch_mod  # noqa: E402
from harness import evidence_lint as lint_mod  # noqa: E402
from harness import pdk as pdk_mod  # noqa: E402


class PdkNgspicePathTests(unittest.TestCase):
    """Issue #775: the model library and the design include are spelled
    once, in ``harness.pdk``, and the install probe, its diagnostic, the
    ``Pdk`` properties and every ``klt sim`` request writer name those two
    definitions.

    The probe, the item 5 signoff writer and the PEX generator each carried
    their own copy of one or both paths, so a correction to ``Pdk.model_lib``
    would have reached batch PVT and PEX while leaving install validation
    and the signoff writer on the previous library.

    Issue #804: the offline ``Pdk`` stand-in those request writers build a
    committed request against is defined in this one module too, beside the
    two paths it names.
    """

    PDK_ENV = ("GF180_PDK_PATH", "PDK_ROOT", "PDK")

    def setUp(self):
        environ = mock.patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        for name in self.PDK_ENV:
            os.environ.pop(name, None)
        sim_dir = mock.patch.object(pdk_mod, "SIM_DIR", make_temp_dir(self))
        sim_dir.start()
        self.addCleanup(sim_dir.stop)

    def test_install_probe_diagnostic_and_properties_name_the_same_files(self):
        root = make_temp_dir(self)
        os.environ["GF180_PDK_PATH"] = str(root)
        with self.assertRaises(pdk_mod.PdkNotFound) as ctx:
            pdk_mod.find_pdk()
        self.assertIn(f"expected {root}/{pdk_mod.GF180_NGSPICE_MODEL_LIB}", str(ctx.exception))
        model_lib = root / pdk_mod.GF180_NGSPICE_MODEL_LIB
        model_lib.parent.mkdir(parents=True)
        model_lib.write_text("* models\n")
        pdk = pdk_mod.find_pdk()
        self.assertEqual(
            (pdk.model_lib, pdk.design_include),
            (root / pdk_mod.GF180_NGSPICE_MODEL_LIB, root / pdk_mod.GF180_NGSPICE_DESIGN_INCLUDE),
        )
        self.assertEqual((pdk.model_lib.parent, pdk.design_include.parent), (pdk.ngspice_dir, pdk.ngspice_dir))

    def test_only_the_resolver_spells_either_path(self):
        paths = (pdk_mod.GF180_NGSPICE_MODEL_LIB, pdk_mod.GF180_NGSPICE_DESIGN_INCLUDE)
        spellings = set(paths) | {PurePosixPath(path).name for path in paths}
        spelled = []
        repo_root = SIM_DIR.parent
        sim_paths, _ = lint_mod.list_evidence_paths(repo_root)
        for name in sim_paths:
            path = repo_root / name
            if path.suffix != ".py" or not path.is_file():
                continue
            if path == SIM_DIR / "harness" / "pdk.py" or TESTS_DIR in path.parents:
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in spellings:
                    spelled.append(f"{path.relative_to(SIM_DIR).as_posix()}:{node.lineno}")
        self.assertEqual(spelled, [])

    def test_the_offline_stand_in_names_the_default_variant_and_the_same_files(self):
        """Issue #804: every committed ``klt sim`` request -- the item 5
        envelope, the PEX generator's and the item 6 yield writer's -- is
        written against the one offline ``PINNED_PDK``, so no writer looks
        an install up and each names the ratified variant and the same two
        files, PDK-relative."""
        pdk = pdk_mod.PINNED_PDK
        self.assertEqual(
            (pdk.variant, pdk.path.name, pdk.source),
            ("gf180mcuD", "gf180mcuD", "pinned"),
        )
        self.assertEqual(
            (pdk.model_lib.relative_to(pdk.path).as_posix(), pdk.design_include.relative_to(pdk.path).as_posix()),
            (pdk_mod.GF180_NGSPICE_MODEL_LIB, pdk_mod.GF180_NGSPICE_DESIGN_INCLUDE),
        )
        request = batch_mod.build_mc_request(
            pdk, [], "b.spice", measurements=[], temp_c=27.0, param_file=pdk.design_include
        )
        self.assertEqual(
            request["models"],
            {
                "pdk": "gf180mcuD",
                "lib": "libs.tech/ngspice/sm141064.ngspice",
                "param_file": "libs.tech/ngspice/design.ngspice",
            },
        )


class LocalNgspiceInitTests(unittest.TestCase):
    """``write_local_ngspice_init`` creates the launch directory and gives it
    the PDK's ``.spiceinit`` (issue #415). A launcher that owns the directory
    -- the grid runner, the diagnostics -- replaces the file. One that does
    not -- a standalone ``runner.run_point`` -- passes ``keep_existing``, and
    a file already there stays as its caller wrote it (issue #2181).
    """

    STARTUP = b"set wnflag=1\nset num_threads=1\n"

    def setUp(self):
        self.workdir = make_temp_dir(self) / "not" / "there" / "yet"
        self.startup = self.workdir / ".spiceinit"

    def test_the_startup_text_is_the_shared_tuple(self):
        pdk_mod.write_local_ngspice_init(self.workdir)
        self.assertEqual(
            self.startup.read_text().splitlines(), list(pdk_mod.GF180_NGSPICE_INIT)
        )
        self.assertEqual(self.startup.read_bytes(), self.STARTUP)

    def test_the_default_replaces_a_file_already_there(self):
        for theirs in (None, b"set num_threads=4\n", b""):
            with self.subTest(theirs=theirs):
                if theirs is not None:
                    self.startup.write_bytes(theirs)
                pdk_mod.write_local_ngspice_init(self.workdir)
                self.assertEqual(self.startup.read_bytes(), self.STARTUP)

    def test_keep_existing_creates_a_missing_file_and_leaves_one_that_is_there(self):
        for theirs in (None, b"set num_threads=4\n", b""):
            with self.subTest(theirs=theirs):
                if theirs is not None:
                    self.startup.write_bytes(theirs)
                pdk_mod.write_local_ngspice_init(self.workdir, keep_existing=True)
                self.assertEqual(
                    self.startup.read_bytes(), self.STARTUP if theirs is None else theirs
                )
        self.assertEqual([p.name for p in self.workdir.iterdir()], [".spiceinit"])


class PdkVersionTests(unittest.TestCase):
    """Issue #675: ``Pdk.version`` reads ``SOURCES`` once per lookup and
    parses both formats from that one text -- the named ``open_pdks`` entry
    when there is one, otherwise the legacy first line -- and keeps the
    ``unknown`` fallback. The legacy form used to read the file a second
    time once the named scan came up empty."""

    def test_named_entry_is_taken_from_the_one_read(self):
        with counted_sources_reads() as reads:
            version = metadata_pdk(self, NAMED_SOURCES).version
        self.assertEqual(version, "9a8b7c6d")
        self.assertEqual(len(reads), 1)

    def test_legacy_first_line_comes_from_the_same_read(self):
        pdk = metadata_pdk(self, LEGACY_SOURCES + "not a version line\n")
        with counted_sources_reads() as reads:
            version = pdk.version
        self.assertEqual(version, "legacy-install-2024-08-11")
        self.assertEqual(len(reads), 1)

    def test_missing_file_is_unknown_and_reads_nothing(self):
        with counted_sources_reads() as reads:
            version = metadata_pdk(self).version
        self.assertEqual(version, "unknown")
        self.assertEqual(reads, [])

    def test_blank_file_is_unknown(self):
        with counted_sources_reads() as reads:
            version = metadata_pdk(self, " \n\n").version
        self.assertEqual(version, "unknown")
        self.assertEqual(len(reads), 1)


if __name__ == "__main__":
    unittest.main()
