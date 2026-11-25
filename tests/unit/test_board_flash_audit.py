"""Board audit must prove typed FLASH preservation before comparing raw records."""

import unittest
from dataclasses import replace
from decimal import Decimal as D

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.native.allegro.board import audit, flash
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from tests.unit.test_board_flash_acquisition import circle_path, edited, observation


def dictionary(name, **changes):
    fields = {
        "objType": "PropDict",
        "name": name,
        "dataType": "STRING",
        "objects": ("symdefs",),
        "range": None,
        "units": None,
        "readOnly": True,
        "write": None,
        "useCount": 1,
        **changes,
    }
    return tuple(part for pair in sorted(fields.items()) for part in pair)


def inventory(value, **changes):
    return replace(value, inventory=tuple(sorted({**dict(value.inventory), **changes}.items())))


def properties(value, key, rows):
    return replace(
        value,
        objects=tuple(
            replace(item, properties=rows) if item.locator == key else item
            for item in value.objects
        ),
    )


def complete_observation():
    """Complete the shared fixture's inactive drill fields and audit inventories locally."""
    value = edited(
        observation(),
        "recipe",
        actualHoleTolerance=None,
        actualSlotWidth=None,
        actualSlotHeight=None,
        actualSlotHeightTolerance=None,
        holeCounterDiameter=D(0),
        holeCounterDepth=D(0),
        holeCounterAngle=0,
        holeCounterTolerance=(D(0), D(0)),
        holeCounterFromBottom=None,
        backdrillFigureName=None,
        backdrillFigureChar=None,
        backdrillFigureWidth=None,
        backdrillFigureHeight=None,
    )
    value = edited(edited(value, "regular", figure=None), "thermal", figure=None)
    return inventory(
        value,
        property_definitions=tuple(
            dictionary(name) for name in ("SHAPE_X_OFF", "SHAPE_Y_OFF", "LIBRARY_PATH")
        ),
        property_visibility=(),
        **{"board-pad-geometry:regular": (), "board-pad-geometry:thermal": ()},
    )


def two_recipe_observation():
    value = complete_observation()
    remap = {"recipe": "recipe2", "regular": "regular2", "thermal": "thermal2", "pin": "pin2"}

    def reference(raw):
        if isinstance(raw, Foreign):
            return Foreign(remap.get(raw.representation, raw.representation))
        if isinstance(raw, tuple):
            return tuple(reference(part) for part in raw)
        return raw

    clones = tuple(
        replace(
            value.object(key),
            locator=target,
            attributes=Fields(
                tuple(
                    (
                        name,
                        "SECOND_PAD"
                        if name == "name" and key in {"recipe", "pin"}
                        else reference(raw),
                    )
                    for name, raw in value.object(key).attributes.entries
                )
            ),
        )
        for key, target in remap.items()
    )
    value = replace(value, objects=(*value.objects, *clones))
    value = edited(value, "design", padstacks=(Foreign("recipe"), Foreign("recipe2")))
    value = edited(value, "package", pins=(Foreign("pin"), Foreign("pin2")))
    rows = dict(value.inventory)["pad_queries"]
    return inventory(
        value,
        pad_queries=(*rows, reference(rows[0])),
        **{
            "board-pad-geometry:regular2": (),
            "board-pad-geometry:thermal2": (),
            "pad-outline:thermal2": dict(value.inventory)["pad-outline:thermal"],
        },
    )


def with_save_versions(value, package="123", master="456"):
    definitions = (
        *dict(value.inventory)["property_definitions"],
        dictionary("VERSION_ID", dataType="INTEGER"),
    )
    value = inventory(value, property_definitions=definitions)
    value = properties(value, "package", (("VERSION_ID", package),))
    return properties(value, "flash", (*value.object("flash").properties, ("VERSION_ID", master)))


