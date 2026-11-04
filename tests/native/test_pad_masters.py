"""Opt-in named-pad rebuilds have no original SSM/FSM/PAD dependencies."""

import os
import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
NATIVE_ROOT = Path(os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", ROOT / ".plaineda/native-tests"))
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import NamedFigure, PadstackRef, Pin, PinText
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.text import Text
from plaineda.native.allegro.build import build
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import masters, verify
from plaineda.native.allegro.source_reader import read as decode
from tests.fixtures.pad_masters import sources


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro runtime test.")
class PadMasterPersistenceTests(unittest.TestCase):
    def _assert_no_private_transport(self, observation):
        inventory = dict(observation.inventory)
        self.assertIsNone(inventory.get("plaineda_state"))
        self.assertIsNone(inventory.get("plaineda_state_parts"))
        user_properties = inventory.get("property_user") or ()
        self.assertFalse(
            any(
                isinstance(name, str) and name.upper().startswith("PLAINEDA_")
                for name in user_properties
            )
        )

    def test_master_definition_and_typed_geometry_properties_survive_native_compilation(self):
        root = NATIVE_ROOT / str(uuid4())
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
            assignments=(Assignment(master.source_key, "DFA_DEV_CLASS", "THMT"),),
        )
        runtime = Runtime.discover(timeout=120)
        package = authored.write(root / "sources", root / "state")
        first = build(package, root / "result.dra", root / "state", runtime)
        first_observation = observe(first.output, root / "independent", runtime)
        self._assert_no_private_transport(first_observation)
        actual = decode(first_observation, authored.id, authored.name).sources
        self.assertEqual(masters(authored.masters, actual.masters), ())
        self.assertEqual(
            tuple(item for item in actual.assignments if item.target == master.id.value),
            (Assignment(master.id.value, "DFA_DEV_CLASS", "THMT"),),
        )
        # The live reader uses a transient owner key; canonical source resolves it
        # back to the native name/role selector without persisting that key.
        self.assertEqual(
            dict(actual.documents())["properties"],
            dict(authored.documents())["properties"],
        )
        names = {item.name for item in authored.definitions}
        self.assertEqual(
            tuple(item for item in actual.definitions if item.name in names), authored.definitions
        )
        relocated = actual.write(root / "relocated/sources", root / "state")
        second = build(relocated, root / "second.dra", root / "state", runtime)
        second_observation = observe(second.output, root / "second-independent", runtime)
        self._assert_no_private_transport(second_observation)
        decoded = decode(second_observation, authored.id, authored.name).sources
        self.assertEqual(verify(actual, decoded), ())

    def test_compiled_library_loads_named_masters_in_a_fresh_board(self):
        root = NATIVE_ROOT / str(uuid4())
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
        observation = observe(result.output, root / "dra-only", Runtime.discover(timeout=120))
        self._assert_no_private_transport(observation)
        actual = decode(observation, authored.id, authored.name).sources
        self.assertEqual(masters(authored.masters, actual.masters), ())
        self.assertEqual(
            tuple(item.document() for item in actual.pins),
            tuple(item.document() for item in authored.pins),
        )
        self.assertEqual(
            tuple(item.source_document() for item in actual.texts),
            tuple(
                replace(item, block_number=block.index + 1).source_document()
                for item in authored.texts
            ),
        )
        self.assertEqual(
            tuple(item.document() for item in actual.text_blocks if item.index == block.index),
            (block.document(),),
        )
        self.assertEqual(
            tuple(p.document() for p in actual.padstacks),
            tuple(p.document() for p in authored.padstacks),
        )

    def test_shape_flash_void_registration_and_portable_generations_in_four_units(self):
        runtime = Runtime.discover(timeout=120)
        for unit, accuracy in (("mm", 4), ("mil", 2), ("in", 4), ("um", 2)):
            with self.subTest(unit=unit):
                root = NATIVE_ROOT / str(uuid4())
                print(f"Named pad master evidence: {root}", flush=True)
                authored = sources(Units(unit, accuracy))
                if unit == "mm":
                    shape, flash = authored.masters
                    outer = flash.artwork.entities[0]
                    duplicate = replace(outer, id=EntityId("entity:flash-equal-occurrence"))
                    authored = replace(
                        authored,
                        masters=(
                            shape,
                            replace(
                                flash,
                                artwork=replace(
                                    flash.artwork,
                                    entities=(outer, duplicate, *flash.artwork.entities[1:]),
                                ),
                            ),
                        ),
                    )
                package = authored.write(root / "sources", root / "state")
                before = content_digest(package.root)
                result = build(package, root / "result.dra", root / "state", runtime)
                self.assertEqual(content_digest(package.root), before)
                self.assertEqual({p.name for p in root.glob("result.*")}, {"result.dra"})
                observation = observe(result.output, root / "independent", runtime)
                self._assert_no_private_transport(observation)
                actual = decode(observation, authored.id, authored.name).sources
                self.assertEqual(masters(authored.masters, actual.masters), ())
                if unit == "mm":
                    flash = next(master for master in actual.masters if master.kind == "FLASH")
                    self.assertEqual(len(flash.artwork.entities), 3)
                # The next readable generation is moved before reconstruction.
                relocated = actual.write(root / "relocated/nested/sources", root / "state")
                second = build(relocated, root / "second.dra", root / "state", runtime)
                second_observation = observe(second.output, root / "second-independent", runtime)
                self._assert_no_private_transport(second_observation)
                decoded = decode(second_observation, authored.id, authored.name).sources
                self.assertEqual(verify(actual, decoded), ())

    def test_same_native_name_in_shape_and_flash_roles_reopens_by_typed_reference(self):
        root = NATIVE_ROOT / str(uuid4())
        print(f"Typed pad-master name scope evidence: {root}", flush=True)
        authored = sources()
        common_name = "PDM_COMMON"
        named_masters = tuple(replace(master, name=common_name) for master in authored.masters)
        recipe = authored.padstacks[0]
        pads = tuple(replace(pad, detail=NamedFigure(common_name)) for pad in recipe.pads)
        authored = replace(
            authored,
            masters=named_masters,
            padstacks=(replace(recipe, pads=pads),),
        )
        runtime = Runtime.discover(timeout=120)
        package = authored.write(root / "sources", root / "state")
        first = build(package, root / "result.dra", root / "state", runtime)
        observation = observe(first.output, root / "independent", runtime)
        self._assert_no_private_transport(observation)
        symdefs = related(
            observation.object(observation.root).attributes.get("symdefs"), observation
        )
        observed_keys = {
            (str(item.attributes.get("type")), str(item.attributes.get("name")).casefold())
            for item in symdefs
            if item.attributes.get("type") in {"SHAPE", "FLASH"}
        }
        self.assertIn(("SHAPE", common_name.casefold()), observed_keys)
        self.assertIn(("FLASH", common_name.casefold()), observed_keys)
        decoded = decode(observation, authored.id, authored.name).sources
        self.assertEqual(masters(authored.masters, decoded.masters), ())
        self.assertEqual(
            tuple(item.document() for item in authored.padstacks),
            tuple(item.document() for item in decoded.padstacks),
        )
        second_source = decoded.write(root / "generation-two/sources", root / "state")
        second = build(second_source, root / "generation-two/result.dra", root / "state", runtime)
        second_observation = observe(second.output, root / "generation-two/independent", runtime)
        self._assert_no_private_transport(second_observation)
        generation_two = decode(second_observation, authored.id, authored.name).sources
        self.assertEqual(verify(decoded, generation_two), ())


if __name__ == "__main__":
    unittest.main()
