"""Enumeration is not identity; ordered geometry and every residual fact survive."""

import unittest
from dataclasses import replace

from plaineda.native.allegro.board.audit import differences
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation


def graph():
    def obj(key, kind, **fields):
        return NativeObject(key, Fields(tuple(sorted({"objType": kind, **fields}.items()))), None)

    return Observation(
        "root",
        ("LAYOUT", "BOARD"),
        (
            obj(
                "root",
                "design",
                nets=(Foreign("a"), Foreign("b")),
                components=(Foreign("u1"), Foreign("u2")),
                groups=(Foreign("g"), Foreign("h")),
            ),
            obj("a", "net", name="A", branches=(Foreign("ba"), Foreign("bb"))),
            obj("b", "net", name="B"),
            obj("ba", "branch", net=Foreign("a"), children=(Foreign("p"), Foreign("q"))),
            obj("bb", "branch", net=Foreign("a"), children=(Foreign("r"),)),
            obj("p", "path", parent=Foreign("ba"), segments=(Foreign("l1"), Foreign("l2"))),
            obj("q", "path", parent=Foreign("ba"), segments=()),
            obj("r", "path", parent=Foreign("bb"), segments=()),
            obj("l1", "line", parent=Foreign("p"), start=1, end=2),
            obj("l2", "line", parent=Foreign("p"), start=2, end=3),
            obj("u1", "component", name="U1", parentGroups=(Foreign("g"),)),
            obj("u2", "component", name="U2", parentGroups=(Foreign("g"),)),
            obj("g", "group", name="GROUP", groupMembers=(Foreign("u1"), Foreign("u2"))),
            obj("h", "group", name="OTHER"),
        ),
        (),
        (Foreign("p"), Foreign("q")),
        (),
    )


def edited(value, key, **changes):
    return replace(
        value,
        objects=tuple(
            replace(
                item,
                attributes=Fields(
                    tuple(sorted({**dict(item.attributes.entries), **changes}.items()))
                ),
            )
            if item.locator == key
            else item
            for item in value.objects
        ),
    )


