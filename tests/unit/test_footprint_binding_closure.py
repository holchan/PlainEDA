"""Semantic renames follow factual contact owners and natural recipe names."""

import unittest
from dataclasses import replace
from decimal import Decimal, getcontext

from plaineda.commands.refactor import prepare
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, load, sequence, table
from plaineda.core.geometry import Point
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.values import EntityId
from plaineda.footprint.constraints import Assignment as ConstraintAssignment
from plaineda.footprint.constraints import Constraints
from plaineda.footprint.constraints import Definition as ConstraintDefinition
from plaineda.footprint.contacts import PadContext, Padstack, Pin, PinText, Via, pad_slots
from plaineda.footprint.electrical import Electrical, Net, Relation
from plaineda.footprint.package import read
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from plaineda.footprint.technology import DrawingLayer, Technology
from tests.fixtures.pad_masters import sources
from tests.support import temporary_directory

ZERO = Point(Decimal(0), Decimal(0))
LITERAL = "PDM_PAD SIGNAL A[1],x=y:2"


def authored(*, mechanical=False):
    base = sources()
    pin = Pin(
        EntityId("pin:one"),
        None,
        "MECHANICAL" if mechanical else "NUMBERED",
        "" if mechanical else "A[1],x=y:2",
        "" if mechanical else LITERAL,
        EntityId(base.padstacks[0].name),
        ZERO,
        Decimal(0),
        False,
        PinText(1, ZERO, Decimal(0), False, "CENTER"),
    )
    via = Via(
        EntityId("via:one"),
        None,
        EntityId(base.padstacks[0].name),
        Point(Decimal(3), Decimal(0)),
        net="SIGNAL",
    )
    definition = ConstraintDefinition(EntityId("limit"), "Physical", "LIMIT")
    return replace(
        base,
        pins=(pin,),
        vias=(via,),
        definitions=(
            Definition("NOTE", "STRING", ("pins", "vias", "padstacks"), False, "", None, None),
        ),
        assignments=tuple(
            Assignment(target, "NOTE", LITERAL) for target in (pin.id.value, via.id.value)
        ),
        constraints=Constraints(
            (definition,),
            tuple(
                ConstraintAssignment(target, definition.id)
                for target in (pin.id.value, via.id.value)
            ),
        ),
        electrical=Electrical(
            (Net(EntityId("net:signal"), "SIGNAL"),),
            (
                Relation(
                    EntityId("relation:signal"), "NET_MEMBERS", (pin.id,), EntityId("net:signal")
                ),
            ),
        ),
    )


