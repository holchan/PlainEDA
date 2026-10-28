"""Only unordered void membership may change; every native field is still audited."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.native.allegro.board.audit import differences
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation


def observation(reverse=False):
    root = NativeObject("root", Fields((("objType", "design"),)), None)
    owner = NativeObject(
        "shape",
        Fields(
            (
                ("objType", "shape"),
                ("voids", tuple(Foreign(name) for name in (("b", "a") if reverse else ("a", "b")))),
            )
        ),
        None,
    )
    children = []
    for name, x in (("b", 5), ("a", 1)) if reverse else (("a", 1), ("b", 5)):
        children.extend(
            (
                NativeObject(
                    name,
                    Fields(
                        (
                            ("objType", "polygon"),
                            ("parent", Foreign("shape")),
                            ("segments", (Foreign(name + "-arc"),)),
                        )
                    ),
                    None,
                ),
                NativeObject(
                    name + "-arc",
                    Fields(
                        (
                            ("objType", "arc"),
                            ("parent", Foreign(name)),
                            ("isCircle", True),
                            ("xy", (D(x), D(1))),
                            ("radius", D(1)),
                        )
                    ),
                    None,
                ),
            )
        )
    return Observation(
        "root",
        ("LAYOUT", "BOARD"),
        (root, owner, *children),
        (("paramDesign", Fields((("accuracy", 4), ("units", "millimeters")))),),
        (),
        (),
    )


class BoardVoidOrderTests(unittest.TestCase):
    def test_insertion_order_is_not_void_semantics(self):
        self.assertEqual(differences(observation(), observation(True)), ())

    def test_geometry_extra_fields_properties_parent_and_multiplicity_remain_exact(self):
        value = observation()
        arc = value.objects[3]
        hole = value.objects[2]
        cases = (
            replace(arc, attributes=Fields((*arc.attributes.entries[:-1], ("radius", D(2))))),
            replace(
                arc, attributes=Fields((*arc.attributes.entries, ("unknownPersistentField", True)))
            ),
            replace(arc, properties=(("AUTHOR", "changed"),)),
            replace(
                hole,
                attributes=Fields(
                    (
                        ("objType", "polygon"),
                        ("parent", Foreign("root")),
                        ("segments", (Foreign("a-arc"),)),
                    )
                ),
            ),
        )
        for changed in cases:
            objects = tuple(
                changed if item.locator == changed.locator else item for item in value.objects
            )
            with self.subTest(changed=changed):
                self.assertTrue(differences(value, replace(value, objects=objects)))
        owner = value.objects[1]
        duplicate = replace(
            owner,
            attributes=Fields(
                (("objType", "shape"), ("voids", (Foreign("a"), Foreign("a"), Foreign("b"))))
            ),
        )
        self.assertTrue(
            differences(
                value, replace(value, objects=(value.objects[0], duplicate, *value.objects[2:]))
            )
        )