class BoardOrderTests(unittest.TestCase):
    def test_generated_function_counter_does_not_hide_slot_pin_property_or_owner_changes(self):
        value = edited(
            graph(),
            "u1",
            **{
                "class": "IC",
                "package": "LOCAL",
                "deviceType": "LOCAL_DEVICE",
                "functions": (Foreign("function"),),
            },
        )
        value = replace(
            value,
            objects=(
                *value.objects,
                NativeObject(
                    "function",
                    Fields(
                        tuple(
                            sorted(
                                {
                                    "objType": "function",
                                    "name": "TF-1",
                                    "parent": Foreign("u1"),
                                    "slot": "G1",
                                    "type": "MODEL",
                                    "pins": (Foreign("fp"),),
                                }.items()
                            )
                        )
                    ),
                    None,
                ),
                NativeObject(
                    "fp",
                    Fields(
                        (
                            ("objType", "functionPin"),
                            ("parent", Foreign("function")),
                            ("name", "1"),
                            ("use", "BI"),
                            ("pin", Foreign("contact")),
                        )
                    ),
                    None,
                ),
                NativeObject("contact", Fields((("objType", "pin"), ("number", "1"))), None),
            ),
        )
        renamed = edited(value, "function", name="TF-932")
        self.assertEqual(differences(value, renamed), ())
        for key, changes in (
            ("function", {"slot": "G2"}),
            ("function", {"type": "OTHER"}),
            ("function", {"name": "AUTHORED"}),
            ("function", {"parent": Foreign("u2")}),
            ("fp", {"use": "LOADIN"}),
            ("fp", {"name": "2"}),
            ("fp", {"pin": Foreign("u2")}),
            ("u1", {"deviceType": "OTHER"}),
            ("u1", {"functions": (Foreign("function"), Foreign("function"))}),
        ):
            with self.subTest(key=key, changes=changes):
                self.assertTrue(differences(value, edited(renamed, key, **changes)))
        changed = replace(
            renamed,
            objects=tuple(
                replace(item, properties=(("AUTHOR", "changed"),))
                if item.locator == "function"
                else item
                for item in renamed.objects
            ),
        )
        self.assertTrue(differences(value, changed))

    def test_definition_occurrence_memberships_are_unordered_but_multiplicity_and_pose_stay_exact(
        self,
    ):
        value = edited(
            graph(), "root", symdefs=(Foreign("package"),), compdefs=(Foreign("device"),)
        )
        value = replace(
            value,
            objects=(
                *value.objects,
                NativeObject(
                    "package",
                    Fields((("objType", "symdef"), ("instances", (Foreign("s1"), Foreign("s2"))))),
                    None,
                ),
                NativeObject(
                    "device",
                    Fields(
                        (("objType", "compdef"), ("components", (Foreign("u1"), Foreign("u2"))))
                    ),
                    None,
                ),
                NativeObject(
                    "s1", Fields((("objType", "symbol"), ("refdes", "U1"), ("xy", (1, 2)))), None
                ),
                NativeObject(
                    "s2", Fields((("objType", "symbol"), ("refdes", "U2"), ("xy", (3, 4)))), None
                ),
            ),
        )
        reordered = edited(value, "package", instances=(Foreign("s2"), Foreign("s1")))
        reordered = edited(reordered, "device", components=(Foreign("u2"), Foreign("u1")))
        self.assertEqual(differences(value, reordered), ())
        self.assertTrue(differences(value, edited(reordered, "s2", xy=(3, 5))))
        self.assertTrue(
            differences(
                value, edited(reordered, "device", components=(Foreign("u1"), Foreign("u1")))
            )
        )
        self.assertTrue(
            differences(value, edited(reordered, "package", instances=(Foreign("s1"),)))
        )

    def test_embedded_native_library_origins_are_locators_while_other_properties_remain_exact(self):
        value = graph()
        package = NativeObject(
            "package",
            Fields((("objType", "symdef"), ("type", "PACKAGE"), ("name", "LOCAL"))),
            (("LIBRARY_PATH", "old/library.psm"),),
        )
        before = replace(value, objects=(*value.objects, package))
        for props in (None, (("LIBRARY_PATH", "moved/library.psm"),)):
            after = replace(value, objects=(*value.objects, replace(package, properties=props)))
            self.assertEqual(differences(before, after), ())
        altered = replace(
            value, objects=(*value.objects, replace(package, properties=(("AUTHOR", "changed"),)))
        )
        self.assertTrue(differences(before, altered))
        root = value.objects[0]
        root_a = replace(
            value, objects=(replace(root, properties=(("LIBRARY_PATH", "A"),)), *value.objects[1:])
        )
        root_b = replace(
            value, objects=(replace(root, properties=(("LIBRARY_PATH", "B"),)), *value.objects[1:])
        )
        self.assertTrue(differences(root_a, root_b))

    def test_stackup_collection_is_unordered_but_physical_layer_order_is_exact(self):
        value = graph()
        rows = (("PRIMARY", (Foreign("a"), Foreign("b"))), ("SECONDARY", (Foreign("a"),)))
        before = replace(value, inventory=(("board_stackups", rows),))
        self.assertEqual(
            differences(
                before, replace(value, inventory=(("board_stackups", tuple(reversed(rows))),))
            ),
            (),
        )
        changed = (("PRIMARY", (Foreign("b"), Foreign("a"))), rows[1])
        self.assertTrue(
            differences(before, replace(value, inventory=(("board_stackups", changed),)))
        )

    def test_all_object_enumerations_and_characterized_memberships_are_unordered(self):
        value = graph()
        for key, field in (
            ("root", "nets"),
            ("root", "components"),
            ("root", "groups"),
            ("a", "branches"),
            ("ba", "children"),
            ("g", "groupMembers"),
        ):
            members = value.object(key).attributes.get(field)
            reordered = edited(value, key, **{field: tuple(reversed(members))})
            reordered = replace(
                reordered,
                objects=tuple(reversed(reordered.objects)),
                selected=tuple(reversed(value.selected)),
            )
            with self.subTest(field=field):
                self.assertEqual(differences(value, reordered), ())

    def test_design_drc_membership_is_unordered_but_preserves_markers_and_multiplicity(self):
        value = graph()
        markers = (
            NativeObject(
                "drc-a",
                Fields((("location", (1, 2)), ("message", "inside region"), ("objType", "drc"))),
                None,
            ),
            NativeObject(
                "drc-b",
                Fields((("location", (3, 4)), ("message", "bridge segment"), ("objType", "drc"))),
                None,
            ),
        )
        value = replace(value, objects=(*value.objects, *markers))
        value = edited(value, "root", drcs=(Foreign("drc-a"), Foreign("drc-b")))

        reordered = edited(value, "root", drcs=(Foreign("drc-b"), Foreign("drc-a")))
        self.assertEqual(differences(value, reordered), ())

        duplicated = edited(value, "root", drcs=(Foreign("drc-a"), Foreign("drc-a")))
        self.assertTrue(differences(value, duplicated))

        edited_marker = replace(
            value,
            objects=tuple(
                replace(
                    item,
                    attributes=Fields(
                        (("location", (3, 4)), ("message", "changed"), ("objType", "drc"))
                    ),
                )
                if item.locator == "drc-b"
                else item
                for item in value.objects
            ),
        )
        self.assertTrue(differences(value, edited_marker))

    def test_ordered_segments_unknown_sequences_multiplicity_and_cross_references_survive(self):
        value = graph()
        for candidate in (
            edited(value, "p", segments=(Foreign("l2"), Foreign("l1"))),
            edited(value, "root", nets=(Foreign("a"), Foreign("a"), Foreign("b"))),
            edited(value, "q", parent=Foreign("bb")),
            edited(value, "l1", unknownPersistent=42),
            replace(value, selected=(Foreign("p"), Foreign("p"), Foreign("q"))),
        ):
            with self.subTest(candidate=candidate):
                self.assertTrue(differences(value, candidate))
        unknown = edited(value, "root", futureSequence=(Foreign("a"), Foreign("b")))
        self.assertTrue(
            differences(
                unknown, edited(unknown, "root", futureSequence=(Foreign("b"), Foreign("a")))
            )
        )

    def test_native_addresses_do_not_supply_tie_breakers(self):
        value = graph()
        addresses = {item.locator: "other:" + item.locator for item in value.objects}

        def change(raw):
            if isinstance(raw, Foreign):
                return Foreign(addresses[raw.representation])
            if isinstance(raw, tuple):
                return tuple(change(part) for part in raw)
            return raw

        relocated = replace(
            value,
            root=addresses[value.root],
            objects=tuple(
                replace(
                    item,
                    locator=addresses[item.locator],
                    attributes=Fields(
                        tuple(
                            (name, change(raw)) for name, raw in reversed(item.attributes.entries)
                        )
                    ),
                )
                for item in reversed(value.objects)
            ),
            selected=change(value.selected),
        )
        self.assertEqual(differences(value, relocated), ())

    def test_ambiguous_symmetry_refuses_and_duplicate_properties_cannot_disappear(self):
        value = graph()
        anonymous = NativeObject("unknown-a", Fields((("objType", "unknown"),)), None)
        ambiguous = replace(
            value, objects=(*value.objects, anonymous, replace(anonymous, locator="unknown-b"))
        )
        self.assertEqual(differences(ambiguous, ambiguous)[0].category, "unclassified-native-state")
        root = value.objects[0]
        before = replace(
            value, objects=(replace(root, properties=(("AUTHOR", "keep"),)), *value.objects[1:])
        )
        duplicate = replace(
            value,
            objects=(
                replace(root, properties=(("AUTHOR", "keep"), ("AUTHOR", "keep"))),
                *value.objects[1:],
            ),
        )
        self.assertTrue(differences(before, duplicate))
