"""Numbered pin defaults preserve independent field authorship and mechanical facts."""

import unittest

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import freeze, table
from plaineda.footprint.contacts import Pin
from plaineda.footprint.schema import validate


class PinPoseTests(unittest.TestCase):
    def document(self, **pose):
        return table(
            freeze(
                {
                    "schema": "plaineda/footprint-pins/1",
                    "pins": [
                        {
                            "kind": "NUMBERED",
                            "number": "P1",
                            "padstack": "LAND",
                            "x": 0,
                            "y": 0,
                            **pose,
                        }
                    ],
                }
            )
        )

    def test_each_pose_field_retains_its_authorship_through_writing(self):
        for pose in (
            {},
            {"rotation": 0},
            {"mirrored": False},
            {"rotation": 0, "mirrored": False},
            {"rotation": 135, "mirrored": True},
        ):
            with self.subTest(pose=pose):
                document = self.document(**pose)
                validate(document)
                (pin,) = Pin.read_all(document)
                written = pin.source_document()
                for field, default in (("rotation", 0), ("mirrored", False)):
                    self.assertEqual(pin.document().get(field), pose.get(field, default))
                    self.assertEqual(written.get(field), pose.get(field))
                (reread,) = Pin.read_all(document.with_field("pins", (written,)))
                self.assertEqual(reread.source_document(), written)

    def test_present_invalid_types_and_missing_mechanical_pose_are_refused(self):
        for pose in ({"rotation": False}, {"mirrored": 0}, {"rotation": "0"}):
            with self.subTest(pose=pose), self.assertRaises(PlainEDAError):
                validate(self.document(**pose))
        for pose in ({}, {"rotation": 0}, {"mirrored": False}):
            document = self.document(**pose)
            row = (
                table(document.require("pins")[0])
                .without("number")
                .with_field("kind", "MECHANICAL")
            )
            with self.assertRaises(PlainEDAError):
                validate(document.with_field("pins", (row,)))
