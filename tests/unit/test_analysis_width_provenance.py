"""Width readings retain physical rule identity and effective authored ownership."""

import shutil
import unittest
from decimal import Decimal as D
from pathlib import Path

from plaineda.analysis.network import summary_rows
from plaineda.application import Context, registry
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json, sequence, table
from plaineda.core.resolution import Resolver
from tests.support import temporary_directory

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/analysis/board-return-projection"


class WidthProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(temporary_directory()) / "relocated"
        shutil.copytree(FIXTURE, self.root)
        self.study = self.root / "study.toml"
        self.api = registry()
        self.replace(
            "constraints.toml",
            "[[csets]]",
            '[[net_classes]]\nname = "AUX"\ndomain = "physical"\n\n[[csets]]',
            count=1,
        )
        self.replace(
            "constraints.toml",
            'class_rules = [{ domain = "physical", class = "CHANNEL", cset = "JOIN_WIDTH" }]',
            "class_rules = [\n"
            '  { domain = "physical", class = "AUX", cset = "NECK_WIDTH" },\n'
            '  { domain = "physical", class = "CHANNEL", cset = "JOIN_WIDTH" },\n]',
        )
        self.spacing = '[[csets]]\nname = "JOIN_WIDTH"\nfamily = "spacing"\n\n'
        self.replace("constraints.toml", "[[csets]]", self.spacing + "[[csets]]", count=1)

    def replace(self, filename, old, new, count=-1):
        path = self.root / filename
        source = path.read_text(encoding="utf-8")
        self.assertIn(old, source)
        path.write_text(source.replace(old, new, count), encoding="utf-8")

    def load(self):
        return self.api.load(self.study, Context(Resolver(())), portable=True)

    def projection(self, loaded):
        return table(loaded.display.require("return_projection"))

    def scopes(self, loaded):
        return tuple(map(table, sequence(self.projection(loaded).require("width_scopes"))))

    def read(self, loaded, region="JOIN", field="width_min"):
        for index, scope in enumerate(self.scopes(loaded)):
            for rule_index, rule in enumerate(map(table, sequence(scope.require("rules")))):
                if rule.require("region") == region:
                    reading = self.api.read(
                        loaded,
                        (
                            "return_projection",
                            f"width_scopes[index={index}]",
                            f"rules[index={rule_index}]",
                            field,
                        ),
                    )
                    self.assertEqual(
                        reading,
                        self.api.read(
                            loaded,
                            (
                                "return_projection",
                                f"width_scopes[facts={canonical_json(scope)}]",
                                f"rules[facts={canonical_json(rule)}]",
                                field,
                            ),
                        ),
                    )
                    return reading
        self.fail(f"Missing {region} rule")

    def owners(self, reading):
        return {(Path(event.source).name, ".".join(event.field)) for event in reading.origins}

    def test_missing_copper_retains_signal_readings_and_origins(self):
        (self.root / "copper.toml").write_text(
            'schema = "plaineda/board-copper/1"\n', encoding="utf-8"
        )
        loaded = self.load()
        projection = self.projection(loaded)
        self.assertEqual(projection.require("status"), "unavailable")
        self.assertEqual(projection.require("reason"), "return-copper-missing")
        self.assertEqual(projection.require("field"), "copper.shapes")
        self.assertEqual(projection.require("route"), "routing.routes[index=0]")
        self.assertEqual(projection.require("signal_net"), "SIGNAL")
        self.assertEqual(projection.require("signal_layer"), "TOP")
        self.assertEqual(projection.require("unit"), "mm")
        self.assertEqual(projection.require("width"), D(".20"))
        scopes = self.scopes(loaded)
        self.assertEqual(
            [(scope.require("from"), scope.require("to")) for scope in scopes],
            [((4, 5), (8, 5)), ((8, 5), (12, 5)), ((12, 5), (16, 5))],
        )
        self.assertEqual(
            [scope.require("precedence") for scope in scopes],
            ["single", "unresolved", "single"],
        )
        self.assertIs(self.read(loaded, "NECK", "below_minimum").value, False)
        comparison = self.api.read(
            loaded,
            ("return_projection", "width_scopes[index=2]", "rules[index=0]", "below_minimum"),
        )
        self.assertIs(comparison.value, True)
        owners = self.owners(comparison)
        self.assertIn(("board.toml", "routing.routes[index=0].width"), owners)
        self.assertIn(("board.toml", "routing.routes[index=0].layer"), owners)
        self.assertIn(("constraints.toml", "csets[index=2].rules.width_min"), owners)
        endpoint = self.api.read(
            loaded, ("return_projection", "width_scopes[index=2]", "from")
        )
        self.assertEqual(endpoint.value, (12, 5))
        self.assertTrue(any(name == "constraints.toml" for name, _ in self.owners(endpoint)))
        rows = dict(summary_rows(loaded.display))
        self.assertIn("return-copper-missing at copper.shapes", rows["Return projection"])
        self.assertIn("drawn width 0.20 mm", rows["Signal trace"])
        self.assertIn(
            "JOIN/CHANNEL/JOIN_WIDTH min 0.24 mm (below)",
            str(summary_rows(loaded.display)),
        )
        for field in ("intervals", "lengths"):
            with self.assertRaises(PlainEDAError) as caught:
                self.api.read(loaded, ("return_projection", field))
            self.assertEqual(caught.exception.diagnostic.code, "FIELD_NOT_FOUND")

        self.replace(
            "board.toml",
            'kind = "line", to = [22, 5]',
            'kind = "line", to = [22, 5], taper = { end_width = 0.30 }',
        )
        loaded = self.load()
        projection = self.projection(loaded)
        self.assertEqual(projection.require("reason"), "return-copper-missing")
        self.assertEqual(
            table(projection.require("width_limitation")).require("reason"), "variable-width"
        )
        self.assertIsNone(projection.get("width"))
        self.assertEqual(self.read(loaded).value, D(".24"))
        for scope in self.scopes(loaded):
            for rule in map(table, sequence(scope.require("rules"))):
                self.assertIsNone(rule.get("below_minimum"))
        self.assertIn("width comparison unavailable", str(summary_rows(loaded.display)))
        self.replace("board.toml", ', taper = { end_width = 0.30 }', "")
        self.replace("constraints.toml", "width_min = 0.18", "width_max = 0.28")
        self.replace("constraints.toml", "width_min = 0.24", "width_max = 0.28")
        projection = self.projection(self.load())
        self.assertEqual(projection.require("reason"), "return-copper-missing")
        self.assertEqual(projection.require("width_scopes"), ())
        self.assertEqual(projection.require("width"), D(".20"))

    def test_same_physical_class_rules_with_different_csets_are_refused(self):
        self.replace(
            "constraints.toml",
            '  { domain = "physical", class = "AUX", cset = "NECK_WIDTH" },\n',
            "",
        )
        self.replace(
            "constraints.toml",
            '  { domain = "physical", class = "CHANNEL", cset = "JOIN_WIDTH" },',
            '  { domain = "physical", class = "CHANNEL", cset = "JOIN_WIDTH" },\n'
            '  { domain = "physical", class = "CHANNEL", cset = "NECK_WIDTH" },',
        )
        with self.assertRaises(PlainEDAError) as caught:
            self.load()
        self.assertEqual(caught.exception.diagnostic.code, "BOARD_DUPLICATE_REGION_CLASS_RULE")

    def test_reordered_duplicate_family_names_and_inactive_class(self):
        for spacing_last in (False, True):
            for active_first in (False, True):
                with self.subTest(spacing_last=spacing_last, active_first=active_first):
                    if spacing_last and not active_first:
                        self.replace("constraints.toml", self.spacing, "")
                        self.replace(
                            "constraints.toml", "[[regions]]", self.spacing + "[[regions]]", 1
                        )
                    aux = '  { domain = "physical", class = "AUX", cset = "NECK_WIDTH" },'
                    active = '  { domain = "physical", class = "CHANNEL", cset = "JOIN_WIDTH" },'
                    if active_first:
                        self.replace("constraints.toml", aux + "\n" + active, active + "\n" + aux)
                    elif spacing_last:
                        self.replace("constraints.toml", active + "\n" + aux, aux + "\n" + active)
                    loaded = self.load()
                    self.assertEqual(self.projection(loaded).require("status"), "described")
                    reading = self.read(loaded)
                    self.assertEqual(reading.value, D(".24"))
                    owners = self.owners(reading)
                    cset_index = 1 if spacing_last else 2
                    relation_index = 0 if active_first else 1
                    self.assertIn(
                        ("constraints.toml", f"csets[index={cset_index}].rules.width_min"), owners
                    )
                    self.assertIn(
                        (
                            "constraints.toml",
                            f'regions[name="JOIN"].class_rules[index={relation_index}].cset',
                        ),
                        owners,
                    )
                    self.assertIn(
                        ("board.toml", 'logical.nets[name="SIGNAL"].classes.physical'), owners
                    )
                    self.assertIn(("study.toml", "board"), owners)
                    self.assertFalse(
                        any(f"csets[index={2 if spacing_last else 0}]." in key for _, key in owners)
                    )
                    self.assertFalse(
                        any(f"class_rules[index={1 - relation_index}]" in key for _, key in owners)
                    )
                    self.assertEqual(self.read(loaded, "NECK").value, D(".18"))

    def test_layer_minimum_uses_authored_group_even_when_equal_to_common(self):
        groups = (
            'layers = [{ names = ["BOTTOM"], width_min = 0.30 }, '
            '{ names = ["TOP"], width_min = 0.23 }]'
        )
        self.replace(
            "constraints.toml",
            "rules = { width_min = 0.18 }",
            "rules = { width_min = 0.18 }\n" + groups,
        )
        for minimum in ("0.23", "0.18", None):
            with self.subTest(minimum=minimum):
                if minimum == "0.18":
                    self.replace("constraints.toml", "width_min = 0.23", "width_min = 0.18")
                elif minimum is None:
                    self.replace("constraints.toml", ', { names = ["TOP"], width_min = 0.18 }', "")
                loaded = self.load()
                reading = self.read(loaded, "NECK")
                self.assertEqual(reading.value, D(minimum or "0.18"))
                self.assertIs(self.read(loaded, "NECK", "below_minimum").value, minimum == "0.23")
                owners = self.owners(reading)
                prefix = 'csets[name="NECK_WIDTH"]'
                expected = "rules.width_min" if minimum is None else "layers[index=1].width_min"
                self.assertIn(("constraints.toml", prefix + "." + expected), owners)
                self.assertIn(("board.toml", "routing.routes[index=0].layer"), owners)
                if minimum is not None:
                    self.assertIn(("constraints.toml", prefix + ".layers[index=1].names"), owners)
                    self.assertNotIn(("constraints.toml", prefix + ".rules.width_min"), owners)
                self.assertEqual(self.read(loaded).value, D(".24"))

    def test_irrelevant_geometry_is_skipped_and_relevant_geometry_limits_only_scopes(self):
        baseline = self.projection(self.load())
        self.replace(
            "constraints.toml",
            'type = "rectangle", origin = [4, 3], size = [8, 4]',
            'type = "circle", center = [8, 5], radius = 2',
        )
        self.replace("constraints.toml", "width_min = 0.18", "width_max = 0.28")
        self.replace("constraints.toml", "width_min = 0.24", "width_max = 0.28")
        loaded = self.load()
        self.assertEqual(self.scopes(loaded), ())
        self.assertIsNone(self.projection(loaded).get("width_scope_limitation"))
        self.replace("constraints.toml", "width_max = 0.28", "width_min = 0.18", 1)
        self.replace("constraints.toml", "width_max = 0.28", "width_min = 0.24", 1)
        loaded = self.load()
        projection = self.projection(loaded)
        self.assertEqual(projection.require("status"), "described")
        self.assertIsNone(projection.get("width_scopes"))
        self.assertEqual(
            dict(table(projection.require("width_scope_limitation")).entries),
            {
                "reason": "unsupported-geometry",
                "field": "constraints.regions[NECK].shapes[index=0]",
            },
        )
        for key in ("intervals", "lengths", "width"):
            self.assertEqual(projection.require(key), baseline.require(key))
        rows = dict(summary_rows(loaded.display))
        self.assertIn("14 mm covered", rows["Return coverage"])
        self.assertIn("unsupported-geometry", rows["Width scopes"])
        opening = next(
            i
            for i, row in enumerate(map(table, sequence(projection.require("intervals"))))
            if row.require("state") == "opening"
        )
        reading = self.api.read(
            loaded, ("return_projection", f"intervals[index={opening}]", "from")
        )
        self.assertEqual(reading.value, (6, 5))
        self.assertTrue(any(name == "copper.toml" for name, _ in self.owners(reading)))
        with self.assertRaises(PlainEDAError) as caught:
            self.api.read(loaded, ("return_projection", "width_scopes[index=0]", "from"))
        self.assertEqual(caught.exception.diagnostic.code, "FIELD_NOT_FOUND")
        self.replace(
            "board.toml",
            'kind = "line", to = [22, 5]',
            'kind = "line", to = [22, 5], taper = { end_width = 0.30 }',
        )
        projection = self.projection(self.load())
        self.assertIsNotNone(projection.get("width_scope_limitation"))
        self.assertIsNotNone(projection.get("width_limitation"))

    def test_equal_segment_override_owns_width_and_comparison(self):
        self.replace(
            "board.toml", 'kind = "line", to = [22, 5]', 'kind = "line", to = [22, 5], width = 0.20'
        )
        for route_width in ("0.20", "0.30"):
            if route_width == "0.30":
                self.replace("board.toml", "width = 0.20\nsegments", "width = 0.30\nsegments")
            loaded = self.load()
            comparison = self.read(loaded, field="below_minimum")
            self.assertIs(comparison.value, True)
            width = self.api.read(loaded, ("return_projection", "width"))
            self.assertEqual(width.value, D(".20"))
            for reading in (width, comparison):
                owners = self.owners(reading)
                self.assertIn(
                    ("board.toml", "routing.routes[index=0].segments[index=0].width"), owners
                )
                self.assertNotIn(("board.toml", "routing.routes[index=0].width"), owners)

    def test_route_width_and_rule_edits_and_shared_rule(self):
        loaded = self.load()
        self.assertIn(
            ("board.toml", "routing.routes[index=0].width"),
            self.owners(self.read(loaded, field="below_minimum")),
        )
        self.replace("board.toml", "width = 0.20", "width = 0.17")
        for region in ("JOIN", "NECK"):
            self.assertIs(self.read(self.load(), region, "below_minimum").value, True)
        self.replace("board.toml", "width = 0.17", "width = 0.20")
        self.replace("constraints.toml", "width_min = 0.24", "width_min = 0.20")
        self.assertIs(self.read(self.load(), field="below_minimum").value, False)
        self.replace(
            "constraints.toml",
            'class = "CHANNEL", cset = "JOIN_WIDTH"',
            'class = "CHANNEL", cset = "NECK_WIDTH"',
        )
        loaded = self.load()
        self.assertEqual(self.read(loaded).value, D(".18"))
        self.assertIn(
            ("constraints.toml", 'regions[name="JOIN"].class_rules[index=1].cset'),
            self.owners(self.read(loaded)),
        )

    def test_varying_taper_retains_centerline_and_refuses_absent_scalars(self):
        baseline = self.projection(self.load())
        self.replace(
            "board.toml",
            'kind = "line", to = [22, 5]',
            'kind = "line", to = [22, 5], taper = { end_width = 0.30 }',
        )
        loaded = self.load()
        projection = self.projection(loaded)
        self.assertEqual(projection.require("status"), "described")
        for key in ("intervals", "lengths"):
            self.assertEqual(projection.require(key), baseline.require(key))
        self.assertEqual(
            dict(table(projection.require("lengths")).entries),
            {"covered": 14, "opening": 2, "layer-absent": 4, "uncovered": 0},
        )
        limitation = table(projection.require("width_limitation"))
        self.assertEqual(limitation.require("reason"), "variable-width")
        self.assertEqual(
            limitation.require("field"), "routing.routes[index=0].segments[index=0].taper"
        )
        self.assertIsNone(projection.get("width"))
        self.assertIn(
            "width comparison unavailable at routing.routes[index=0].segments[index=0].taper",
            str(summary_rows(loaded.display)),
        )
        self.assertTrue(
            any(scope.require("precedence") == "unresolved" for scope in self.scopes(loaded))
        )
        self.assertEqual(self.read(loaded).value, D(".24"))
        for path in (
            ("return_projection", "width"),
            ("return_projection", "width_scopes[index=0]", "rules[index=0]", "below_minimum"),
        ):
            with self.assertRaises(PlainEDAError) as caught:
                self.api.read(loaded, path)
            self.assertEqual(caught.exception.diagnostic.code, "FIELD_NOT_FOUND")
        for scope in self.scopes(loaded):
            for rule in map(table, sequence(scope.require("rules"))):
                self.assertIsNone(rule.get("below_minimum"))

    def test_ref_constraints_and_reversed_ports(self):
        before = self.load()
        before_to = self.scopes(before)[-1].require("to")
        before_values = {region: self.read(before, region).value for region in ("JOIN", "NECK")}
        (self.root / "shared.toml").write_bytes((self.root / "constraints.toml").read_bytes())
        self.replace("board.toml", 'file = "constraints.toml"', 'ref = "shared.toml"')
        source = self.study.read_text(encoding="utf-8")
        header, first, second = source.split("[[ports]]")
        second, sweep = second.split("[sweep]")
        self.study.write_text(
            header + "[[ports]]" + second + "[[ports]]" + first + "[sweep]" + sweep,
            encoding="utf-8",
        )
        loaded = self.load()
        self.assertEqual(self.scopes(loaded)[0].require("from"), before_to)
        for region in ("JOIN", "NECK"):
            reading = self.read(loaded, region)
            self.assertEqual(reading.value, before_values[region])
            shared = [
                event for event in reading.origins if Path(event.source).name == "shared.toml"
            ]
            self.assertTrue(shared)
            self.assertTrue(all(event.category == "shared-ref" for event in shared))

    def test_each_captured_input_rejects_change_for_width_readings(self):
        loaded = self.load()
        for item in loaded.snapshot.inputs:
            original = item.path.read_bytes()
            with self.subTest(source=item.path.relative_to(self.root)):
                try:
                    item.path.write_bytes(original + b"\n# changed\n")
                    with self.assertRaises(PlainEDAError) as caught:
                        self.read(loaded, field="below_minimum")
                    self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
                    self.assertEqual(caught.exception.diagnostic.location, str(item.path))
                finally:
                    item.path.write_bytes(original)
                self.assertIs(self.read(loaded, field="below_minimum").value, True)
