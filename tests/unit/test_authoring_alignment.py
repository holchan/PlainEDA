"""Keep public references and operation snapshots independent of traversal accidents."""

import json
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO

from plaineda.cli import main
from plaineda.commands.artifacts import load
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps
from plaineda.core.geometry import (
    Arc,
    Cubic,
    Line,
    Path,
    Point,
    geometry_from_data,
    geometry_source_data,
)
from plaineda.core.library import register
from plaineda.core.resolution import EMPTY_RESOLVER, Provider, Reference, Resolver
from plaineda.core.source_encoding import filenames
from plaineda.core.source_graph import SourceGraph
from plaineda.schematic.model import Instance, Page, PinOverride, Schematic
from plaineda.schematic.model import from_data as schematic_from_data
from plaineda.schematic.source import source_data as schematic_source
from plaineda.symbol.authoring import blank
from plaineda.symbol.engine import write_source
from plaineda.symbol.model import PhysicalMapping, Pin, Symbol, Unit, View, from_data
from plaineda.symbol.source import source_data
from tests.support import temporary_directory


class ReferenceAlignmentTests(unittest.TestCase):
    def test_hierarchical_page_can_be_validated_without_an_invented_parent_design(self):
        from pathlib import Path

        page = (
            Path(__file__).resolve().parents[2]
            / "docs/examples/schematic/two-channels/schematic.sources/pages/Top.toml"
        )
        selected = load(page, EMPTY_RESOLVER)
        self.assertEqual(selected.domain, "page")
        self.assertEqual(selected.document.require("name"), "Top")

    def test_repeated_loading_does_not_change_the_snapshot(self):
        with temporary_directory() as root:
            selected = root / "symbol.toml"
            selected.write_text(dumps(blank()), encoding="utf-8")
            graph = SourceGraph()
            graph.resolve_table(selected)
            first = graph.snapshot()
            graph.resolve_table(selected)
            self.assertEqual(first, graph.snapshot())
            generic = load(selected, EMPTY_RESOLVER)
            self.assertEqual(first.digest, generic.snapshot.digest)
            self.assertEqual(len(generic.snapshot.edges), 1)

    def test_independent_edge_order_does_not_change_the_snapshot(self):
        first, second = SourceGraph(), SourceGraph()
        for graph, targets in ((first, ("a", "b")), (second, ("b", "a"))):
            for target in targets:
                graph.record("root", target, "ref")
        self.assertEqual(first.snapshot().digest, second.snapshot().digest)

    def test_provider_configuration_cannot_reinterpret_an_artifact_name(self):
        with temporary_directory() as root:
            source = root / "symbol.toml"
            source.write_text(dumps(blank()), encoding="utf-8")
            register(root / "first", "symbol:local/part", source, root / "state")
            other = root / "other.toml"
            other.write_text(dumps(blank("other", "Other")), encoding="utf-8")
            register(root / "local", "symbol:part", other, root / "state")
            first = Provider("first", root / "first")
            selected = Reference.parse("symbol:local/part")
            self.assertEqual(Resolver((first,)).artifact(selected), source)
            combined = Resolver((first, Provider("local", root / "local")))
            self.assertEqual(combined.artifact(selected), source)
            self.assertEqual(combined.select("symbol@local:part", SourceGraph()), other)
            self.assertEqual(Reference.parse("symbol@local:part").provider, "local")
            with self.assertRaises(PlainEDAError) as caught:
                Resolver((first,)).artifact(Reference.parse("symbol@local:part"))
            self.assertEqual(caught.exception.diagnostic.code, "PROVIDER_NOT_FOUND")

    def test_qualified_reference_rejects_malformed_provider_names(self):
        for value in ("symbol@:part", "symbol@a@b:part", "symbol@../a:part"):
            with self.subTest(value=value), self.assertRaises(PlainEDAError):
                Reference.parse(value)


