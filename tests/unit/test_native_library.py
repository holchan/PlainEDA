"""Compiled resources must preserve the definition, independently from instances."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from plaineda.cli import command_interface
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId
from plaineda.footprint.artwork import Artwork, Entity, Kind, Line, Point
from plaineda.footprint.artwork import Path as Curve
from plaineda.footprint.operations import create
from plaineda.native.allegro.library import verify
from plaineda.native.allegro.names import NativeName
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from tests.support import temporary_directory


class NativeLibraryTests(unittest.TestCase):
    def test_native_names_remain_local_and_portable(self):
        self.assertEqual(NativeName.from_display("Contacts basics").value, "contacts-basics")
        self.assertEqual(NativeName.from_display("Peça 2").value, "peca-2")
        self.assertEqual(NativeName.from_display("CON").value, "package-con")
        self.assertEqual(NativeName.from_display("板"), NativeName.from_display("板"))
        self.assertLessEqual(len(NativeName.from_display("A" * 1000).value), 128)
        for name in ("", "CON", "../escape", "a b", "a.psm", "_a", "a" * 129):
            with self.subTest(name=name), self.assertRaises(PlainEDAError):
                NativeName(name)
        args = command_interface().root.parse_args(
            ["footprint", "build", "part", "--output", "native/part", "--library", "local=x"]
        )
        self.assertEqual(args.output, Path("native/part"))
        self.assertEqual(args.library, ["local=x"])

    def test_compiled_definition_is_checked_without_confusing_instance_identities(self):
        with temporary_directory() as root:
            footprint = create(root / "package", "Compiled judge", root / "state")
            path = footprint.root / "artwork.toml"
            artwork = Artwork("artwork", footprint.units, ())
            entity = Entity(
                EntityId("art:test"),
                Kind.LINE,
                "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                Curve((Line(Point(D(0), D(0)), Point(D(1), D(1))),)),
                D("0.1"),
            )
            footprint = replace(footprint, artworks=((path, replace(artwork, entities=(entity,))),))

            def fields(**values):
                return Fields(tuple(sorted(values.items())))

            board = NativeObject(
                "board",
                fields(
                    objType="design",
                    symdefs=(Foreign("definition"),),
                    symbols=(Foreign("instance"),),
                    padstacks=None,
                    pins=None,
                    text=None,
                ),
                None,
            )
            definition = NativeObject(
                "definition",
                fields(objType="symdef", type="PACKAGE", pins=None, children=(Foreign("line"),)),
                None,
            )
            line = NativeObject(
                "line",
                fields(objType="path", layer=entity.layer, segments=(Foreign("segment"),)),
                None,
            )
            segment = NativeObject(
                "segment",
                fields(
                    objType="line",
                    layer=entity.layer,
                    startEnd=((D(0), D(0)), (D(1), D(1))),
                    width=D("0.1"),
                ),
                None,
            )
            instance_line = replace(line, locator="instance-line")
            instance = NativeObject(
                "instance",
                fields(
                    objType="symbol",
                    symdef=Foreign("definition"),
                    xy=(0, 0),
                    rotation=0,
                    isMirrored=False,
                    pins=None,
                    children=(Foreign("instance-line"),),
                ),
                None,
            )
            observed = Observation(
                "board",
                ("LAYOUT", "BOARD"),
                (board, definition, line, segment, instance, instance_line),
                (),
                (),
                (("pin_text", ()), ("text_style_owners", ())),
            )
            verify(footprint, observed, observed)
            for changes in (
                {"width": D("0.2")},
                {"startEnd": ((D(0), D(0)), (D(1), D(2)))},
            ):
                changed = replace(
                    segment, attributes=fields(**dict(segment.attributes.entries) | changes)
                )
                with self.subTest(changes=changes), self.assertRaises(PlainEDAError):
                    verify(
                        footprint,
                        replace(
                            observed,
                            objects=(board, definition, line, changed, instance, instance_line),
                        ),
                        observed,
                    )
            missing = replace(
                definition,
                attributes=fields(objType="symdef", type="PACKAGE", pins=None, children=None),
            )
            with self.assertRaises(PlainEDAError):
                verify(
                    footprint,
                    replace(
                        observed, objects=(board, missing, line, segment, instance, instance_line)
                    ),
                    observed,
                )


if __name__ == "__main__":
    unittest.main()
