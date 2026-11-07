"""Via identity witnesses cannot replace live pose, recipe or reciprocal connectivity."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.constraints import Assignment as ConstraintAssignment
from plaineda.footprint.contacts import Drill, Padstack, Via
from plaineda.footprint.electrical import Electrical, Net
from plaineda.native.allegro import electrical, metadata, preservation, vias
from plaineda.native.allegro.contact_reader import Recipes
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.source_reader import Decoded
from tests.fixtures.native_legacy_state import encode_legacy_state
from tests.fixtures.pad_masters import sources

UNITS = Units("mm", 4)


def item(locator, fields, properties=None):
    return NativeObject(locator, Fields(tuple(sorted(fields.items()))), properties)


def geometry_inventory(radius=D(".5")):
    endpoint = (D(3) + radius, D(4))
    boundary = (D(0), ((endpoint, None, None, D(0)), (endpoint, (D(3), D(4)), None, D(0))))
    return ((Foreign("instance-pad"), ((Foreign("instance-path"), boundary),)),)


class NativeViaTests(unittest.TestCase):
    def setUp(self):
        self.recipe = Padstack(
            EntityId("padstack:via"),
            "AUTH_VIA",
            "THROUGH_VIA",
            Drill("CIRCLE_DRILL", D(".3"), D(".3"), "PLATED", Point(D(0), D(0))),
            (),
        )
        self.recipes = Recipes((self.recipe,), ((self.recipe.id, "definition"),))
        self.value = Via(
            EntityId("via:authored"), 7, self.recipe.id, Point(D(3), D(4)), D(37), net="SUPPLY"
        )
        self.net = Net(EntityId("net:SUPPLY"), "SUPPLY")
        pad = {
            "bBox": ((D("-.5"), D("-.5")), (D(".5"), D(".5"))),
            "corners": None,
            "figure": (Foreign("instance-path"),),
            "figureName": "CIRCLE",
            "flash": "",
            "inside": D(0),
            "layer": "ETCH/TOP",
            "name": None,
            "objType": "pad",
            "offset": (D(0), D(0)),
            "parent": Foreign("definition"),
            "radius": D(0),
            "readOnly": True,
            "sides": 0,
            "type": "REGULAR",
        }
        fields = dict.fromkeys(vias.FIELDS)
        fields.update(
            bBox=((D(2), D(3)), (D(4), D(5))),
            readOnly=True,
            xy=(D(3), D(4)),
            net=Foreign("net"),
            objType="via",
            definition=Foreign("definition"),
            pads=(Foreign("instance-pad"),),
            branch=Foreign("branch"),
            isThrough=True,
            name="AUTH_VIA",
            startEnd=("ETCH/TOP", "ETCH/BOTTOM"),
            rotation=D(37),
            parent=Foreign("branch"),
            mirrorType="NO",
            prop=Foreign("property-owner"),
        )
        net = dict.fromkeys(electrical.NET_FIELDS)
        net.update(
            branches=(Foreign("branch"),),
            nBranches=1,
            name="SUPPLY",
            objType="net",
            ratsnestOn=True,
            readOnly=True,
            unconnected=0,
            unplaced=0,
            xnet=Foreign("net"),
        )
        catalog = metadata.Catalog(
            EntityId("footprint:via"),
            "Via",
            (),
            (("AUTH_VIA", self.recipe.id),),
            (),
            (),
            (),
            vias=((7, self.value.id),),
        )
        self.observed = Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (
                item("root", {"objType": "design", "nets": (Foreign("net"),)}),
                item(
                    "definition",
                    {
                        "objType": "padstack",
                        "pads": (Foreign("definition-pad"),),
                        "name": "AUTH_VIA",
                        "startEnd": ("ETCH/TOP", "ETCH/BOTTOM"),
                    },
                ),
                item("definition-pad", pad),
                item("instance-pad", pad),
                item("via", fields, (("PLAINEDA_ENTITY_ID", self.value.id.value),)),
                item(
                    "branch",
                    {
                        "children": (Foreign("via"),),
                        "net": Foreign("net"),
                        "objType": "branch",
                        "parent": None,
                        "prop": None,
                    },
                ),
                item("net", net),
            ),
            (),
            (),
            (
                ("plaineda_state", encode_legacy_state(metadata.Frame(catalog, Table()))),
                ("via_geometry_version", 2),
                ("via-pad-geometry:via", geometry_inventory()),
            ),
        )

    def changed(self, locator, **fields):
        return replace(
            self.observed,
            objects=tuple(
                item(old.locator, dict(old.attributes.entries) | fields, old.properties)
                if old.locator == locator
                else old
                for old in self.observed.objects
            ),
        )

    def test_source_via_matches_live_owner_without_persisted_index(self):
        actual = vias.verify(
            (self.value,), self.observed, UNITS, EntityId("footprint:via"), self.recipes
        )
        self.assertEqual(actual.values[0].document(), self.value.document())
        self.assertIsNone(actual.values[0].index)
        net = electrical.verify(
            Electrical((self.net,)),
            self.observed,
            actual.locators,
            ((self.value.net, actual.values[0].id),),
        )
        self.assertEqual(net.state.relations, ())
        changed = self.changed("via", xy=(D(6), D(4)))
        self.assertEqual(
            vias.read(changed, UNITS, EntityId("footprint:via"), self.recipes).values[0].position.x,
            D(6),
        )
        with self.assertRaises(PlainEDAError):
            vias.verify((self.value,), changed, UNITS, EntityId("footprint:via"), self.recipes)

    def test_owner_matching_preserves_ten_vs_nine_duplicate_vias(self):
        values = tuple(replace(self.value, id=EntityId(f"via:{index}")) for index in range(10))
        nine = tuple(replace(self.value, id=EntityId(f"native:{index}")) for index in range(9))
        decoded = vias.Decoded(
            nine,
            tuple((item.id, f"locator:{index}") for index, item in enumerate(nine)),
        )
        with self.assertRaises(PlainEDAError):
            vias.match_owners(values, decoded, tuple(self.recipes.padstacks))

    def test_unknown_state_and_nonreciprocal_or_missing_members_never_become_derived(self):
        for observed in (
            self.changed("via", unknown_field=True),
            self.changed("via", testPoint=True),
            self.changed("via", pluralViaConnect=True),
            self.changed("via", mirrorType="LAYERS", isMirrored=True),
            self.changed("via", startEnd=("ETCH/BOTTOM", "ETCH/TOP")),
            self.changed("via", parent=None),
            self.changed("branch", children=()),
            self.changed("instance-pad", readOnly=None),
            self.changed("instance-pad", custom_geometry=True),
            self.changed("via", pads=()),
            self.changed("net", branches=(), nBranches=0),
            self.changed("net", nBranches=True),
        ):
            with self.subTest(observed=observed), self.assertRaises(PlainEDAError):
                vias.read(observed, UNITS, EntityId("footprint:via"), self.recipes)

    def test_plan_refuses_uncharacterized_mirror_or_recipe_before_execution(self):
        code = "\n".join(vias.plan((self.value,), (self.recipe,), UNITS))
        self.assertIn("axlDBCreateVia", code)
        self.assertIn('"SUPPLY" nil 37', code)
        for value, recipe in (
            (replace(self.value, mirror="LAYERS"), self.recipe),
            (self.value, replace(self.recipe, usage="SMD")),
            (self.value, replace(self.recipe, plural_via=True)),
        ):
            with self.subTest(value=value, recipe=recipe), self.assertRaises(PlainEDAError):
                vias.plan((value,), (recipe,), UNITS)
        with self.assertRaises(PlainEDAError):
            vias.plan(
                (self.value,),
                (self.recipe,),
                UNITS,
                (ConstraintAssignment(self.value.id.value, EntityId("constraint:physical")),),
            )

    def test_catalog_rejects_duplicate_negative_fractional_or_geometry_witnesses(self):
        catalog = metadata.read(self.observed).catalog
        for rows in (
            ((-1, "via:new"),),
            ((D(".5"), "via:new"),),
            ((7, "via:one"), (7, "via:two")),
            ((7, "via:one"), (8, "via:one")),
            ((9, "via:one"), (2, "via:two")),
            ((7, "via:new", "cached-position"),),
        ):
            with self.subTest(rows=rows), self.assertRaises(PlainEDAError):
                metadata.Catalog.read(catalog.document().with_field("vias", rows))

    def test_only_the_exact_ordered_duplicate_self_xnet_inventory_is_derived(self):
        control = self.changed("root", nets=(Foreign("net"),), xnet=(Foreign("net"),))
        self.assertTrue(electrical.duplicate_xnet_index(control))
        for values in (None, (), (Foreign("net"), Foreign("net")), ("net",)):
            mutated = replace(
                control,
                objects=tuple(
                    item(
                        old.locator, dict(old.attributes.entries) | {"xnet": values}, old.properties
                    )
                    if old.locator == "root"
                    else old
                    for old in control.objects
                ),
            )
            self.assertFalse(electrical.duplicate_xnet_index(mutated))
        other = replace(
            control,
            objects=tuple(
                item(old.locator, dict(old.attributes.entries) | {"xnet": None}, old.properties)
                if old.locator == "net"
                else old
                for old in control.objects
            ),
        )
        self.assertFalse(electrical.duplicate_xnet_index(other))
        omitted = replace(
            control,
            objects=tuple(
                item(
                    old.locator,
                    dict(old.attributes.entries) | {"nets": (), "xnet": ()},
                    old.properties,
                )
                if old.locator == "root"
                else old
                for old in control.objects
            ),
        )
        self.assertFalse(electrical.duplicate_xnet_index(omitted))
        with self.assertRaises(PlainEDAError):
            electrical.read(omitted, ((self.value.id, "via"),))

    def test_complete_instance_geometry_judge_rejects_size_offset_figure_and_bounds(self):
        proof = vias.verify_geometry(
            self.observed,
            (self.value,),
            (self.recipe,),
            ((self.value.id, "via"),),
            self.observed,
            ((self.value.id, "via"),),
            (self.value,),
            UNITS,
        )
        self.assertEqual(proof.source, self.observed)
        for changed in (
            self.changed("via", bBox=((D(1), D(3)), (D(4), D(5)))),
            self.changed("instance-pad", bBox=((D("-.6"), D("-.5")), (D(".5"), D(".5")))),
            self.changed("instance-pad", offset=(D(".1"), D(0))),
            self.changed("instance-pad", radius=D(".1")),
            self.changed("instance-pad", inside=D(".1")),
            self.changed("instance-pad", figureName="SQUARE"),
            self.changed("instance-pad", layer="ETCH/BOTTOM"),
            self.changed("instance-pad", figure=None),
            self.changed("instance-pad", figure="invalid"),
            self.changed("instance-pad", figure=(Foreign("wrong-path"),)),
            replace(
                self.observed,
                inventory=tuple(
                    (key, geometry_inventory(D(".6")))
                    if key == "via-pad-geometry:via"
                    else (key, value)
                    for key, value in self.observed.inventory
                ),
            ),
        ):
            with self.subTest(changed=changed), self.assertRaises(PlainEDAError):
                vias.verify_geometry(
                    self.observed,
                    (self.value,),
                    (self.recipe,),
                    ((self.value.id, "via"),),
                    changed,
                    ((self.value.id, "via"),),
                    (self.value,),
                    UNITS,
                )

    def test_repeated_selectors_preserve_complete_unordered_view_multiplicity(self):
        first = self.observed.object("instance-pad")
        second = item(
            "second-pad",
            dict(first.attributes.entries)
            | {"figure": (Foreign("second-path"),), "offset": (D(".1"), D(0))},
        )
        boundary = geometry_inventory()[0][1][0][1]
        original = replace(
            self.changed("via", pads=(Foreign("instance-pad"), Foreign("second-pad"))),
            objects=(
                *self.changed("via", pads=(Foreign("instance-pad"), Foreign("second-pad"))).objects,
                second,
            ),
            inventory=tuple(
                (name, (*value, (Foreign("second-pad"), ((Foreign("second-path"), boundary),))))
                if name == "via-pad-geometry:via"
                else (name, value)
                for name, value in self.observed.inventory
            ),
        )
        reordered = replace(
            original,
            objects=tuple(
                item(
                    old.locator,
                    dict(old.attributes.entries)
                    | {"pads": (Foreign("second-pad"), Foreign("instance-pad"))},
                    old.properties,
                )
                if old.locator == "via"
                else old
                for old in original.objects
            ),
        )

        def judge(actual):
            return vias.verify_geometry(
                original,
                (self.value,),
                (self.recipe,),
                ((self.value.id, "via"),),
                actual,
                ((self.value.id, "via"),),
                (self.value,),
                UNITS,
            )

        self.assertEqual(judge(reordered).source, original)
        missing = replace(
            reordered,
            objects=tuple(
                item(
                    old.locator,
                    dict(old.attributes.entries) | {"pads": (Foreign("instance-pad"),)},
                    old.properties,
                )
                if old.locator == "via"
                else old
                for old in reordered.objects
            ),
            inventory=self.observed.inventory,
        )
        changed = replace(
            reordered,
            objects=tuple(
                item(
                    old.locator,
                    dict(old.attributes.entries) | {"offset": (D(".2"), D(0))},
                    old.properties,
                )
                if old.locator == "second-pad"
                else old
                for old in reordered.objects
            ),
        )
        for actual in (missing, changed):
            with self.subTest(actual=actual), self.assertRaises(PlainEDAError):
                judge(actual)

    def test_proof_cannot_be_reused_after_native_snapshot_pose_units_or_recipe_mutation(self):
        locators = ((self.value.id, "via"),)
        proof = vias.verify_geometry(
            self.observed,
            (self.value,),
            (self.recipe,),
            locators,
            self.observed,
            locators,
            (self.value,),
            UNITS,
        )
        canonical = replace(sources(), vias=(self.value,), padstacks=(self.recipe,))
        for original, state in (
            (self.changed("instance-pad", inside=D(".1")), canonical),
            (self.observed, replace(canonical, vias=(replace(self.value, index=8),))),
            (
                self.observed,
                replace(
                    canonical,
                    padstacks=(
                        replace(
                            self.recipe,
                            drill=replace(self.recipe.drill, width=D(".4")),
                        ),
                    ),
                ),
            ),
            (self.observed, replace(canonical, design=canonical.design.with_field("accuracy", 3))),
        ):
            with (
                self.subTest(original=original, state=state),
                self.assertRaises(PlainEDAError) as error,
            ):
                preservation.audit(
                    original,
                    Decoded(state, locators, ()),
                    original,
                    (),
                    (),
                    via_verification=proof,
                )
            self.assertEqual(error.exception.diagnostic.code, "NATIVE_VIA_PROOF_MISMATCH")