class SourceEncodingTests(unittest.TestCase):
    def test_why_accepts_writer_bare_rail_keys_and_reuses_emitted_origins(self):
        from pathlib import Path

        fixture = (
            Path(__file__).resolve().parents[1] / "fixtures/analysis/em-ports/geometry/launch.toml"
        )
        original = fixture.read_text(encoding="utf-8")
        with temporary_directory() as root:
            source = root / "launch.toml"

            def query(field):
                output = StringIO()
                with redirect_stdout(output):
                    code = main(["why", str(source), field, "--json"])
                self.assertEqual(code, 0, output.getvalue())
                return json.loads(output.getvalue())

            for rail in ("3V3", "-VEE", "123"):
                with self.subTest(rail=rail):
                    source.write_text(
                        original.replace("conductors.SIG", f"conductors.{rail}"),
                        encoding="utf-8",
                    )
                    bare = query(f"conductors.{rail}.max")
                    quoted = query(f'conductors."{rail}".max')
                    self.assertEqual(bare["value"], [10, 1, 1.2])
                    self.assertEqual(query("length_unit")["value"], "mm")
                    self.assertEqual(quoted["value"], bare["value"])
                    for reading in (bare, quoted):
                        self.assertEqual(len(reading["origins"]), 1)
                        origin = reading["origins"][0]
                        self.assertEqual(Path(origin["source"]), source)
                        repeated = query(origin["field"])
                        self.assertEqual(repeated["value"], reading["value"])
                        self.assertEqual(repeated["origins"], reading["origins"])

    def test_explicit_path_chain_preserves_curves_without_repeated_segment_starts(self):
        geometry = Path(
            (
                Line(Point(0, 0), Point(1, 0)),
                Arc(Point(1, 0), Point(0, 1), Point(0, 0), False),
                Cubic(Point(0, 1), Point(0, 2), Point(-1, 2), Point(-1, 1)),
            )
        )
        encoded = geometry_source_data(geometry)
        self.assertEqual(geometry_from_data(encoded), geometry)
        self.assertEqual(encoded.require("start"), (0, 0))
        from plaineda.core.document import sequence, table

        for raw in sequence(encoded.require("segments")):
            row = table(raw)
            self.assertIsNone(row.get("start"))
            self.assertIsNone(row.get("end"))
            self.assertIsNotNone(row.get("to"))
        first = table(sequence(encoded.require("segments"))[0])
        for invalid in (first.with_field("start", (0, 0)), first.with_field("kind", "M")):
            with self.assertRaises(PlainEDAError):
                geometry_from_data(encoded.with_field("segments", (invalid,)))

    def test_minimal_symbol_encoder_and_creation_use_the_same_source(self):
        value = from_data(blank("symbol:test", "Test"))
        self.assertEqual(source_data(value), blank("symbol:test", "Test"))

    def test_multipart_views_repeated_pin_names_and_numeric_state_roundtrip(self):
        pins = tuple(
            Pin(str(i), "IN", i, Point(10, i * 10), Point(0, i * 10), visible=False)
            for i in range(2)
        )
        view = View("normal", pins, color=0, contents_type=1, names_visible=False)
        symbol = Symbol(
            "dual",
            "Dual",
            tuple(Unit(part, (view, replace(view, name="convert"))) for part in "AB"),
            mappings=tuple(PhysicalMapping(part, ((0, " 1 "), (1, '"2"')), part) for part in "AB"),
            numbering=1,
        )
        encoded = source_data(symbol)
        self.assertEqual(from_data(encoded), symbol)
        self.assertEqual(source_data(from_data(encoded)), encoded)
        self.assertNotIn("aliases", dict(encoded.entries))

    def test_sparse_instance_overrides_keep_explicit_false_and_empty_values(self):
        pin = Pin("IN", "IN", 0, Point(10, 0), Point(0, 0), no_connect=True)
        symbol = Symbol("part", "Part", (Unit("main", (View("normal", (pin,)),)),))
        instance = Instance(
            "U1",
            "part",
            "main",
            Point(0, 0),
            pins=(PinOverride("IN", no_connect=False, name="", number=""),),
            primitive=None,
        )
        value = Schematic("circuit", "Circuit", (Page("main", "main", (instance,)),), (symbol,))
        encoded = schematic_source(value)
        decoded = schematic_from_data(encoded)
        self.assertEqual(decoded, value)
        override = decoded.pages[0].instances[0].pins[0]
        self.assertIs(override.no_connect, False)
        self.assertEqual(override.name, "")
        self.assertIsNone(decoded.pages[0].instances[0].primitive)

    def test_named_filenames_do_not_change_when_a_new_definition_is_inserted(self):
        first = filenames((("a", "VIA_8_18"), ("b", "QFN_PAD")))
        second = filenames((("c", "A_NEW_PAD"), ("b", "QFN_PAD"), ("a", "VIA_8_18")))
        self.assertEqual(first, {key: second[key] for key in first})
        self.assertEqual(first["a"], "VIA_8_18.toml")
        escaped = filenames((("a", "CON"), ("b", "via"), ("c", "VIA"), ("d", "../escape")))
        self.assertEqual(len(set(name.casefold() for name in escaped.values())), 4)
        self.assertTrue(all("/" not in name and "\\" not in name for name in escaped.values()))
        reserved = filenames((("body", "artwork"),), reserved=("artwork.toml",))
        self.assertNotEqual(reserved["body"], "artwork.toml")

    def test_generic_diff_uses_symbol_collection_semantics(self):
        from plaineda.core.comparison import compare

        with temporary_directory() as root:
            symbols = (Symbol("a", "A"), Symbol("b", "B"))
            for value in symbols:
                write_source(value, root / (value.id + ".toml"), root / "assets")
            loaded = []
            for order in (("a", "b"), ("b", "a")):
                path = root / ("-".join(order) + ".toml")
                path.write_text(
                    'schema="plaineda/collection/1"\ndomain="symbol"\nsymbols=['
                    + ",".join('{ref="' + key + '.toml"}' for key in order)
                    + "]\n",
                    encoding="utf-8",
                )
                loaded.append(load(path, EMPTY_RESOLVER))
            self.assertEqual(compare(loaded[0].semantic, loaded[1].semantic), ())

    def test_port_geometry_diff_distinguishes_literal_conductor_keys(self):
        header = 'schema = "plaineda/port-geometry/1"\nlength_unit = "mm"\nsheets = {}\n'
        signal = "[conductors.SIG]\nmin = [0, 0, 0]\nmax = [10, 1, 1]\n"
        dotted = '[conductors."SIG."]\nmin = [15, 0, 0]\nmax = [20, 1, 1]\n'
        with temporary_directory() as root:
            before, after, reordered = (
                root / name for name in ("before.toml", "after.toml", "reordered.toml")
            )
            before.write_text(header + signal + dotted, encoding="utf-8")
            after.write_text(
                header + signal.replace("[10,", "[11,") + dotted.replace("[20,", "[22,"),
                encoding="utf-8",
            )
            reordered.write_text(header + dotted + signal, encoding="utf-8")
            for flags in ([], ["--json"]):
                with self.subTest(flags=flags):
                    output = StringIO()
                    with redirect_stdout(output):
                        code = main(["diff", str(before), str(after), *flags])
                    self.assertEqual(code, 2, output.getvalue())
                    if flags:
                        self.assertEqual(
                            json.loads(output.getvalue()),
                            {
                                "equivalent": False,
                                "changes": [
                                    {
                                        "path": path,
                                        "before": old,
                                        "after": new,
                                        "before_present": True,
                                        "after_present": True,
                                        "before_field": field,
                                        "after_field": field,
                                    }
                                    for path, old, new, field in (
                                        (
                                            "conductors.SIG.max[0]",
                                            10,
                                            11,
                                            "conductors.SIG.max[index=0]",
                                        ),
                                        (
                                            'conductors."SIG.".max[0]',
                                            20,
                                            22,
                                            'conductors."SIG.".max[index=0]',
                                        ),
                                    )
                                ],
                            },
                        )
                    else:
                        self.assertIn("conductors.SIG.max[0]: 10 -> 11", output.getvalue())
                        self.assertIn('conductors."SIG.".max[0]: 20 -> 22', output.getvalue())
                        self.assertIn("before why: conductors.SIG.max[index=0]", output.getvalue())
                        self.assertIn(
                            'after why: conductors."SIG.".max[index=0]', output.getvalue()
                        )
                    output = StringIO()
                    with redirect_stdout(output):
                        code = main(["diff", str(before), str(reordered), *flags])
                    self.assertEqual(code, 0, output.getvalue())
                    if flags:
                        self.assertEqual(
                            json.loads(output.getvalue()), {"equivalent": True, "changes": []}
                        )
                    else:
                        self.assertEqual(output.getvalue(), "Semantically equivalent\n")

    def test_port_geometry_diff_queries_conductor_bounds_on_each_operand(self):
        from pathlib import Path

        from plaineda.application import Context, registry

        fixture = (
            Path(__file__).resolve().parents[1] / "fixtures/analysis/em-ports/geometry/launch.toml"
        )
        original = fixture.read_text(encoding="utf-8")
        with temporary_directory() as root:
            for conductor, key in (("SIG", "SIG"), ("SIG.", '"SIG."')):
                with self.subTest(conductor=conductor):
                    before_text = original.replace("[conductors.SIG]", f"[conductors.{key}]")
                    after_text = before_text.replace(
                        "max = [10000, 1000, 1200]", "max = [10000, 1000, 1400]"
                    )
                    before = root / f"{conductor.replace('.', 'dot')}-before.toml"
                    after = root / f"{conductor.replace('.', 'dot')}-after.toml"
                    before.write_text(before_text, encoding="utf-8")
                    after.write_text(after_text, encoding="utf-8")
                    field = f"conductors.{key}.max[index=2]"

                    _, _, changes = registry().diff(before, after, Context(EMPTY_RESOLVER))
                    self.assertEqual(len(changes), 1)
                    self.assertEqual(changes[0].before_field, field)
                    self.assertEqual(changes[0].after_field, field)

                    output = StringIO()
                    with redirect_stdout(output):
                        code = main(["diff", str(before), str(after), "--json"])
                    self.assertEqual(code, 2, output.getvalue())
                    change = json.loads(output.getvalue())["changes"][0]
                    self.assertEqual(change["before_field"], field)
                    self.assertEqual(change["after_field"], field)
                    self.assertEqual(change["path"], f"conductors.{key}.max[2]")

                    for source, selected, expected in (
                        (before, change["before_field"], 1.2),
                        (after, change["after_field"], 1.4),
                    ):
                        why = StringIO()
                        with redirect_stdout(why):
                            code = main(["why", str(source), selected, "--json"])
                        self.assertEqual(code, 0, why.getvalue())
                        self.assertEqual(json.loads(why.getvalue())["value"], expected)

    def test_port_geometry_face_queries_follow_authored_order_and_duplicates(self):
        from pathlib import Path

        fixture = (
            Path(__file__).resolve().parents[1] / "fixtures/analysis/em-ports/geometry/launch.toml"
        )
        original = fixture.read_text(encoding="utf-8")
        first_face = "  { min = [0, -1000, 0], max = [0, 1000, 1000] },"
        second_face = "  { min = [10000, -1000, 0], max = [10000, 1000, 1000] },"
        changed_first = "  { min = [0, -1000, 0], max = [0, 800, 1000] },"
        original_faces = f"faces = [\n{first_face}\n{second_face}\n]"
        reversed_faces = f"faces = [\n{second_face}\n{changed_first}\n]"
        with temporary_directory() as root:
            before = root / "before.toml"
            after = root / "after.toml"
            reversed = root / "reversed.toml"
            reordered = root / "reordered.toml"
            changed = original.replace(
                original_faces, f"faces = [\n{changed_first}\n{second_face}\n]"
            )
            reversed.write_text(original.replace(original_faces, reversed_faces), encoding="utf-8")
            before.write_text(original, encoding="utf-8")
            after.write_text(changed, encoding="utf-8")
            reordered.write_text(
                original.replace(original_faces, f"faces = [\n{second_face}\n{first_face}\n]"),
                encoding="utf-8",
            )

            output = StringIO()
            with redirect_stdout(output):
                code = main(["diff", str(before), str(reversed), "--json"])
            self.assertEqual(code, 2, output.getvalue())
            change = json.loads(output.getvalue())["changes"][0]
            self.assertEqual(change["path"], "sheets.launch.faces[0].max[1]")
            self.assertEqual(change["before_field"], "sheets.launch.faces[index=0].max[index=1]")
            self.assertEqual(change["after_field"], "sheets.launch.faces[index=1].max[index=1]")

            for source, selected, expected in (
                (before, change["before_field"], 1),
                (reversed, change["after_field"], 0.8),
            ):
                why = StringIO()
                with redirect_stdout(why):
                    code = main(["why", str(source), selected, "--json"])
                self.assertEqual(code, 0, why.getvalue())
                reading = json.loads(why.getvalue())
                self.assertEqual(reading["value"], expected)
                self.assertEqual(Path(reading["origins"][0]["source"]), source)
                self.assertEqual(reading["origins"][0]["field"], selected)

            output = StringIO()
            with redirect_stdout(output):
                code = main(["diff", str(reversed), str(before), "--json"])
            self.assertEqual(code, 2, output.getvalue())
            reverse_change = json.loads(output.getvalue())["changes"][0]
            self.assertEqual(reverse_change["before_field"], change["after_field"])
            self.assertEqual(reverse_change["after_field"], change["before_field"])

            output = StringIO()
            with redirect_stdout(output):
                code = main(["diff", str(before), str(reordered), "--json"])
            self.assertEqual(code, 0, output.getvalue())
            self.assertEqual(json.loads(output.getvalue()), {"equivalent": True, "changes": []})

            duplicate_text = original.replace(
                f"{second_face}\n]", f"{second_face}\n{second_face}\n]"
            )
            duplicate = root / "duplicate.toml"
            duplicate.write_text(duplicate_text, encoding="utf-8")
            output = StringIO()
            with redirect_stdout(output):
                code = main(["diff", str(before), str(duplicate), "--json"])
            self.assertEqual(code, 2, output.getvalue())
            added = json.loads(output.getvalue())["changes"][0]
            self.assertEqual(added["path"], "sheets.launch.faces[2]")
            self.assertNotIn("before_field", added)
            self.assertEqual(added["after_field"], "sheets.launch.faces[index=2]")

            output = StringIO()
            with redirect_stdout(output):
                code = main(["diff", str(duplicate), str(before), "--json"])
            self.assertEqual(code, 2, output.getvalue())
            removed = json.loads(output.getvalue())["changes"][0]
            self.assertEqual(removed["before_field"], "sheets.launch.faces[index=2]")
            self.assertNotIn("after_field", removed)


if __name__ == "__main__":
    unittest.main()
