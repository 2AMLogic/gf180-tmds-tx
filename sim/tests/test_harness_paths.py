"""The harness package states where the checkout is once (issue #1799).

``sim/harness/__init__.py`` defines ``REPO_ROOT`` and ``SIM_DIR``, and a module
that needs either reads it with ``from . import ...``. A module that counted up
from its own ``__file__`` would hold a private copy: it agrees only while the
module sits at the depth it counted, and nothing else notices when it stops.

    python3 -m unittest discover -s sim/tests -v
"""

from __future__ import annotations

import importlib
import sys
import unittest
from pathlib import Path
from unittest import mock

SIM_DIR = Path(__file__).resolve().parents[1]
TESTS_DIR = Path(__file__).resolve().parent
for _dir in (SIM_DIR, TESTS_DIR):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

import harness  # noqa: E402
from _harness_fixtures import make_temp_dir  # noqa: E402
from harness import cli, evidence_store, pdk  # noqa: E402

SHARED = ("REPO_ROOT", "SIM_DIR")

#: The names each module carried as its own before the package held them.
#: Tests and launch scripts rebind these by assignment, so each stays a global
#: of its module.
OVERRIDE_POINTS = {
    "cli": {"REPO_ROOT", "SIM_DIR"},
    "evidence_lint": {"REPO_ROOT"},
    "pdk": {"REPO_ROOT", "SIM_DIR"},
    "spot_campaign": {"REPO_ROOT", "SIM_DIR"},
    "testbench": {"REPO_ROOT"},
}


def harness_module(name: str):
    return importlib.import_module(f"{harness.__name__}.{name}")


def module_names(package_dir: Path) -> list[str]:
    """Every module below ``package_dir``, at any depth, as a dotted name
    relative to it. Read from the files: ``pkgutil`` skips a subdirectory that
    has no ``__init__.py``, and Python imports from one all the same."""
    names = []
    for path in package_dir.rglob("*.py"):
        parts = path.relative_to(package_dir).with_suffix("").parts
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if parts:  # empty for the package's own __init__.py
            names.append(".".join(parts))
    return sorted(names)


def module_views() -> dict[tuple[str, str], Path]:
    """Each shared name as every module of the package holds it, found by
    walking the package so a module added later is covered without a list."""
    return {
        (module, name): vars(harness_module(module))[name]
        for module in module_names(Path(harness.__file__).parent)
        for name in SHARED
        if name in vars(harness_module(module))
    }


class SharedPathTests(unittest.TestCase):
    def test_the_package_resolves_this_checkout(self):
        self.assertEqual(harness.SIM_DIR, SIM_DIR)
        self.assertEqual(harness.REPO_ROOT, SIM_DIR.parent)
        self.assertEqual(harness.SIM_DIR / "harness", Path(harness.__file__).resolve().parent)

    def test_the_walk_reaches_modules_at_every_depth(self):
        """The package is flat today, so only this holds the walk to the case
        it exists for: a module at another depth, where a copied count is wrong."""
        package = make_temp_dir(self)
        for file in ("__init__.py", "top.py", "sub/__init__.py", "sub/deep/leaf.py", "bare/leaf.py"):
            path = package / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        self.assertEqual(module_names(package), ["bare.leaf", "sub", "sub.deep.leaf", "top"])

    def test_every_module_holds_the_package_constants(self):
        """Identity, not equality: a copy derived again at today's depth
        compares equal and is still a second statement of that depth."""
        views = module_views()
        for (module, name), value in views.items():
            with self.subTest(module=module, name=name):
                self.assertIs(value, getattr(harness, name))
        expected = {(module, name) for module, names in OVERRIDE_POINTS.items() for name in names}
        self.assertEqual(expected - set(views), set())

    def test_the_stage_root_is_under_the_shared_sim_tree(self):
        stage_root = harness.SIM_DIR / ".work" / evidence_store.STAGE_DIRNAME
        self.assertEqual(evidence_store.STAGE_ROOT, stage_root)
        self.assertEqual(evidence_store.STAGE_ROOT, cli.WORK_DIR / evidence_store.STAGE_DIRNAME)

    def test_rebinding_a_module_name_reaches_that_module_alone(self):
        before = module_views()
        elsewhere = make_temp_dir(self)
        for module, names in sorted(OVERRIDE_POINTS.items()):
            for name in sorted(names):
                with self.subTest(module=module, name=name):
                    with mock.patch.object(harness_module(module), name, elsewhere):
                        self.assertEqual(module_views(), {**before, (module, name): elsewhere})
                        self.assertIs(getattr(harness, name), before[module, name])
        self.assertEqual(module_views(), before)

    def test_a_rebound_name_is_what_the_module_reads_at_call_time(self):
        elsewhere = make_temp_dir(self)
        with mock.patch.object(pdk, "SIM_DIR", elsewhere):
            with self.assertRaises(pdk.PdkConfigError) as ctx:
                pdk.find_pinned_pdk()
        self.assertIn(str(elsewhere / pdk.COMMITTED_CONFIG), str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
