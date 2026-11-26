"""Package export companions must not replace the declared package drawing."""

import unittest
from unittest.mock import Mock, patch

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.board import components
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_reader import Decoded
from tests.fixtures.board_component import component_sources
from tests.support import temporary_directory


def board_observation():
    return Observation(
        "design",
        ("LAYOUT", "BOARD"),
        (
            NativeObject(
                "design",
                Fields(
                    (
                        ("components", None),
                        ("objType", "design"),
                        ("symdefs", (Foreign("package"),)),
                    )
                ),
                None,
            ),
            NativeObject(
                "package",
                Fields(
                    (("name", "R0402"), ("objType", "symdef"), ("pins", None), ("type", "PACKAGE"))
                ),
                None,
            ),
        ),
        (("paramDesign", Fields((("accuracy", 4), ("units", "millimeters")))),),
        (),
    )


def export_runtime(names):
    runtime = Mock(spec=Runtime)

    def export(directory, code, **kwargs):
        directory.mkdir(parents=True)
        for name in names:
            (directory / name).write_bytes(b"mock native export")

    runtime.run.side_effect = export
    return runtime


class BoardFlashExportTests(unittest.TestCase):
    def test_companion_drawing_is_not_independently_observed_as_the_package(self):
        authored = component_sources()
        observed = board_observation()
        runtime = export_runtime(("r0402.dra", "pdm_flash.dra"))
        independent = Observation("design", ("SYMBOL", "PACKAGE"), (), (), ())
        with temporary_directory() as root:
            staging = root / "acquisition"
            with (
                patch.object(components, "observe_footprint", return_value=independent) as observe,
                patch.object(
                    components, "decode_footprint", return_value=Decoded(authored, (), ())
                ) as decode,
            ):
                definitions = components.read_definitions(
                    observed, root / "input.brd", staging, runtime
                )
            observe.assert_called_once_with(
                staging / "R0402" / "native" / "r0402.dra",
                staging / "R0402" / "independent",
                runtime,
            )
            decode.assert_called_once_with(independent, EntityId("R0402"), "R0402")
            (definition,) = definitions
            self.assertEqual(definition.id, EntityId("R0402"))
            projected = Sources.resolved(definition.footprint)
            self.assertEqual(projected.units, authored.units)
            self.assertEqual(projected.design.without("source"), authored.design.without("source"))
            self.assertEqual(
                tuple(recipe.document(compact=False) for recipe in projected.padstacks),
                tuple(recipe.document(compact=False) for recipe in authored.padstacks),
            )
            self.assertEqual(
                tuple((pin.number, pin.padstack, pin.position) for pin in projected.pins),
                tuple((pin.number, pin.padstack, pin.position) for pin in authored.pins),
            )
            self.assertEqual(
                projected.artworks[0].entities[0].geometry,
                authored.artworks[0].entities[0].geometry,
            )
            self.assertEqual(projected.texts[0].value, authored.texts[0].value)
            self.assertEqual(projected.texts[0].position, authored.texts[0].position)

    def test_missing_package_refuses_before_observation_or_decoding(self):
        with temporary_directory() as root:
            with (
                patch.object(components, "observe_footprint") as observe,
                patch.object(components, "decode_footprint") as decode,
                self.assertRaises(PlainEDAError) as caught,
            ):
                components.read_definitions(
                    board_observation(),
                    root / "input.brd",
                    root / "acquisition",
                    export_runtime(("pdm_flash.dra",)),
                )
            self.assertEqual(caught.exception.diagnostic.code, "BOARD_UNSUPPORTED_NATIVE_COMPONENT")
            self.assertEqual(
                caught.exception.diagnostic.message,
                "Expected one independently exported embedded package.",
            )
            observe.assert_not_called()
            decode.assert_not_called()
            self.assertFalse((root / "acquisition" / "R0402" / "source").exists())
