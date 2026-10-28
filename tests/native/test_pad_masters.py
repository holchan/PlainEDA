"""Opt-in named-pad rebuilds have no original SSM/FSM/PAD dependencies."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import PadstackRef, Pin, PinText
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.text import Text
from plaineda.native.allegro.build import build
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import masters, verify
from plaineda.native.allegro.source_reader import read as decode
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro runtime test.")
class PadMasterPersistenceTests(unittest.TestCase):
    def test_master_definition_and_typed_geometry_properties_survive_native_compilation(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Named master properties evidence: {root}", flush=True)
        authored = sources()
        master = authored.masters[0]
        entity = master.artwork.entities[0]
        from plaineda.core.document import Table

        entity = replace(
            entity,
            properties=Table(
                (
                    ("PD_ANGLE", D("18.5")),
                    ("PD_DISTANCE", D("1.125")),
                    ("PD_INTEGER", 7),
                    ("PD_LABEL", "editable master"),
                )
            ),
        )
        master = replace(master, artwork=replace(master.artwork, entities=(entity,)))
        definitions = tuple(
            Definition(name, kind, ("shapes",), True, "", None, None)
            for name, kind in (
                ("PD_ANGLE", "MILDEGREE"),
                ("PD_DISTANCE", "DESIGN_UNITS"),
                ("PD_INTEGER", "INTEGER"),
                ("PD_LABEL", "STRING"),
            )
        ) + (
            Definition(
                "DFA_DEV_CLASS", "STRING", ("designs", "layouts", "symbols"), False, "", None, None
            ),
        )
        authored = replace(
            authored,
            masters=(master, authored.masters[1]),
            definitions=definitions,
            assignments=(Assignment(master.id.value, "DFA_DEV_CLASS", "THMT"),),
        )
        runtime = Runtime.discover(timeout=120)
        package = authored.write(root / "sources", root / "state")
        first = build(package, root / "result.dra", root / "state", runtime)
        actual = decode(
            observe(first.output, root / "independent", runtime), authored.id, authored.name
        ).sources
        self.assertEqual(masters(authored.masters, actual.masters), ())
        self.assertEqual(
            tuple(item for item in actual.assignments if item.target == master.id.value),
            authored.assignments,
        )
        names = {item.name for item in authored.definitions}
        self.assertEqual(
            tuple(item for item in actual.definitions if item.name in names), authored.definitions
        )
        relocated = actual.write(root / "relocated/sources", root / "state")
        second = build(relocated, root / "second.dra", root / "state", runtime)
        decoded = decode(
            observe(second.output, root / "second-independent", runtime), authored.id, authored.name
        ).sources
        self.assertEqual(verify(actual, decoded), ())

    def test_compiled_library_loads_named_masters_in_a_fresh_board(self):
        root = ROOT / ".plaineda/native-tests" / str(uuid4())
        print(f"Named master library evidence: {root}", flush=True)
        authored = sources()
        authored = replace(
            authored,
            padstacks=tuple(
                replace(
                    recipe,
                    pads=tuple(
                        replace(pad, offset=Point(D("1.25"), D("-0.75"))) for pad in recipe.pads
                    ),
                )
                for recipe in authored.padstacks
            ),
        )
        zero = Point(D(0), D(0))
        block = TextBlock(EntityId("textblock:reference"), 20, D(1), D(1), D("0.1"), D("0.1"), D(2))
        authored = replace(
            authored,
            pins=(
                Pin(
                    EntityId("pin:one"),
                    0,
                    "NUMBERED",
                    "1",
                    "",
                    PadstackRef(authored.padstacks[0].name),
                    zero,
                    D(0),
                    False,
                    PinText(21, zero, D(0), False, "CENTER"),
                ),
            ),
            text_blocks=(block,),
            texts=(
                Text(
                    EntityId("text:reference"),
                    0,
                    "REF*",
                    Point(D(0), D(-5)),
                    D(0),
                    False,
                    "REF DES/ASSEMBLY_TOP",
                    block.id,
                ),
            ),
        )
        package = authored.write(root / "sources", root / "state")
        result = build(
            package, root / "library", root / "state", Runtime.discover(timeout=120), library=True
        )
        self.assertEqual(
            {p.suffix for p in result.library.iterdir()}, {".dra", ".psm", ".pad", ".ssm", ".fsm"}
        )
        actual = decode(
            observe(result.output, root / "dra-only", Runtime.discover(timeout=120)),
            authored.id,
            authored.name,
        ).sources
        self.assertEqual(masters(authored.masters, actual.masters), ())
        self.assertEqual(actual.pins, authored.pins)
        self.assertEqual(actual.texts, authored.texts)
        self.assertEqual(
            tuple(item for item in actual.text_blocks if item.id == block.id), (block,)
        )
        self.assertEqual(
            tuple(p.document() for p in actual.padstacks),
            tuple(p.document() for p in authored.padstacks),
        )

    def test_shape_flash_void_registration_and_portable_generations_in_four_units(self):
        runtime = Runtime.discover(timeout=120)
        for unit, accuracy in (("mm", 4), ("mil", 2), ("in", 4), ("um", 2)):
            with self.subTest(unit=unit):
                root = ROOT / ".plaineda/native-tests" / str(uuid4())
                print(f"Named pad master evidence: {root}", flush=True)
                authored = sources(Units(unit, accuracy))
                package = authored.write(root / "sources", root / "state")
                before = content_digest(package.root)
                result = build(package, root / "result.dra", root / "state", runtime)
                self.assertEqual(content_digest(package.root), before)
                self.assertEqual({p.name for p in root.glob("result.*")}, {"result.dra"})
                actual = decode(
                    observe(result.output, root / "independent", runtime),
                    authored.id,
                    authored.name,
                ).sources
                self.assertEqual(masters(authored.masters, actual.masters), ())
                # The next readable generation is moved before reconstruction.
                relocated = actual.write(root / "relocated/nested/sources", root / "state")
                second = build(relocated, root / "second.dra", root / "state", runtime)
                decoded = decode(
                    observe(second.output, root / "second-independent", runtime),
                    authored.id,
                    authored.name,
                ).sources
                self.assertEqual(verify(actual, decoded), ())


if __name__ == "__main__":
    unittest.main()