class FootprintBindingClosureTests(unittest.TestCase):
    def setUp(self):
        getcontext().clear_flags()

    def test_mask_layer_rename_updates_bare_recipe_selector(self):
        with temporary_directory() as root:
            value = authored()
            recipe = value.padstacks[0]
            mask = replace(recipe.pads[0], selector="INSPECT[=],:", category="MASK")
            value = replace(
                value,
                technology=Technology(
                    (DrawingLayer(EntityId("mask"), 0, "PIN/INSPECT[=],:", "PAD_MASK"),), ()
                ),
                padstacks=(replace(recipe, pads=(*recipe.pads, mask)),),
            )
            package = value.write(root / "package", root / "state")
            source = package.root / "footprint.toml"
            before = Padstack.read(package.padstacks[0].document)
            pad_slots(before, PadContext(("TOP", "BOTTOM"), ("INSPECT[=],:",)))
            plan, validate = prepare(
                source, "layer", "PIN/INSPECT[=],:", "PIN/OTHER[=],:", EMPTY_RESOLVER
            )
            self.assertEqual(
                {change.location.path[-1] for change in plan.changes}, {"name", "selector"}
            )
            plan.apply(root / "apply-state", validate)
            after = Padstack.read(read(source).padstacks[0].document)
            pad_slots(after, PadContext(("TOP", "BOTTOM"), ("OTHER[=],:",)))
            self.assertEqual(
                after.pads,
                tuple(
                    replace(pad, selector="OTHER[=],:") if pad.selector == "INSPECT[=],:" else pad
                    for pad in before.pads
                ),
            )

    def test_contact_targets_follow_only_the_selected_semantic_fact(self):
        for mechanical in (False, True):
            for kind, old, new in (
                ("padstack", "PDM_PAD", "PAD[=],:OTHER"),
                ("net-name", "SIGNAL", "OTHER[=],:"),
                ("pin-number", "A[1],x=y:2", "B[7],q=z:4"),
            ):
                if mechanical and kind == "pin-number":
                    continue
                with self.subTest(mechanical=mechanical, kind=kind), temporary_directory() as root:
                    value = authored(mechanical=mechanical)
                    package = value.write(root / "package", root / "state")
                    source = package.root / "footprint.toml"
                    inputs = {path: path.read_bytes() for path, _ in package.inputs}
                    before = Sources.resolved(read(source))
                    plan, validate = prepare(source, kind, old, new, EMPTY_RESOLVER)
                    self.assertEqual(inputs, {path: path.read_bytes() for path in inputs})
                    self.assertTrue(all(change.before != change.after for change in plan.changes))
                    plan.apply(root / "apply-state", validate)
                    after = Sources.resolved(read(source))
                    self.assertEqual(
                        tuple(item.value for item in after.assignments), (LITERAL,) * 2
                    )
                    self.assertEqual(after.pins[0].name, before.pins[0].name)
                    self.assertEqual(after.vias[0].position, before.vias[0].position)
                    self.assertEqual(after.pins[0].presentation, before.pins[0].presentation)
                    self.assertEqual(
                        after.pins[0].padstack.value,
                        new if kind == "padstack" else before.pins[0].padstack.value,
                    )
                    for assignments in (after.assignments, after.constraints.assignments):
                        for assignment in assignments:
                            if (
                                (kind == "padstack" and ":facts:" in assignment.target)
                                or (
                                    kind == "net-name"
                                    and assignment.target.startswith("via:facts:")
                                )
                                or (kind == "pin-number" and assignment.target.startswith("pin:"))
                            ):
                                self.assertIn(new, assignment.target)
                    relocated = after.write(root / "relocated", root / "relocated-state")
                    fixed = Sources.resolved(read(relocated.root)).write(
                        root / "fixed", root / "fixed-state"
                    )
                    self.assertEqual(
                        Sources.resolved(relocated).documents(), Sources.resolved(fixed).documents()
                    )

    def test_equal_legacy_id_does_not_capture_natural_name_consumers(self):
        for kind in ("padstack", "padstack-id"):
            with self.subTest(kind=kind), temporary_directory() as root:
                package = authored().write(root / "package", root / "state")
                recipe = package.padstacks[0].path
                recipe.write_text(dumps(load(recipe).with_field("id", "PDM_PAD")), encoding="utf-8")
                source = package.root / "footprint.toml"
                plan, validate = prepare(source, kind, "PDM_PAD", "OTHER", EMPTY_RESOLVER)
                plan.apply(root / "apply-state", validate)
                changed = read(source)
                document = changed.padstacks[0].document
                self.assertEqual(
                    document.require("name"), "OTHER" if kind == "padstack" else "PDM_PAD"
                )
                self.assertEqual(
                    document.require("id"), "OTHER" if kind == "padstack-id" else "PDM_PAD"
                )
                for collection in ("pins", "vias"):
                    for row in sequence(changed.section("pins").require(collection)):
                        self.assertEqual(table(row).require("padstack"), document.require("name"))

    def test_shared_recipe_requires_explicit_selection_through_alias(self):
        with temporary_directory() as root:
            package = authored(mechanical=True).write(root / "package", root / "state")
            recipe = package.padstacks[0].path
            shared = root / "shared.toml"
            shared.write_bytes(recipe.read_bytes())
            recipe.write_text(f'ref = "{shared.as_posix()}"\n', encoding="utf-8")
            source = package.root / "footprint.toml"
            before = shared.read_bytes()
            with self.assertRaises(PlainEDAError) as failure:
                prepare(source, "padstack", "PDM_PAD", "OTHER", EMPTY_RESOLVER)
            self.assertEqual(failure.exception.diagnostic.code, "REFACTOR_SHARED_SOURCE")
            self.assertEqual(shared.read_bytes(), before)
            plan, validate = prepare(
                source, "padstack", "PDM_PAD", "OTHER", EMPTY_RESOLVER, within=(shared,)
            )
            plan.apply(root / "apply-state", validate)
            self.assertEqual(read(source).padstacks[0].document.require("name"), "OTHER")


if __name__ == "__main__":
    unittest.main()
