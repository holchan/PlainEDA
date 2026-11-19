"""Independent reopen after native deletion/recreation must not invent semantics."""

import os
import sys
import unittest
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.transactions import content_digest
from plaineda.core.values import Units
from plaineda.native.allegro.board.audit import differences
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import bootstrap
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardOrderTests(unittest.TestCase):
    def test_recreating_an_empty_net_changes_enumeration_without_changing_persistent_state(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board enumeration evidence: {root}", flush=True)
        runtime = Runtime.discover(timeout=120)
        runtime.run(
            root / "first",
            bootstrap(
                Units("mm", 4),
                tuple(
                    f'(unless (axlDBCreateNet "{name}") (error "NET_FAILED"))'
                    for name in ("A", "B", "C")
                ),
            ),
            new_name="Order",
            new_kind="BOARD",
            required=(*BASE_FUNCTIONS, "axlDBCreateNet", "axlDBChangeDesignUnits"),
        )
        first = root / "first/result.brd"
        guard = content_digest(first)
        before = observe(first, root / "before", runtime)
        runtime.run(
            root / "edit",
            """
(setq selected nil)
(foreach net (axlDBGetDesign()->nets) (when (equal net->name "B") (setq selected net)))
(unless selected (error "NET_MISSING"))
(unless (axlDeleteObject selected) (error "NET_DELETE_FAILED"))
(unless (axlDBCreateNet "B") (error "NET_RECREATE_FAILED"))
(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) (error "SAVE_FAILED"))
""",
            source=first,
            required=(*BASE_FUNCTIONS, "axlDeleteObject", "axlDBCreateNet"),
        )
        after = observe(root / "edit/result.brd", root / "after", runtime)

        def names(value):
            return tuple(
                item.attributes.get("name")
                for item in value.objects
                if item.attributes.get("objType") == "net"
            )

        self.assertEqual(set(names(before)), {"A", "B", "C"})
        self.assertNotEqual(
            names(before), names(after), "Fixture must exercise real native reordering."
        )
        self.assertEqual(differences(before, after), ())
        self.assertEqual(content_digest(first), guard)
