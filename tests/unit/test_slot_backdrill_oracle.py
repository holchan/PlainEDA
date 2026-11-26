"""Corruption controls for the independent slot/backdrill native oracle."""

import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

from plaineda.footprint.package import read
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.observation import (
    Fields,
    Foreign,
    NativeObject,
    NativeValue,
    Observation,
)
from plaineda.native.allegro.source_comparator import verify
from tests.fixtures.slot_backdrill import sources
from tests.native.test_slot_backdrill import (
    EXPECTED,
    FIELDS,
    NUMERIC,
    independent_facts,
    literal_fields,
    tree_digest,
)


def rows() -> tuple[tuple[NativeValue, ...], ...]:
    return tuple(
        (
            name,
            *(
                D(value) if index in NUMERIC and value is not None else value
                for index, value in enumerate(values)
            ),
        )
        for name, values in EXPECTED.items()
    )


def observation() -> Observation:
    objects: list[NativeObject] = []
    recipes: list[NativeValue] = []
    pins: list[NativeValue] = []
    queries: list[NativeValue] = []
    for index, row in enumerate(rows()):
        name = str(row[0])
        recipes.append(Foreign(name))
        objects.append(
            NativeObject(name, Fields((("name", name), *zip(FIELDS, row[1:], strict=True))), None)
        )
        pin = f"pin:{index}"
        pins.append(Foreign(pin))
        objects.append(
            NativeObject(
                pin,
                Fields(
                    (
                        ("number", str(index + 1)),
                        ("name", name),
                        ("xy", (D(index * 4), D(0))),
                        ("net", None),
                        (
                            "bBox",
                            (
                                (D(index * 4) - D("1.5"), D("-1.5")),
                                (D(index * 4) + D("1.5"), D("1.5")),
                            ),
                        ),
                    )
                ),
                None,
            )
        )
        views: list[NativeValue] = []
        for layer in ("ETCH/TOP", "ETCH/BOTTOM"):
            locator = name + layer
            views.append((layer, "REGULAR", Foreign(locator)))
            objects.append(
                NativeObject(
                    locator,
                    Fields(
                        (
                            ("figureName", "CIRCLE"),
                            ("offset", (D(0), D(0))),
                            ("bBox", ((D("-1.5"), D("-1.5")), (D("1.5"), D("1.5")))),
                        )
                    ),
                    None,
                )
            )
        queries.append((Foreign(name), tuple(views)))
    objects.append(
        NativeObject(
            "root",
            Fields(
                (
                    ("padstacks", tuple(recipes)),
                    ("pins", tuple(pins)),
                )
            ),
            None,
        )
    )
    return Observation(
        "root",
        ("SYMBOL", "PACKAGE"),
        tuple(objects),
        (("paramDesign", Fields((("units", "millimeters"), ("accuracy", 4)))),),
        (),
        (("pad_queries", tuple(queries)),),
    )


class SlotBackdrillOracleTests(unittest.TestCase):
    def test_native_geometry_and_pin_oracle_rejects_independent_corruption(self) -> None:
        baseline = observation()
        geometry = independent_facts(baseline)["conductor_geometry"]
        if not isinstance(geometry, list):
            self.fail("Missing independent conductor geometry.")
        self.assertEqual(len(cast(list[object], geometry)), 6)
        for locator, field, value in (
            ("pin:0", "name", "HDI_RECT"),
            ("pin:1", "xy", (D(0), D(4))),
            ("pin:0", "bBox", ((D(-1), D(-1)), (D(1), D(1)))),
            ("pin:2", "net", Foreign("unexpected-net")),
            ("HDI_OVALETCH/TOP", "figureName", "SQUARE"),
            ("HDI_RECTETCH/BOTTOM", "bBox", ((D(-1), D(-1)), (D(1), D(1)))),
            ("HDI_BACKETCH/TOP", "offset", (D(".1"), D(0))),
        ):
            with self.subTest(locator=locator, field=field):
                altered = tuple(
                    replace(
                        item,
                        attributes=Fields(
                            tuple(
                                (key, value if key == field else old)
                                for key, old in item.attributes.entries
                            )
                        ),
                    )
                    if item.locator == locator
                    else item
                    for item in baseline.objects
                )
                with self.assertRaises(AssertionError):
                    independent_facts(replace(baseline, objects=altered))

    def test_literal_oracle_rejects_every_field_mutation_and_inventory_change(self) -> None:
        baseline = rows()
        self.assertEqual(literal_fields(baseline), baseline)
        for row_index in range(3):
            for field_index in range(13):
                with self.subTest(row=row_index, field=field_index):
                    changed = [list(row) for row in baseline]
                    old = changed[row_index][field_index]
                    changed[row_index][field_index] = old + 1 if isinstance(old, D) else "CORRUPT"
                    with self.assertRaises(AssertionError):
                        literal_fields(changed)
        for inventory in (
            baseline[:-1],
            baseline + (baseline[0],),
            (baseline[0], baseline[0], baseline[2]),
            (baseline[0][:-1], baseline[1], baseline[2]),
        ):
            with self.subTest(rows=inventory), self.assertRaises(AssertionError):
                literal_fields(inventory)

    def test_swapped_slot_axes_and_missing_backdrill_are_rejected(self) -> None:
        for row_index in (0, 1):
            changed = [list(row) for row in rows()]
            changed[row_index][2], changed[row_index][3] = (
                changed[row_index][3],
                changed[row_index][2],
            )
            with self.assertRaises(AssertionError):
                literal_fields(changed)
        changed = [list(row) for row in rows()]
        changed[2][8:] = [None] * 5
        with self.assertRaises(AssertionError):
            literal_fields(changed)

    def test_fixture_disk_roundtrip_is_toml_only_and_writer_fixed_point(self) -> None:
        expected = sources()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            package = expected.write(root / "source", root / "state")
            manifest = package.manifest_path
            if manifest is None:
                self.fail("Missing authored manifest.")
            actual = Sources.resolved(read(manifest))
            self.assertEqual(verify(expected, actual), ())
            fixed = actual.write(root / "fixed", root / "fixed-state")
            self.assertEqual(tree_digest(package.root), tree_digest(fixed.root))
            self.assertTrue(
                all(path.suffix == ".toml" for path in package.root.rglob("*") if path.is_file())
            )
