"""Public source comparison preserves ordered selectors and keyed override facts."""

import copy
import unittest
from decimal import getcontext
from pathlib import Path
from tempfile import TemporaryDirectory

from plaineda.application import Context, registry
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, table
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.core.transactions import content_digest
from plaineda.native.capture.mapping import device_for
from plaineda.schematic.connectivity import compile as connectivity
from plaineda.schematic.engine import load


def symbol(identity="part", role="normal"):
    return {
        "schema": "plaineda/symbol/1",
        "id": identity,
        "name": identity,
        "role": role,
        "units": [
            {
                "schema": "plaineda/symbol-unit/1",
                "id": "A",
                "pins": [
                    {"id": "p", "name": "P", "position": 0, "start": [0, 0], "hotspot": [0, 0]},
                    {"id": "q", "name": "Q", "position": 1, "start": [10, 0], "hotspot": [10, 0]},
                ],
            }
        ],
        "mappings": [
            {
                "unit": "A",
                "designator": "D",
                "numbers": [{"position": 0, "number": "1"}, {"position": 1, "number": "1"}],
            },
            {
                "unit": "A",
                "designator": "E",
                "numbers": [{"position": 0, "number": "2"}, {"position": 1, "number": "3"}],
            },
        ],
    }


def page():
    return {
        "schema": "plaineda/schematic-page/1",
        "id": "page",
        "name": "Page",
        "symbols": [symbol()],
        "instances": [
            {
                "reference": "U1",
                "definition": "part",
                "unit": "A",
                "device": "D",
                "at": [0, 0],
                "pins": [{"pin": "p", "name": "input"}, {"pin": "q", "no_connect": True}],
            }
        ],
        "wires": [
            {"name": "SIGNAL", "points": [[0, 0], [10, 0]], "junctions": [[5, 0]]},
            {"points": [[5, -5], [5, 5]]},
            {"name": "DATA[1..0]", "bus": True, "points": [[0, 20], [10, 20]]},
        ],
        "labels": [{"content": "first", "at": [0, 30]}, {"content": "second", "at": [0, 40]}],
        "graphics": [
            {"geometry": {"type": "line", "start": [0, 50], "end": [10, 50]}},
            {"geometry": {"type": "line", "start": [0, 60], "end": [10, 60]}},
        ],
    }


def design():
    return {
        "schema": "plaineda/schematic/1",
        "id": "design",
        "name": "Design",
        "symbols": [symbol()],
        "pages": [{**page(), "symbols": [symbol("private")]}],
        "occurrence_overrides": [
            {
                "path": ["page", "U1.D"],
                "pins": [
                    {"pin": "p", "number": "1"},
                    {"pin": "q", "number": "2"},
                ],
            }
        ],
    }


