"""Discriminating native probe for REAL user properties owned by Board Nets.

This probe intentionally bypasses the public Board property gate. It asks only
whether Allegro can create/read a REAL PropDict scoped to ``nets``, persist an
assignment, and preserve a causal edit through independent observation. It does
not exercise the Product reader, builder, extractor, or source-only generation
two; those are covered by the separate public Product roundtrip test.
"""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.source import blank, from_data, write_source
from plaineda.core.transactions import content_digest
from plaineda.core.values import Units
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.observation import Fields, NativeObject
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.property_values import decode
from plaineda.native.allegro.runtime import Runtime

PROPERTY = "BOARD_NET_RATIO"


def _net(observed, name: str) -> NativeObject:
    matches = [
        item
        for item in observed.objects
        if item.attributes.get("objType") == "net"
        and item.attributes.get("name") == name
    ]
    if len(matches) != 1:
        raise AssertionError(f"Expected one native Net {name}, found {len(matches)}.")
    return matches[0]


def _definition(observed) -> Fields:
    records = dict(observed.inventory).get("property_definitions")
    if not isinstance(records, tuple):
        raise AssertionError("Property dictionary inventory is unavailable.")
    matches = [
        Fields.from_native(record)
        for record in records
        if Fields.from_native(record).get("name") == PROPERTY
    ]
    if len(matches) != 1:
        raise AssertionError(f"Expected one {PROPERTY} definition, found {len(matches)}.")
    return matches[0]


def _assigned_value(observed, units: Units) -> Decimal:
    properties = dict(_net(observed, "NET_A").properties or ())
    if PROPERTY not in properties:
        raise AssertionError(f"{PROPERTY} was not observed on NET_A.")
    value = decode(properties[PROPERTY], "REAL", units)
    if not isinstance(value, Decimal):
        raise AssertionError(f"{PROPERTY} did not decode to a Decimal: {value!r}.")
    return value


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardRealNetPropertyProbeTests(unittest.TestCase):
    def test_real_net_property_scope_assignment_reopen_and_causal_edit(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Board REAL Net property probe: {root}", flush=True)
        root.mkdir(parents=True)
        authored = from_data(
            blank("REAL Net property probe", "real-net-property-probe")
        )
        authored = replace(
            authored,
            logical=m.BoardLogical((m.Net("NET_A"),)),
        )
        source = write_source(authored, root / "authored/board.toml")
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "state", port)
        first_guard = content_digest(first)

        runtime.run(
            root / "assign",
            "\n".join(
                (
                    '(setq target nil)',
                    "(foreach net (axlDBGetDesign)->nets "
                    '(when (equal net->name "NET_A") (setq target net)))',
                    '(unless target (error "TARGET_NET_MISSING"))',
                    f'(unless (or (axlDBGetPropDictEntry "{PROPERTY}") '
                    f'(axlDBCreatePropDictEntry "{PROPERTY}" "REAL" '
                    "'(\"nets\") nil \"\" nil)) (error \"PROPERTY_DICTIONARY_CREATE_FAILED\"))",
                    f'(unless (axlDBAddProp (list target) '
                    f'(list (list "{PROPERTY}" 1.25))) (error "PROPERTY_ASSIGNMENT_FAILED"))',
                    '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
                    '(error "SAVE_FAILED"))',
                )
            ),
            source=first,
            required=(
                *BASE_FUNCTIONS,
                "axlDBCreatePropDictEntry",
                "axlDBGetPropDictEntry",
                "axlDBAddProp",
            ),
        )
        assigned = root / "assign/result.brd"
        observed = observe(assigned, root / "assigned-independent", runtime)
        definition = _definition(observed)
        self.assertEqual(definition.get("dataType"), "REAL")
        self.assertEqual(definition.get("objects"), ("nets",))
        self.assertEqual(definition.get("useCount"), 1)
        self.assertTrue(definition.get("readOnly"))
        self.assertTrue(definition.get("write"))
        self.assertEqual(_assigned_value(observed, authored.units), Decimal("1.25"))
        self.assertEqual(content_digest(first), first_guard)

        runtime.run(
            root / "edit",
            "\n".join(
                (
                    '(setq target nil)',
                    "(foreach net (axlDBGetDesign)->nets "
                    '(when (equal net->name "NET_A") (setq target net)))',
                    '(unless target (error "TARGET_NET_MISSING"))',
                    f'(unless (axlDBDeleteProp target "{PROPERTY}") '
                    '(error "PROPERTY_DELETE_FAILED"))',
                    f'(unless (axlDBAddProp (list target) '
                    f'(list (list "{PROPERTY}" 2.5))) (error "PROPERTY_EDIT_FAILED"))',
                    '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
                    '(error "SAVE_FAILED"))',
                )
            ),
            source=assigned,
            required=(*BASE_FUNCTIONS, "axlDBDeleteProp", "axlDBAddProp"),
        )
        edited = root / "edit/result.brd"
        edited_observation = observe(edited, root / "edited-independent", runtime)
        self.assertEqual(_assigned_value(edited_observation, authored.units), Decimal("2.5"))
        self.assertEqual(_definition(edited_observation).get("objects"), ("nets",))
        self.assertEqual(content_digest(first), first_guard)

        # The test deliberately stops at native API feasibility. A separate
        # Product end-to-end test exercises the public source/build/extract route.


if __name__ == "__main__":
    unittest.main()