def package_pin_presentations():
    value = with_save_versions(complete_observation())
    rectangle = (
        D(0),
        tuple(
            ((D(x), D(y)), None, None, D(0))
            for x, y in (
                ("-.25", "-.3"),
                (".25", "-.3"),
                (".25", ".3"),
                ("-.25", ".3"),
                ("-.25", "-.3"),
            )
        ),
    )
    pads = []
    geometry = {}
    for index in range(12):
        kind = "regular" if index % 2 == 0 else "thermal"
        locator = f"effective-pad:{index}"
        paths = (rectangle,) if kind == "regular" else (circle_path(3), circle_path(1))
        figures = tuple(Foreign(f"effective-path:{index}:{part}") for part in range(len(paths)))
        source = value.object(kind)
        pads.append(
            replace(
                source,
                locator=locator,
                attributes=Fields(
                    tuple(
                        sorted(
                            {
                                **dict(source.attributes.entries),
                                "readOnly": True,
                                "figure": figures,
                            }.items()
                        )
                    )
                ),
            )
        )
        geometry["board-pad-geometry:" + locator] = tuple(zip(figures, paths, strict=True))
    text = NativeObject(
        "pin-number",
        Fields(
            tuple(
                sorted(
                    {
                        "objType": "text",
                        "layer": "PACKAGE GEOMETRY/PIN_NUMBER",
                        "text": "1",
                        "textBlock": "1",
                        "parent": Foreign("pin"),
                        "readOnly": True,
                        "xy": (D("-.5"), D(0)),
                        "rotation": D(0),
                        "justify": "LEFT",
                        "isMirrored": None,
                    }.items()
                )
            )
        ),
        None,
    )
    value = replace(value, objects=(*value.objects, *pads, text))
    value = edited(value, "pin", readOnly=True, pads=tuple(Foreign(pad.locator) for pad in pads))
    return inventory(value, **geometry)


