"""Characterize one documented unit/accuracy profile through native reopen."""

import os
import sys
import unittest
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.values import Units
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_reader import read_units
from tests.fixtures.legacy_footprint import create


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeUnitAccuracyProfileTests(unittest.TestCase):
    def test_mils_accuracy_five_is_retained_by_design_settings_after_reopen(self):
        root = ROOT / ".plaineda/native-tests" / f"unit-accuracy-{uuid4()}"
        print(f"Design accuracy profile evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        authored = create(
            root / "authored",
            "Design accuracy profile",
            root / "state",
            units=Units("mil", 4),
        )
        initial = build(authored, root / "initial.dra", root / "state", runtime)

        change_and_save = """\
(setq accuracyChange (axlDBChangeDesignUnits "mils" 5 nil))
(unless (equal accuracyChange 0) (error "ACCURACY_CHANGE_RESULT_MISMATCH"))
(setq design (axlGetParam "paramDesign"))
(unless (and (equal design->accuracy 5) (equal design->DBUperUU 100000))
  (error "ACCURACY_CHANGE_NOT_APPLIED"))
(unless (axlSaveDesign ?design "result.dra" ?noMru t ?noConfirm t)
  (error "ACCURACY_SAVE_FAILED"))
"""
        runtime.run(
            root / "unit-change",
            change_and_save,
            source=initial.output,
            required=(
                *BASE_FUNCTIONS,
                "axlDBChangeDesignUnits",
                "axlGetParam",
                "axlSaveDesign",
            ),
        )

        observed = observe(root / "unit-change/result.dra", root / "independent", runtime)
        design = dict(observed.parameters)["paramDesign"]
        self.assertEqual(read_units(observed), Units("mil", 5))
        self.assertEqual(design.get("accuracy"), 5)
        self.assertEqual(design.get("DBUperUU"), 100000)



if __name__ == "__main__":
    unittest.main()
