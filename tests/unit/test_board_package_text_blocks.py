"""Package text numbers and drawing allocation share one native Board table."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.board import model as m
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.core.values import EntityId
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.board import components, drawing, library
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from tests.fixtures.board_component import component_board, component_sources
from tests.support import temporary_directory


class BoardPackageTextBlockTests(unittest.TestCase):
    def observed(self, *, definition_block="21", occurrence_pin_block="21", width=D(1), name=""):
        def obj(key, **fields):
            return NativeObject(key, Fields(tuple(fields.items())), None)

        def text(key, parent, value, block, x, y, justify, layer):
            return obj(
                key,
                objType="text",
                parent=Foreign(parent),
                text=value,
                textBlock=block,
                xy=(D(x), D(y)),
                layer=layer,
                justify=justify,
                rotation=D(0),
                isMirrored=None,
                mirrorType="NO",
            )

        return Observation(
            "root",
            ("LAYOUT", "BOARD"),
            (
                obj("root", symdefs=(Foreign("package"),), components=(Foreign("component"),)),
                obj(
                    "package",
                    name="R0402",
                    type="PACKAGE",
                    children=(Foreign("ref"),),
                    pins=(Foreign("pin"),),
                ),
                obj("component", name="R1", symbol=Foreign("symbol")),
                obj("symbol", children=(Foreign("placed-ref"),), pins=(Foreign("placed-pin"),)),
                obj("pin", number="1"),
                obj("placed-pin", number="1"),
                text(
                    "ref",
                    "package",
                    "REF*",
                    definition_block,
                    "0",
                    "-4",
                    "LEFT",
                    "REF DES/ASSEMBLY_TOP",
                ),
                text("label", "pin", "1", "21", "0", "0", "CENTER", "PACKAGE GEOMETRY/PIN_NUMBER"),
                text(
                    "placed-ref", "symbol", "R1", "21", "20", "16", "LEFT", "REF DES/ASSEMBLY_TOP"
                ),
                text(
                    "placed-label",
                    "placed-pin",
                    "1",
                    occurrence_pin_block,
                    "20",
                    "20",
                    "CENTER",
                    "PACKAGE GEOMETRY/PIN_NUMBER",
                ),
            ),
            (
                (
                    "paramTextBlock:21",
                    Fields(
                        (
                            ("width", width),
                            ("height", D(".5")),
                            ("photoWidth", D(".1")),
                            ("charSpace", D(".1")),
                            ("lineSpace", D(1)),
                        )
                    ),
                ),
            ),
            (),
            (
                (
                    "pin_text",
                    (
                        (Foreign("pin"), (Foreign("label"),)),
                        (Foreign("placed-pin"), (Foreign("placed-label"),)),
                    ),
                ),
                ("text-block-name:paramTextBlock:21", name),
            ),
        )

    def test_independent_owners_binding_complete_values_and_nearby_control(self):
        with temporary_directory() as root:
            board = component_board(root)
            source = component_sources()
            block = replace(source.text_blocks[0], index=20, width=D(1))
            source = replace(
                source,
                text_blocks=(block,),
                pins=(
                    replace(
                        source.pins[0],
                        position=Point(D(0), D(0)),
                        presentation=replace(
                            source.pins[0].presentation, block=21, justify="CENTER"
                        ),
                    ),
                ),
                texts=(replace(source.texts[0], position=Point(D(0), D(-4))),),
            )
            footprint = source.write(root / "checked", root / "state")
            board = replace(board, footprints=(m.FootprintDefinition(footprint.id, footprint),))
            components.verify_text(board, self.observed())
            for changes, path in (
                ({"definition_block": "17"}, ".text"),
                ({"occurrence_pin_block": "17"}, ".pins[1].presentation"),
                ({"width": D("1.2")}, ".parameters.text_blocks"),
                ({"name": "CHANGED"}, ".parameters.text_blocks"),
            ):
                with self.subTest(changes=changes), self.assertRaises(PlainEDAError) as caught:
                    components.verify_text(board, self.observed(**changes))
                self.assertEqual(
                    caught.exception.diagnostic.code, "BOARD_NATIVE_PACKAGE_TEXT_MISMATCH"
                )
                self.assertTrue(
                    caught.exception.diagnostic.location.startswith("footprints[R0402]")
                )
                self.assertTrue(caught.exception.diagnostic.location.endswith(path))
                if "block" in next(iter(changes)):
                    self.assertIn("21", caught.exception.diagnostic.message)
                    self.assertIn("17", caught.exception.diagnostic.message)
            implicit = replace(
                source,
                pins=(
                    replace(
                        source.pins[0], presentation=replace(source.pins[0].presentation, block=1)
                    ),
                ),
            ).write(root / "implicit-pin-label", root / "state")
            implicit_board = replace(
                board, footprints=(m.FootprintDefinition(implicit.id, implicit),)
            )
            with self.assertRaises(PlainEDAError) as caught:
                components.verify_text(implicit_board, self.observed())
            self.assertIn("numbers [1]", caught.exception.diagnostic.message)
            self.assertIn("['21']", caught.exception.diagnostic.message)

    def test_pin_only_block_is_retained_and_unused_blocks_are_omitted(self):
        source = component_sources()
        reference = source.text_blocks[0]
        label = replace(reference, id=EntityId("pin-labels"), index=20, height=D(".7"))
        unused = replace(reference, id=EntityId("unused"), index=21)
        source = replace(
            source,
            text_blocks=(reference, label, unused),
            pins=tuple(
                replace(pin, presentation=replace(pin.presentation, block=21))
                for pin in source.pins
            ),
        )
        self.assertEqual(components.definition_sources(source).text_blocks, (reference, label))

    def test_receiving_table_is_prepared_before_any_package_placement(self):
        with temporary_directory() as root:
            board = component_board(root)
            code = "\n".join(components.plan(board))
            self.assertIn("paramTextBlock:17", code)
            self.assertLess(code.index("paramTextBlock:17"), code.index("axlDBCreateSymbol"))
            self.assertIn("axlDBTextBlockSetName 17 nil", code)

    def test_implicit_pin_block_one_is_reserved_from_drawing_allocation(self):
        with temporary_directory() as root:
            board = component_board(root)
            board = replace(
                board,
                drawing=m.BoardDrawing(
                    texts=(
                        m.Text("note", Point(D(0), D(0)), "BOARD GEOMETRY/SILKSCREEN_TOP", D(2)),
                    )
                ),
            )
            code = "\n".join(drawing.plan(board))
            self.assertNotIn('paramTextBlock:1"', code)
            self.assertIn('paramTextBlock:2"', code)

    def test_pin_only_default_is_sparse_only_after_independent_value_comparison(self):
        source = component_sources()
        reference = source.text_blocks[0]
        default = replace(reference, id=EntityId("pin-default"), index=0, width=D(1))
        source = replace(source, text_blocks=(reference, default))
        observed = self.observed()
        defaults = replace(
            observed,
            parameters=(("paramTextBlock:1", observed.parameters[0][1]),),
            inventory=(),
        )
        self.assertEqual(components.definition_sources(source, defaults).text_blocks, (reference,))
        changed = replace(source, text_blocks=(reference, replace(default, name="AUTHORED")))
        self.assertEqual(len(components.definition_sources(changed, defaults).text_blocks), 2)

    def test_drawing_does_not_overwrite_a_package_slot(self):
        with temporary_directory() as root:
            board = component_board(root)
            source = Sources.resolved(board.footprints[0].footprint)
            first = replace(source.text_blocks[0], index=0)
            source = replace(
                source,
                text_blocks=(first,),
                texts=tuple(replace(item, block_number=1) for item in source.texts),
            )
            footprint = source.write(root / "slot-one", root / "state")
            board = replace(
                board,
                footprints=(m.FootprintDefinition(footprint.id, footprint),),
                drawing=m.BoardDrawing(
                    texts=(
                        m.Text(
                            "note", Point(D(0), D(0)), "BOARD GEOMETRY/SILKSCREEN_TOP", height=D(2)
                        ),
                    )
                ),
            )
            code = "\n".join(drawing.plan(board))
            self.assertNotIn('paramTextBlock:1"', code)
            self.assertIn('paramTextBlock:2"', code)

    def test_shared_number_compares_complete_values_and_locates_definition(self):
        with temporary_directory() as root:
            board = component_board(root)
            source = Sources.resolved(board.footprints[0].footprint)
            for field, value in (("name", "LABELS"), ("character_spacing", D(".2"))):
                changed = replace(source.text_blocks[0], **{field: value})
                footprint = replace(source, id=EntityId("OTHER"), text_blocks=(changed,)).write(
                    root / field, root / "state"
                )
                conflict = replace(
                    board,
                    footprints=(
                        *board.footprints,
                        m.FootprintDefinition(EntityId("OTHER"), footprint),
                    ),
                )
                with self.subTest(field=field), self.assertRaises(PlainEDAError) as caught:
                    library.validate(conflict)
                self.assertIn("footprints[OTHER]", caught.exception.diagnostic.location)
                self.assertIn("17", caught.exception.diagnostic.message)
