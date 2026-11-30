"""Selected fields explain authored boundaries without attributing model defaults to files."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from plaineda.cli import main
from plaineda.core.composition import field_path, lookup
from plaineda.core.document import dumps
from plaineda.core.provenance import explain
from plaineda.core.source_graph import SourceGraph
from plaineda.schematic.authoring import blank_page
from plaineda.symbol.authoring import blank, blank_unit
from tests.support import temporary_directory

ROOT = Path(__file__).resolve().parents[2]


def invoke(*arguments):
    with redirect_stdout(io.StringIO()) as output:
        status = main([*arguments, "--json"])
    return status, json.loads(output.getvalue())


class ProvenanceTests(unittest.TestCase):
    def test_public_composed_vector_and_coordinates_share_assignment_origin(self):
        base = ROOT / "tests/fixtures/analysis/em-ports/geometry/launch.toml"
        with temporary_directory() as root:
            shutil.copyfile(base, root / "base.toml")
            owner = root / "geometry.toml"
            composing_source = str(owner.resolve())
            for vector, expected_z in (
                ("[10000,1000,1400]", 1.4),
                ("[10000,1000,1200]", 1.2),
            ):
                owner.write_text(
                    'schema="plaineda/composition/1"\n'
                    'compose=[{source="base.toml"},'
                    f'{{set={{"conductors.SIG.max"={vector}}}}}]\n',
                    encoding="utf-8",
                )
                status, whole = invoke("why", str(owner), "conductors.SIG.max")
                self.assertEqual(status, 0, whole)
                status, z = invoke("why", str(owner), "conductors.SIG.max[index=2]")
                self.assertEqual(status, 0, z)
                status, x = invoke("why", str(owner), "conductors.SIG.max[index=0]")
                self.assertEqual(status, 0, x)

                self.assertEqual(whole["value"], [10, 1, expected_z])
                self.assertEqual(z["value"], expected_z)
                self.assertEqual(x["value"], 10)
                whole_edit = whole["origins"][-1]
                self.assertEqual(
                    (
                        whole_edit["category"],
                        whole_edit["source"],
                        whole_edit["field"],
                        whole_edit["operation"],
                    ),
                    ("compose-edit", composing_source, "conductors.SIG.max", 1),
                )
                for reading in (z, x):
                    self.assertEqual(reading["origins"][-1], whole_edit)

            status, reference = invoke("why", str(owner), "conductors.REF.max[index=2]")
            self.assertEqual(status, 0, reference)
            self.assertFalse(
                any(
                    origin.get("category") == "compose-edit"
                    for origin in reference["origins"]
                )
            )
            self.assertTrue(
                any(
                    origin.get("category") == "compose-source"
                    and origin.get("field") == "conductors.REF.max[index=2]"
                    and origin.get("source") == str((root / "base.toml").resolve())
                    for origin in reference["origins"]
                ),
                reference,
            )
            status, missing = invoke("why", str(owner), "conductors.SIG.max[index=3]")
            self.assertEqual(status, 1)
            self.assertEqual(missing["error"], "FIELD_NOT_FOUND")

    def test_default_of_collection_applies_to_selected_member(self):
        with temporary_directory() as root:
            (root / "blank.toml").write_text("max=[4,5,6]\n", encoding="utf-8")
            (root / "base.toml").write_text("max=[1,2,3]\n", encoding="utf-8")
            owner = root / "compose.toml"
            owner.write_text(
                'schema="plaineda/composition/1"\n'
                'blank={ref="blank.toml"}\n'
                'compose=[{source="base.toml"},{default=["max"]}]\n',
                encoding="utf-8",
            )
            graph = SourceGraph()
            resolved = graph.resolve_table(owner, owner=owner)
            document = graph.document(owner)

            whole_path = field_path("max")
            member_path = field_path("max[index=2]")
            whole_origins = explain(graph, document, whole_path, owner)
            member_origins = explain(graph, document, member_path, owner)
            whole_default = tuple(
                origin for origin in whole_origins if origin.category == "default/derived"
            )
            member_default = tuple(
                origin for origin in member_origins if origin.category == "default/derived"
            )
            self.assertEqual(lookup(resolved, whole_path), (4, 5, 6))
            self.assertEqual(lookup(resolved, member_path), 6)
            self.assertEqual(member_default, whole_default)
            self.assertEqual(len(member_default), 1)
            self.assertEqual(member_default[0].field, ("max",))
            self.assertEqual(member_default[0].operation, 1)

    def test_collection_member_edit_keeps_sibling_and_literal_key_histories_separate(self):
        with temporary_directory() as root:
            (root / "base.toml").write_text(
                'rows=[{id="A",power=1},{id="0",power=2}]\n'
                '"rows[0]"=8\n',
                encoding="utf-8",
            )
            owner = root / "compose.toml"
            owner.write_text(
                'schema="plaineda/composition/1"\n'
                'compose=[{source="base.toml"},'
                '{set={"rows[id=A].power"=9}}]\n',
                encoding="utf-8",
            )
            graph = SourceGraph()
            resolved = graph.resolve_table(owner, owner=owner)
            document = graph.document(owner)

            whole_path = field_path("rows")
            changed_path = field_path("rows[id=A].power")
            sibling_path = field_path("rows[0].power")
            literal_path = field_path('"rows[0]"')
            whole_origins = explain(graph, document, whole_path, owner)
            changed_origins = explain(graph, document, changed_path, owner)
            sibling_origins = explain(graph, document, sibling_path, owner)
            literal_origins = explain(graph, document, literal_path, owner)
            edit = next(
                origin for origin in whole_origins if origin.category == "compose-edit"
            )

            self.assertEqual(lookup(resolved, changed_path), 9)
            self.assertEqual(lookup(resolved, sibling_path), 2)
            self.assertEqual(lookup(resolved, literal_path), 8)
            self.assertEqual(edit.field, ("rows[id=A]", "power"))
            self.assertEqual(edit.operation, 1)
            self.assertIn(edit, changed_origins)
            self.assertFalse(
                any(origin.category == "compose-edit" for origin in sibling_origins)
            )
            self.assertFalse(
                any(origin.category == "compose-edit" for origin in literal_origins)
            )
            self.assertTrue(
                all(
                    Path(origin.source) == (root / "base.toml").resolve()
                    for origin in sibling_origins
                ),
                sibling_origins,
            )
            self.assertTrue(sibling_origins)
            for origin in sibling_origins:
                self.assertEqual(origin.field[-1], "power")
                self.assertIn(origin.field[0], {"rows[0]", "rows[id=0]"})
            self.assertTrue(
                any(origin.field == literal_path for origin in literal_origins),
                literal_origins,
            )

    def test_nested_composition_uses_declaring_owner_for_relative_source(self):
        from plaineda.core.document import load
        from plaineda.core.source_graph import source

        with temporary_directory() as root:
            nested = root / "nested"
            nested.mkdir()
            leaf = (
                'schema="plaineda/symbol-unit/1"\n'
                'id="sense"\n'
                'pins=[{id="return",start=[7,8],hotspot=[3,6]}]\n'
            )
            (nested / "leaf.toml").write_text(leaf, encoding="utf-8")
            (root / "leaf.toml").write_text(leaf.replace("[7,8]", "[1,2]"), encoding="utf-8")
            (nested / "compose.toml").write_text(
                'schema="plaineda/composition/1"\n[[compose]]\nsource="leaf.toml"\n',
                encoding="utf-8",
            )
            owner = root / "outer.toml"
            owner.write_text(
                'schema="plaineda/composition/1"\n[[compose]]\nsource="nested/compose.toml"\n',
                encoding="utf-8",
            )
            graph = SourceGraph()
            raw = load(owner)
            graph.resolve_table(source(raw), owner=owner)
            result = explain(graph, raw, field_path('pins[id="return"].start'), owner)
            self.assertEqual(
                result[0].source,
                str((nested / "leaf.toml").resolve()),
            )
            self.assertEqual(result[0].category, "compose-source")

    def test_default_seed_selector_uses_declaring_leaf_without_value_matching(self):
        with temporary_directory() as root:
            for name in ("seed", "decoy"):
                (root / f"{name}.toml").write_text(
                    'pins=[{number="P.1",rotation=45}]\n', encoding="utf-8"
                )
            owner = root / "owner.toml"
            owner.write_text(
                'blank={ref="seed.toml"}\n'
                'compose=[{source="decoy.toml"},'
                "{default=['pins[number=\"P.1\"].rotation']},"
                "{set={'pins[number=\"P.1\"].rotation'=45}}]\n",
                encoding="utf-8",
            )
            graph = SourceGraph()
            graph.resolve_table(owner)
            result = explain(
                graph, graph.document(owner), field_path('pins[number="P.1"].rotation'), owner
            )
            reset = next(row for row in result if row.category == "default/derived")
            self.assertEqual(reset.source, str(root / "seed.toml"))
            self.assertEqual(reset.operation, 1)
            self.assertEqual(result[-1].source, str(owner))
            self.assertEqual(result[-1].operation, 2)

            (root / "seed.toml").write_text('pins=[{number="P.1"}]\n', encoding="utf-8")
            graph = SourceGraph()
            graph.resolve_table(owner)
            result = explain(
                graph, graph.document(owner), field_path('pins[number="P.1"].rotation'), owner
            )
            reset = next(row for row in result if row.category == "default/derived")
            self.assertEqual(reset.source, "")
            self.assertEqual(reset.operation, 1)
            self.assertEqual(result[-1].category, "compose-edit")

    def test_external_blank_leaf_owner_survives_later_equal_set_and_renumbering(self):
        from plaineda.core.document import load
        from plaineda.core.provenance import composed
        from plaineda.core.source_documents import resolve_document
        from plaineda.core.source_graph import source as relationship

        with temporary_directory() as root:
            leaf = root / "leaf.toml"
            leaf.write_text('schema="test/1"\n[child]\n"quoted.name"=45\n', encoding="utf-8")
            seed = root / "seed.toml"
            seed.write_text('ref="leaf.toml"\n', encoding="utf-8")
            owner = root / "owner.toml"
            path = field_path('child."quoted.name"')
            for relation in ("file", "ref"):
                owner.write_text(
                    f'blank={{{relation}="seed.toml"}}\n'
                    'compose=[{set={child={"quoted.name"=90}}},'
                    "{default=['child.\"quoted.name\"']},"
                    "{set={'child.\"quoted.name\"'=45}}]\n",
                    encoding="utf-8",
                )
                graph = SourceGraph()
                selected = relationship(graph.document(owner))
                result = resolve_document(graph, selected, load(leaf).without("child"), owner=owner)
                events = composed(result.origins, path, owner, selected.operations)
                reset = next(row for row in events if row.operation == 1 and row.field == path)
                self.assertEqual(reset.category, "default/derived")
                self.assertEqual(reset.source, str(leaf))
                self.assertEqual(events[-1].source, str(owner))
                self.assertEqual(events[-1].category, "compose-edit")

    def test_inline_and_model_default_are_distinct_in_symbol(self):
        with temporary_directory() as root:
            source = root / "symbol.toml"
            source.write_text(dumps(blank()), encoding="utf-8")
            for field, category in (("name", "inline"), ("homogeneous", "default/derived")):
                with self.subTest(field=field):
                    status, result = invoke("why", str(source), field)
                    self.assertEqual(status, 0, result)
                    self.assertEqual(result["origins"][0]["category"], category)
                    if category == "default/derived":
                        self.assertNotIn("source", result["origins"][0])

    def test_standalone_page_unit_and_field_not_found(self):
        with temporary_directory() as root:
            for section, document, field in (
                ("unit", blank_unit(), "id"),
                ("page", blank_page(), "name"),
            ):
                source = root / (section + ".toml")
                source.write_text(dumps(document), encoding="utf-8")
                status, result = invoke("why", str(source), field)
                self.assertEqual(status, 0, result)
                self.assertEqual(result["origins"][0]["category"], "inline")
                status, result = invoke("why", str(source), "nonexistent")
                self.assertEqual(status, 1)
                self.assertEqual(result["error"], "FIELD_NOT_FOUND")

    def test_owned_page_and_footprint_section_survive_relocation(self):
        with temporary_directory() as root:
            for relative, field in (
                ("schematic/two-channels", "pages[top].name"),
                ("footprint/contacts-basics", "pins.pins[number=1].padstack"),
            ):
                destination = root / Path(relative).name
                shutil.copytree(ROOT / "docs/examples" / relative, destination)
                manifest = destination / (relative.split("/")[0] + ".toml")
                # Discover the fixture pin key; this test does not prescribe authored IDs.
                if relative.startswith("footprint"):
                    from plaineda.core.document import sequence, table
                    from plaineda.footprint.package import read

                    pin = next(
                        table(row)
                        for row in sequence(read(manifest).section("pins").require("pins"))
                        if table(row).get("kind") == "NUMBERED"
                    )
                    field = f"pins.pins[number={pin.require('number')}].padstack"
                status, result = invoke("why", str(manifest), field)
                self.assertEqual(status, 0, result)
                self.assertEqual(result["origins"][0]["category"], "owned-file")
                self.assertTrue(Path(result["origins"][0]["source"]).is_relative_to(destination))

    def test_composition_sources_edits_and_default_are_explained(self):
        with temporary_directory() as root:
            base = root / "base.toml"
            base.write_text('schema="test/1"\nvalue=1\nuntouched=4\n', encoding="utf-8")
            source = root / "composed.toml"
            source.write_text(
                'schema="plaineda/composition/1"\ncompose=[{source="base.toml"},{set={value=2}}]\n',
                encoding="utf-8",
            )
            graph = SourceGraph()
            graph.resolve_table(source)
            for field, category in (("value", "compose-edit"), ("untouched", "compose-source")):
                result = explain(graph, graph.document(source), field_path(field), source)
                self.assertTrue(any(row.category == category for row in result), result)
                if category == "compose-edit":
                    self.assertTrue(any(row.source == str(source) for row in result))

    def test_explicit_false_and_zero_do_not_become_model_defaults(self):
        with temporary_directory() as root:
            source = root / "symbol.toml"
            source.write_text(dumps(blank().with_field("homogeneous", False)), encoding="utf-8")
            status, result = invoke("why", str(source), "homogeneous")
            self.assertEqual(status, 0, result)
            self.assertIs(result["value"], False)
            self.assertEqual(result["origins"][0]["category"], "inline")

    def test_default_instruction_has_no_fictitious_file_origin(self):
        with temporary_directory() as root:
            source = root / "default.toml"
            source.write_text(
                'schema="plaineda/composition/1"\nblank={value=0}\n'
                'compose=[{set={value=1}},{default=["value"]}]\n',
                encoding="utf-8",
            )
            graph = SourceGraph()
            graph.resolve_table(source)
            result = explain(graph, graph.document(source), ("value",), source)
            self.assertEqual(result[-1].category, "default/derived")
            self.assertEqual(result[-1].source, "")


@pytest.mark.parametrize(
    ("manifest", "category"),
    [
        pytest.param(
            "owned.toml",
            "owned-file",
            id="file",
        ),
        pytest.param(
            "shared.toml",
            "shared-ref",
            id="ref",
        ),
    ],
)
def test_symbol_unit_owner(manifest, category):
    root = ROOT / "tests/fixtures/provenance"
    status, result = invoke("why", str(root / manifest), "units[main].id")
    assert status == 0, result
    assert result["value"] == "main"
    (origin,) = result["origins"]
    assert origin["category"] == category, origin
    assert Path(origin["source"]) == (root / "units/unit.toml").resolve(), origin
    assert origin["field"] == "id", origin