class BoardFlashAuditTests(unittest.TestCase):
    def assert_unclassified(self, expected, actual):
        changes = audit.differences(expected, actual)
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].category, "unclassified-native-state")
        return changes[0]

    def test_complete_registered_flash_and_independent_recipe_compare(self):
        value = complete_observation()
        masters, recipes = flash.resources(value)
        self.assertEqual(len(masters.values[0].artwork.entities), 2)
        thermal = next(pad for pad in recipes.padstacks[0].pads if pad.category == "THERMAL")
        self.assertEqual(thermal.offset, Point(D(".25"), D("-.5")))
        self.assertNotEqual(thermal.offset, masters.frames[0][1])
        self.assertEqual(audit.differences(value, value), ())

    def test_removed_duplicate_child_or_void_is_refused_even_for_identical_raw_records(self):
        value = complete_observation()
        cases = (
            edited(value, "flash", children=None),
            edited(value, "flash", children=(Foreign("outer"), Foreign("outer"))),
            edited(value, "outer", voids=None),
            edited(value, "outer", voids=(Foreign("void"), Foreign("void"))),
        )
        for candidate in cases:
            with self.subTest(candidate=candidate):
                self.assert_unclassified(candidate, candidate)

    def test_consistently_removed_void_still_changes_typed_master_geometry(self):
        value = complete_observation()
        candidate = edited(value, "outer", voids=None)
        candidate = replace(
            candidate,
            objects=tuple(
                item for item in candidate.objects if item.locator not in {"void", "void-arc"}
            ),
        )
        candidate = inventory(candidate, **{"pad-outline:thermal": (circle_path(3),)})
        flash.resources(candidate)
        self.assert_unclassified(value, candidate)

    def test_registration_change_is_compared_before_generic_records(self):
        value = complete_observation()
        rows = value.object("flash").properties
        candidate = properties(
            value,
            "flash",
            tuple(
                (name, "1.500000 MILLIMETERS" if name == "SHAPE_X_OFF" else raw)
                for name, raw in rows
            ),
        )
        change = self.assert_unclassified(value, candidate)
        self.assertIn("registration", change.reason)

    def test_independent_offset_change_with_matching_outline_is_still_refused(self):
        value = complete_observation()
        center = Point(D(".5"), D("-.5"))
        candidate = edited(value, "thermal", offset=(center.x, center.y))
        candidate = inventory(
            candidate, **{"pad-outline:thermal": (circle_path(3, center), circle_path(1, center))}
        )
        flash.resources(candidate)
        change = self.assert_unclassified(value, candidate)
        self.assertIn("independent offsets", change.reason)

    def test_read_only_library_origin_is_incidental_only_on_the_proven_master(self):
        value = complete_observation()
        rows = value.object("flash").properties
        before = properties(value, "flash", (*rows, ("LIBRARY_PATH", "old/master.fsm")))
        after = properties(value, "flash", (*rows, ("LIBRARY_PATH", "relocated/master.fsm")))
        self.assertEqual(flash.incidental_library_paths(before), frozenset({"flash"}))
        self.assertEqual(audit.differences(before, after), ())
        self.assertEqual(audit.differences(before, value), ())
        before = properties(before, "outer", (("LIBRARY_PATH", "old/member"),))
        after = properties(after, "outer", (("LIBRARY_PATH", "new/member"),))
        self.assertTrue(audit.differences(before, after))

    def test_missing_wrong_type_or_writable_registration_and_origin_dictionaries_refuse(self):
        value = complete_observation()
        value = properties(
            value, "flash", (*value.object("flash").properties, ("LIBRARY_PATH", "master.fsm"))
        )
        for name in ("SHAPE_X_OFF", "LIBRARY_PATH"):
            for replacement in (
                None,
                dictionary(name, dataType="INTEGER"),
                dictionary(name, readOnly=None, write=True),
            ):
                rows = tuple(
                    replacement if Fields.from_native(row).get("name") == name else row
                    for row in dict(value.inventory)["property_definitions"]
                )
                candidate = inventory(
                    value, property_definitions=tuple(row for row in rows if row is not None)
                )
                with self.subTest(name=name, replacement=replacement):
                    self.assert_unclassified(candidate, candidate)

    def test_writable_master_property_remains_exact(self):
        value = complete_observation()
        definitions = (
            *dict(value.inventory)["property_definitions"],
            dictionary("AUTHOR", readOnly=None, write=True),
        )
        value = inventory(value, property_definitions=definitions, property_visibility=("AUTHOR",))
        rows = value.object("flash").properties
        before = properties(value, "flash", (*rows, ("AUTHOR", "one")))
        after = properties(value, "flash", (*rows, ("AUTHOR", "two")))
        self.assertEqual(audit.differences(before, before), ())
        self.assert_unclassified(before, after)

    def test_missing_or_wrong_kind_thermal_reference_refuses(self):
        value = complete_observation()
        for candidate in (
            edited(value, "thermal", name="ABSENT", flash="ABSENT"),
            edited(value, "thermal", figureName="SHAPE"),
            edited(value, "pin", definition=Foreign("flash")),
            edited(value, "flash", type="SHAPE"),
        ):
            with self.subTest(candidate=candidate):
                self.assert_unclassified(value, candidate)

    def test_no_flash_does_not_require_thermal_units_or_dictionary_inventories(self):
        value = Observation(
            "root",
            ("LAYOUT", "BOARD"),
            (NativeObject("root", Fields((("objType", "design"),)), None),),
            (),
            (),
            (),
        )
        self.assertEqual(audit.differences(value, value), ())

    def test_two_real_recipes_reorder_but_changed_values_or_multiplicity_refuse(self):
        value = two_recipe_observation()
        _, recipes = flash.resources(value)
        self.assertEqual(len(recipes.padstacks), 2)
        reversed_recipes = replace(recipes, padstacks=tuple(reversed(recipes.padstacks)))
        self.assertEqual(flash.recipe_documents(recipes), flash.recipe_documents(reversed_recipes))
        duplicated = replace(recipes, padstacks=(*recipes.padstacks, recipes.padstacks[0]))
        self.assertNotEqual(flash.recipe_documents(recipes), flash.recipe_documents(duplicated))
        after = edited(value, "design", padstacks=(Foreign("recipe2"), Foreign("recipe")))
        after = inventory(after, pad_queries=tuple(reversed(dict(after.inventory)["pad_queries"])))
        self.assertEqual(audit.differences(value, after), ())
        changed = edited(after, "recipe2", spanLockCount=1)
        flash.resources(changed)
        self.assertIn(
            "Complete used thermal recipes changed", self.assert_unclassified(value, changed).reason
        )

    def test_save_versions_vary_only_for_proven_package_and_flash_owners(self):
        before = with_save_versions(complete_observation())
        after = with_save_versions(complete_observation(), package="999", master="888")
        self.assertEqual(flash.incidental_save_versions(before), frozenset({"package", "flash"}))
        self.assertEqual(audit.differences(before, after), ())
        for owner in ("outer", "pin", "recipe", "net-a"):
            a = properties(before, owner, (("VERSION_ID", "1"),))
            b = properties(before, owner, (("VERSION_ID", "2"),))
            with self.subTest(owner=owner):
                self.assertTrue(audit.differences(a, b))
        for name in ("SCHEMA_VERSION", "COMPATIBILITY_ID", "VERSION"):
            a = properties(before, "package", (("VERSION_ID", "123"), (name, "one")))
            b = properties(before, "package", (("VERSION_ID", "123"), (name, "two")))
            with self.subTest(name=name):
                self.assertTrue(audit.differences(a, b))

    def test_save_version_dictionary_missing_duplicate_wrong_type_or_writable_refuses(self):
        value = with_save_versions(complete_observation())
        rows = dict(value.inventory)["property_definitions"]
        other = tuple(row for row in rows if Fields.from_native(row).get("name") != "VERSION_ID")
        cases = (
            other,
            (*rows, dictionary("VERSION_ID", dataType="INTEGER")),
            (*other, dictionary("VERSION_ID", dataType="STRING")),
            (*other, dictionary("VERSION_ID", dataType="INTEGER", readOnly=None)),
            (*other, dictionary("VERSION_ID", dataType="INTEGER", write=True)),
        )
        for rows in cases:
            candidate = inventory(value, property_definitions=rows)
            with self.subTest(rows=rows):
                self.assert_unclassified(candidate, candidate)
        for raw in ("v1.2", "schema/1", "1.5", True):
            candidate = properties(value, "package", (("VERSION_ID", raw),))
            with self.subTest(raw=raw):
                self.assert_unclassified(candidate, candidate)

    def test_save_version_owner_requires_unique_reciprocal_acquisition(self):
        value = with_save_versions(complete_observation())
        for candidate in (
            edited(
                value, "design", symdefs=(Foreign("package"), Foreign("package"), Foreign("flash"))
            ),
            edited(value, "package", parent=Foreign("flash")),
            edited(value, "pin", parent=Foreign("design")),
            edited(value, "package", pins=None),
        ):
            with self.subTest(candidate=candidate):
                self.assert_unclassified(candidate, candidate)
        unregistered = NativeObject(
            "unregistered",
            Fields((("objType", "symdef"), ("type", "PACKAGE"), ("name", "UNPROVED"))),
            (("VERSION_ID", "123"),),
        )
        before = replace(value, objects=(*value.objects, unregistered))
        after = properties(before, "unregistered", (("VERSION_ID", "789"),))
        self.assertNotIn("unregistered", flash.incidental_save_versions(before))
        self.assertTrue(audit.differences(before, after))

    def test_package_pin_effective_pads_and_read_only_number_text_allow_save_counter_drift(self):
        value = package_pin_presentations()
        pin = value.object("pin")
        self.assertEqual(pin.attributes.get("number"), "1")
        self.assertEqual(pin.attributes.get("parent"), Foreign("package"))
        self.assertEqual(pin.attributes.get("definition"), Foreign("recipe"))
        self.assertEqual(len(pin.attributes.get("pads")), 12)
        self.assertEqual(value.object("pin-number").attributes.get("parent"), Foreign("pin"))
        self.assertIs(value.object("pin-number").attributes.get("readOnly"), True)
        self.assertEqual(
            value.object("pin-number").attributes.get("layer"), "PACKAGE GEOMETRY/PIN_NUMBER"
        )
        for ref in pin.attributes.get("pads"):
            self.assertEqual(
                value.object(ref.representation).attributes.get("parent"), Foreign("recipe")
            )
        self.assertEqual(flash.incidental_save_versions(value), frozenset({"package", "flash"}))
        after = properties(value, "package", (("VERSION_ID", "999"),))
        self.assertEqual(audit.differences(value, after), ())
        for candidate in (
            edited(after, "pin-number", text="2"),
            edited(after, "effective-pad:0", offset=(D(".1"), D(0))),
            edited(after, "pin", pads=pin.attributes.get("pads")[:-1]),
            properties(after, "pin-number", (("AUTHOR", "changed"),)),
            properties(after, "pin-number", (("VERSION_ID", "999"),)),
        ):
            with self.subTest(candidate=candidate):
                self.assertTrue(audit.differences(value, candidate))

    def test_package_metadata_requires_unique_typed_names_without_geometry_revalidation(self):
        value = with_save_versions(complete_observation())
        value = properties(
            value,
            "flash",
            tuple(row for row in value.object("flash").properties if row[0] != "VERSION_ID"),
        )
        duplicate = replace(value.object("package"), locator="second-package")
        value = replace(value, objects=(*value.objects, duplicate))
        value = edited(
            value,
            "design",
            symdefs=(Foreign("package"), Foreign("second-package"), Foreign("flash")),
        )
        with self.assertRaisesRegex(PlainEDAError, "metadata owner names are ambiguous"):
            flash.incidental_save_versions(value)