class AuthoringComparisonTests(unittest.TestCase):
    def setUp(self):
        getcontext().clear_flags()

    def compare(self, before, after, *, split=False):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            sources = []
            expected = []
            for side, original in (("left", before), ("right", after)):
                folder = root / side
                folder.mkdir()
                document = copy.deepcopy(original)
                if split:
                    child = document["pages"][0]
                    definition = child["symbols"][0]
                    (folder / "symbol.toml").write_text(dumps(table(freeze(definition))))
                    child["symbols"] = [{"ref": "symbol.toml"}]
                    (folder / "page.toml").write_text(dumps(table(freeze(child))))
                    document["pages"] = [{"file": "page.toml"}]
                path = folder / "source.toml"
                path.write_text(dumps(table(freeze(document))), encoding="utf8")
                sources.append(path)
                expected.append({p.resolve(): content_digest(p) for p in folder.glob("*.toml")})
            left, right, changes = registry().diff(*sources, Context(EMPTY_RESOLVER))
            for loaded, hashes in zip((left, right), expected, strict=True):
                loaded.snapshot.verify()
                self.assertEqual({i.path: i.digest for i in loaded.snapshot.inputs}, hashes)
                self.assertEqual({p: content_digest(p) for p in hashes}, hashes)
            return left, right, changes

    def test_inferred_membership_is_distinct_and_includes_future_pages(self):
        before = {
            "schema": "plaineda/schematic/1",
            "id": "s",
            "name": "S",
            "pages": [{"schema": "plaineda/schematic-page/1", "id": "p", "name": "P"}],
        }
        after = copy.deepcopy(before)
        after["scenes"] = [{"name": "main", "pages": ["p"]}]
        changes = self.compare(before, after)[2]
        self.assertTrue(any(change.path.startswith("scenes") for change in changes))
        second = {"schema": "plaineda/schematic-page/1", "id": "q", "name": "Q"}
        before["pages"].append(second)
        with TemporaryDirectory() as directory:
            source = Path(directory) / "schematic.toml"
            source.write_text(dumps(table(freeze(before))), encoding="utf-8")
            self.assertEqual(load(source).value.memberships[0].pages, ("p", "q"))
        after["pages"].append(second)
        with self.assertRaises(PlainEDAError) as caught:
            self.compare(after, after)
        self.assertEqual(caught.exception.diagnostic.code, "REFERENCE_NOT_FOUND")
        after["scenes"][0]["pages"].append("q")
        self.assertEqual(self.compare(after, after)[2], ())

    def test_keyed_override_permutations_preserve_raw_order_and_digests(self):
        for split in (False, True):
            for owner in ("instance", "occurrence"):
                with self.subTest(split=split, owner=owner):
                    before = design()
                    after = copy.deepcopy(before)
                    target = (
                        after["pages"][0]["instances"][0]
                        if owner == "instance"
                        else after["occurrence_overrides"][0]
                    )
                    target["pins"].reverse()
                    left, right, changes = self.compare(before, after, split=split)
                    self.assertEqual(changes, ())
                    self.assertNotEqual(left.document, right.document)

    def test_device_mapping_and_instance_display_permutations_are_keyed(self):
        before = design()
        after = copy.deepcopy(before)
        after["symbols"][0]["mappings"].reverse()
        self.assertEqual(self.compare(before, after)[2], ())
        after = copy.deepcopy(before)
        after["pages"][0]["instances"][0]["displays"] = [
            {"property": "A", "at": [1, 2]},
            {"property": "B", "at": [3, 4]},
        ]
        before["pages"][0]["instances"][0]["displays"] = copy.deepcopy(
            after["pages"][0]["instances"][0]["displays"]
        )
        after["pages"][0]["instances"][0]["displays"].reverse()
        self.assertEqual(self.compare(before, after)[2], ())

    def test_mapping_number_and_exclusion_facts_are_retained(self):
        before = design()
        keyed = copy.deepcopy(before)
        keyed["symbols"][0]["mappings"][0]["numbers"].reverse()
        self.assertEqual(self.compare(before, keyed)[2], ())
        after = copy.deepcopy(before)
        after["symbols"][0]["mappings"][0]["numbers"][0]["number"] = "99"
        self.assertTrue(self.compare(before, after)[2])
        after = copy.deepcopy(before)
        after["symbols"][0]["mappings"][0]["excluded"] = [1]
        self.assertTrue(self.compare(before, after)[2])

    def test_omitted_device_designators_preserve_positional_mapping_order(self):
        for numbering in (0, 1):
            for mixed in (False, True):
                for owner in ("root", "page"):
                    with self.subTest(numbering=numbering, mixed=mixed, owner=owner):
                        before = design()
                        before["occurrence_overrides"] = []
                        definition = before["symbols"][0]
                        definition["numbering"] = numbering
                        definition["units"].append(
                            {**copy.deepcopy(definition["units"][0]), "id": "B"}
                        )
                        definition["mappings"][0]["designator"] = ""
                        definition["mappings"][1]["unit"] = "B"
                        definition["mappings"][1]["designator"] = "E" if mixed else ""
                        if owner == "page":
                            before["symbols"] = []
                            before["pages"][0]["symbols"] = [definition]
                        before["pages"][0]["instances"][0].pop("device")
                        after = copy.deepcopy(before)
                        selected = (
                            after["symbols"][0]
                            if owner == "root"
                            else after["pages"][0]["symbols"][0]
                        )
                        selected["mappings"].reverse()
                        self.assertTrue(self.compare(before, after)[2])
                        with TemporaryDirectory() as directory:
                            devices = []
                            for index, document in enumerate((before, after)):
                                path = Path(directory) / f"{index}.toml"
                                path.write_text(dumps(table(freeze(document))), encoding="utf-8")
                                value = load(path).value
                                definition_value = (
                                    value.symbols[0]
                                    if owner == "root"
                                    else value.pages[0].symbols[0]
                                )
                                devices.append(device_for(definition_value, "A"))
                            self.assertEqual(devices, ["1", "2"] if numbering == 0 else ["A", "B"])

    def test_nested_display_order_is_normalized_before_containing_records(self):
        before = {
            "schema": "plaineda/schematic-page/1",
            "id": "page",
            "name": "Page",
            "wires": [
                {
                    "points": [[0, y], [10, y]],
                    "displays": [
                        {"property": "A", "at": [0, 2]},
                        {"property": "B", "at": [0, 4]},
                    ],
                }
                for y in (0, 10)
            ],
        }
        after = copy.deepcopy(before)
        after["wires"][0]["displays"].reverse()
        for contained in (False, True):
            with self.subTest(contained=contained):
                left, right = before, after
                if contained:
                    left = {
                        "schema": "plaineda/schematic/1",
                        "id": "s",
                        "name": "S",
                        "pages": [before],
                    }
                    right = {
                        "schema": "plaineda/schematic/1",
                        "id": "s",
                        "name": "S",
                        "pages": [after],
                    }
                loaded_left, loaded_right, changes = self.compare(left, right)
                self.assertEqual(changes, ())
                self.assertNotEqual(loaded_left.document, loaded_right.document)

    def test_standalone_page_and_contained_page_use_the_same_rules(self):
        for field in ("labels", "graphics", "wires"):
            before = page()
            after = copy.deepcopy(before)
            after[field].reverse()
            self.assertEqual(self.compare(before, after)[2], ())
            self.assertEqual(
                self.compare(
                    {"schema": "plaineda/schematic/1", "id": "s", "name": "S", "pages": [before]},
                    {"schema": "plaineda/schematic/1", "id": "s", "name": "S", "pages": [after]},
                )[2],
                (),
            )

    def test_junction_ownership_is_page_scoped_but_location_and_kind_are_facts(self):
        before = page()
        after = copy.deepcopy(before)
        after["wires"][1]["junctions"] = [[5, 0]]
        self.assertEqual(self.compare(before, after)[2], ())
        after["wires"][0]["junctions"] = []
        self.assertEqual(self.compare(before, after)[2], ())
        for field, value in (
            ("junctions", [[4, 0]]),
            ("bus", True),
            ("width", 1),
            ("style", "dash"),
            ("color", 12),
        ):
            with self.subTest(field=field):
                after = copy.deepcopy(before)
                after["wires"][0][field] = value
                self.assertTrue(self.compare(before, after)[2])

    def test_titleblock_ordinal_binding_survives_connection_normalization(self):
        before = design()
        before["pages"][0]["symbols"].append(symbol("title", "titleblock"))
        before["pages"][0]["connections"] = [
            {"role": "titleblock", "name": "left", "definition": "title", "at": [0, 70]},
            {"role": "titleblock", "name": "right", "definition": "title", "at": [20, 70]},
        ]
        before["occurrence_overrides"].append(
            {
                "path": [],
                "titleblocks": [
                    {"page": "page", "index": 0, "properties": {"Rev": "A"}},
                    {"page": "page", "index": 1, "properties": {"Rev": "B"}},
                ],
            }
        )
        after = copy.deepcopy(before)
        after["pages"][0]["connections"].reverse()
        self.assertTrue(self.compare(before, after)[2])
        after = copy.deepcopy(before)
        after["occurrence_overrides"][1]["titleblocks"].reverse()
        self.assertEqual(self.compare(before, after)[2], ())

    def test_override_facts_remain_distinct_when_connectivity_does_not_change(self):
        before = design()
        after = copy.deepcopy(before)
        after["pages"][0]["symbols"].append(symbol("unused"))
        self.assertTrue(self.compare(before, after)[2])
        for field, value in (("number", "99"), ("name", "renamed"), ("no_connect", False)):
            after = copy.deepcopy(before)
            after["pages"][0]["instances"][0]["pins"][1][field] = value
            self.assertTrue(self.compare(before, after)[2])

    def test_public_loaded_observations_confirm_terminal_permutation(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            values = []
            for index in range(2):
                document = design()
                if index:
                    document["pages"][0]["instances"][0]["pins"].reverse()
                    document["occurrence_overrides"][0]["pins"].reverse()
                path = root / f"{index}.toml"
                path.write_text(dumps(table(freeze(document))))
                value = load(path).value
                observed = connectivity(value)
                self.assertEqual([p.pin for p in observed.no_connect], ["q"])
                self.assertIsNotNone(observed.flat)
                values.append(observed)
            self.assertEqual(values[0], values[1])
            self.assertFalse(any(getcontext().flags.values()))


if __name__ == "__main__":
    unittest.main()
