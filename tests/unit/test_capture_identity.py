"""Legacy drawing selectors do not become hidden authored semantic identity."""

import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.cli import main
from plaineda.commands.refactor import open_sources
from plaineda.core.document import dumps, load, sequence, table
from plaineda.core.geometry import Point
from plaineda.core.resolution import EMPTY_RESOLVER
from plaineda.native.capture.port import schematic_state, symbol_state
from plaineda.schematic import engine as schematic
from plaineda.schematic.connectivity import compile as compile_connectivity
from plaineda.symbol.engine import load as load_symbol
from plaineda.symbol.engine import write_source
from plaineda.symbol.model import GraphicGroup
from plaineda.symbol.source import source_data
from tests.support import temporary_directory

LEGACY = ROOT / "tests/fixtures/source-compatibility/capture-graphic-id.toml"


class CaptureIdentityTests(unittest.TestCase):
    def test_wire_legacy_ids_are_discarded_and_topology_survives_relocation(self):
        legacy = LEGACY.with_name("capture-wire-id.toml")
        value = schematic.load(legacy).value
        self.assertTrue(all(not hasattr(wire, "id") for wire in value.pages[0].wires))
        expected = compile_connectivity(value)
        self.assertEqual({page for net in expected.nets for page, _ in net.wires}, {"p"})
        self.assertTrue(
            all(selector.startswith("wires[") for net in expected.nets for _, selector in net.wires)
        )
        with temporary_directory() as root:
            first, second = root / "one/schematic.toml", root / "two/schematic.toml"
            schematic.write_source(value, first)
            self.assertNotIn('id = "legacy-wire"', first.read_text(encoding="utf-8"))
            observed = schematic.load(first).value
            self.assertEqual(schematic_state(observed), schematic_state(value))
            self.assertEqual(compile_connectivity(observed), expected)
            schematic.write_source(observed, second)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            self.assertEqual(compile_connectivity(schematic.load(second).value), expected)
        index, _, _ = open_sources(legacy, (), EMPTY_RESOLVER)
        self.assertNotIn("legacy-wire", {key.value for key in index.keys})
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(legacy), "--json"]), 0)
        self.assertNotIn('"legacy-wire"', json.dumps(json.loads(output.getvalue())))

    def test_wire_multiplicity_does_not_require_a_persistent_selector(self):
        from plaineda.schematic.model import Page, Schematic, Wire

        value = Schematic(
            "s",
            "S",
            (
                Page(
                    "p",
                    "Page",
                    wires=(Wire((Point(0, 0), Point(20, 0))), Wire((Point(0, 0), Point(20, 0)))),
                ),
            ),
        )
        with temporary_directory() as root:
            source = schematic.write_source(value, root / "schematic.toml")
            observed = schematic.load(source).value
        self.assertEqual(len(observed.pages[0].wires), 2)
        self.assertEqual(
            compile_connectivity(observed).nets[0].wires, (("p", "wires[0]"), ("p", "wires[1]"))
        )

    def test_wire_legacy_template_copy_retains_original_text(self):
        legacy = LEGACY.with_name("capture-wire-id.toml")
        with temporary_directory() as root:
            target = root / "copy.toml"
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    main(
                        [
                            "schematic",
                            "new",
                            "Copied",
                            "--template",
                            str(legacy),
                            "--output",
                            str(target),
                        ]
                    ),
                    0,
                )
            self.assertIn('id = "legacy-wire"', target.read_text(encoding="utf-8"))
            self.assertFalse(hasattr(schematic.load(target).value.pages[0].wires[0], "id"))

    def test_connection_legacy_selector_is_discarded_without_changing_electrical_interface(self):
        legacy = LEGACY.with_name("capture-connection-id.toml")
        value = schematic.load(legacy).value
        connection = value.pages[0].connections[0]
        self.assertFalse(hasattr(connection, "id"))
        self.assertEqual(
            (connection.name, connection.definition, connection.at), ("IN", "port", Point(100, 100))
        )
        with temporary_directory() as root:
            first, second = root / "one/schematic.toml", root / "two/schematic.toml"
            schematic.write_source(value, first)
            self.assertNotIn('id = "legacy-connection"', first.read_text(encoding="utf-8"))
            observed = schematic.load(first).value
            self.assertEqual(schematic_state(observed), schematic_state(value))
            self.assertEqual(compile_connectivity(observed), compile_connectivity(value))
            schematic.write_source(observed, second)
            self.assertEqual(first.read_bytes(), second.read_bytes())
        index, _, _ = open_sources(legacy, (), EMPTY_RESOLVER)
        self.assertNotIn("legacy-connection", {key.value for key in index.keys})

    def test_connection_missing_definition_has_a_scoped_deterministic_location(self):
        from plaineda.core.diagnostics import PlainEDAError
        from plaineda.schematic.model import validate_definitions

        value = schematic.load(LEGACY.with_name("capture-connection-id.toml")).value
        for _ in range(2):
            with self.assertRaises(PlainEDAError) as raised:
                validate_definitions(value.pages[0], ())
            self.assertEqual(raised.exception.diagnostic.code, "REFERENCE_NOT_FOUND")
            self.assertEqual(raised.exception.diagnostic.location, "p/connections[0]")

    def test_connection_legacy_template_copy_retains_original_text(self):
        legacy = LEGACY.with_name("capture-connection-id.toml")
        with temporary_directory() as root:
            target = root / "copy.toml"
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    main(
                        [
                            "schematic",
                            "new",
                            "Copied",
                            "--template",
                            str(legacy),
                            "--output",
                            str(target),
                        ]
                    ),
                    0,
                )
            self.assertIn(
                'id = "legacy-connection"',
                "\n".join(p.read_text(encoding="utf-8") for p in root.rglob("*.toml")),
            )
            self.assertFalse(hasattr(schematic.load(target).value.pages[0].connections[0], "id"))

    def test_bus_entry_legacy_selector_is_discarded_and_roundtrip_is_stable(self):
        legacy = LEGACY.with_name("capture-bus-entry-id.toml")
        value = schematic.load(legacy).value
        self.assertFalse(hasattr(value.pages[0].bus_entries[0], "id"))
        self.assertEqual(value.pages[0].bus_entries[0].start, Point(490, 100))
        with temporary_directory() as root:
            first, second = root / "one/schematic.toml", root / "two/schematic.toml"
            schematic.write_source(value, first)
            self.assertNotIn('id = "legacy-entry"', first.read_text(encoding="utf-8"))
            observed = schematic.load(first).value
            self.assertEqual(schematic_state(observed), schematic_state(value))
            schematic.write_source(observed, second)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            index, _, _ = open_sources(legacy, (), EMPTY_RESOLVER)
            self.assertNotIn("legacy-entry", {key.value for key in index.keys})

    def test_bus_entry_diagnostic_uses_a_scoped_deterministic_position(self):
        legacy = LEGACY.with_name("capture-bus-entry-id.toml")
        value = schematic.load(legacy).value
        page = value.pages[0]
        wire = page.wires[1]
        from plaineda.core.diagnostics import PlainEDAError
        from plaineda.schematic.model import Alias

        wire = replace(wire, aliases=(*wire.aliases, Alias("D1", Point(500, 200))))
        value = replace(value, pages=(replace(page, wires=(page.wires[0], wire)),))
        for _ in range(2):
            with self.assertRaises(PlainEDAError) as raised:
                compile_connectivity(value)
            self.assertEqual(raised.exception.diagnostic.code, "BUS_MEMBER_AMBIGUOUS")
            self.assertEqual(raised.exception.diagnostic.location, "p/bus_entries[0]")

    def test_bus_entry_legacy_template_copy_retains_original_text(self):
        legacy = LEGACY.with_name("capture-bus-entry-id.toml")
        with temporary_directory() as root:
            target = root / "copy.toml"
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    main(
                        [
                            "schematic",
                            "new",
                            "Copied",
                            "--template",
                            str(legacy),
                            "--output",
                            str(target),
                        ]
                    ),
                    0,
                )
            self.assertIn('id = "legacy-entry"', target.read_text(encoding="utf-8"))
            self.assertFalse(hasattr(schematic.load(target).value.pages[0].bus_entries[0], "id"))

    def test_image_legacy_id_is_discarded_while_asset_bytes_and_placement_remain(self):
        legacy = LEGACY.with_name("capture-image-id.toml")
        value = load_symbol(legacy).value
        image = value.units[0].views[0].images[0]
        self.assertFalse(hasattr(image, "id"))
        self.assertEqual(image.at, Point(10, 20))
        self.assertEqual(image.bounds, (Point(10, 20), Point(30, 40)))
        with temporary_directory() as root:
            first, second = root / "one/symbol.toml", root / "two/symbol.toml"
            write_source(value, first)
            self.assertNotIn('id = "legacy-image"', first.read_text(encoding="utf-8"))
            observed = load_symbol(first)
            self.assertEqual(symbol_state(observed.value), symbol_state(value))
            self.assertEqual(
                observed.value.units[0].views[0].images[0].asset.content, image.asset.content
            )
            write_source(observed.value, second)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            self.assertEqual(symbol_state(load_symbol(second).value), symbol_state(value))

    def test_image_legacy_selector_is_not_a_refactor_key_or_inspect_identity(self):
        legacy = LEGACY.with_name("capture-image-id.toml")
        index, _, _ = open_sources(legacy, (), EMPTY_RESOLVER)
        self.assertNotIn("legacy-image", {key.value for key in index.keys})
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(legacy), "--json"]), 0)
        self.assertNotIn('"legacy-image"', json.dumps(json.loads(output.getvalue())))

    def test_image_legacy_template_copy_keeps_text_and_owns_its_asset(self):
        legacy = LEGACY.with_name("capture-image-id.toml")
        with temporary_directory() as root:
            source = root / "copied.toml"
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    main(
                        [
                            "symbol",
                            "new",
                            "Copied",
                            "--template",
                            str(legacy),
                            "--output",
                            str(source),
                        ]
                    ),
                    0,
                )
            self.assertIn('id = "legacy-image"', source.read_text(encoding="utf-8"))
            resolved = load_symbol(source)
            self.assertNotIn('id = "legacy-image"', dumps(source_data(resolved.value)))
            self.assertTrue(
                all(item.path.is_relative_to(root) for item in resolved.snapshot.inputs)
            )
            self.assertEqual(
                resolved.value.units[0].views[0].images[0].asset.content,
                load_symbol(legacy).value.units[0].views[0].images[0].asset.content,
            )

    def test_label_legacy_id_is_discarded_without_changing_text_presentation(self):
        legacy = LEGACY.with_name("capture-label-id.toml")
        value = load_symbol(legacy).value
        label = value.units[0].views[0].labels[0]
        self.assertFalse(hasattr(label, "id"))
        self.assertEqual(label.content, "Source")
        self.assertEqual(label.at, Point(0, 20))
        with temporary_directory() as root:
            first, second = root / "first.toml", root / "second.toml"
            write_source(value, first)
            self.assertNotIn('id = "legacy-label"', first.read_text(encoding="utf-8"))
            observed = load_symbol(first)
            self.assertEqual(observed.value, value)
            write_source(observed.value, second)
            self.assertEqual(first.read_bytes(), second.read_bytes())

    def test_label_legacy_selector_is_not_a_refactor_key_or_inspect_identity(self):
        legacy = LEGACY.with_name("capture-label-id.toml")
        index, _, _ = open_sources(legacy, (), EMPTY_RESOLVER)
        self.assertNotIn("legacy-label", {key.value for key in index.keys})
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(legacy), "--json"]), 0)
        self.assertNotIn('"legacy-label"', json.dumps(json.loads(output.getvalue())))

    def test_label_legacy_template_copy_retains_original_source_text(self):
        legacy = LEGACY.with_name("capture-label-id.toml")
        with temporary_directory() as root:
            source = root / "copied.toml"
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    main(
                        [
                            "symbol",
                            "new",
                            "Copied",
                            "--template",
                            str(legacy),
                            "--output",
                            str(source),
                        ]
                    ),
                    0,
                )
            self.assertIn('id = "legacy-label"', source.read_text(encoding="utf-8"))
            self.assertNotIn('id = "legacy-label"', dumps(source_data(load_symbol(source).value)))

    def test_legacy_group_id_is_discarded_while_name_frame_and_members_remain(self):
        legacy = LEGACY.with_name("capture-group-id.toml")
        value = load_symbol(legacy).value
        group = value.units[0].views[0].groups[0]
        self.assertFalse(hasattr(group, "id"))
        self.assertEqual(group.name, "Named group")
        self.assertEqual(group.at, Point(10, 20))
        self.assertEqual(len(group.graphics), 1)
        with temporary_directory() as root:
            first, second = root / "first.toml", root / "second.toml"
            write_source(value, first)
            self.assertNotIn('id = "legacy-group"', first.read_text(encoding="utf-8"))
            observed = load_symbol(first)
            self.assertEqual(observed.value, value)
            write_source(observed.value, second)
            self.assertEqual(first.read_bytes(), second.read_bytes())

    def test_group_legacy_selector_is_not_a_refactor_key_or_inspect_identity(self):
        legacy = LEGACY.with_name("capture-group-id.toml")
        index, _, _ = open_sources(legacy, (), EMPTY_RESOLVER)
        self.assertNotIn("legacy-group", {key.value for key in index.keys})
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["inspect", str(legacy), "--json"]), 0)
        self.assertNotIn('"legacy-group"', json.dumps(json.loads(output.getvalue())))
        with temporary_directory() as root:
            other = root / "renamed.toml"
            other.write_text(
                legacy.read_text(encoding="utf-8").replace(
                    'id = "legacy-group"',
                    'id = "other-selector"',
                ),
                encoding="utf-8",
            )
            self.assertEqual(load_symbol(legacy).document, load_symbol(other).document)

    def test_group_legacy_template_text_is_preserved_by_copy(self):
        legacy = LEGACY.with_name("capture-group-id.toml")
        with temporary_directory() as root:
            source = root / "copied.toml"
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    main(
                        [
                            "symbol",
                            "new",
                            "Copied",
                            "--template",
                            str(legacy),
                            "--output",
                            str(source),
                        ]
                    ),
                    0,
                )
            self.assertIn('id = "legacy-group"', source.read_text(encoding="utf-8"))
            self.assertNotIn('id = "legacy-group"', dumps(source_data(load_symbol(source).value)))

    def test_legacy_graphic_id_is_accepted_but_absent_from_model_and_canonical_source(self):
        value = load_symbol(LEGACY).value
        graphic = value.units[0].views[0].graphics[0]
        self.assertFalse(hasattr(graphic, "id"))
        with temporary_directory() as root:
            first, second = root / "first.toml", root / "second.toml"
            write_source(value, first)
            observed = load_symbol(first)
            self.assertEqual(observed.value, value)
            self.assertNotIn("legacy-body", first.read_text(encoding="utf-8"))
            document = table(sequence(load(first).require("units"))[0])
            self.assertIsNone(table(sequence(document.require("graphics"))[0]).get("id"))
            write_source(observed.value, second)
            self.assertEqual(first.read_bytes(), second.read_bytes())

    def test_legacy_graphic_id_does_not_change_semantics_or_inspect_document(self):
        with temporary_directory() as root:
            other = root / "other.toml"
            other.write_text(
                LEGACY.read_text(encoding="utf-8").replace("legacy-body", "different"),
                encoding="utf-8",
            )
            original, renamed = load_symbol(LEGACY), load_symbol(other)
            self.assertEqual(original.value, renamed.value)
            self.assertEqual(original.document, renamed.document)
            self.assertEqual(original.semantic_digest, renamed.semantic_digest)
            for path in (LEGACY, other):
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(main(["inspect", str(path), "--json"]), 0)
                payload = json.loads(output.getvalue())
                self.assertNotIn("legacy-body", json.dumps(payload))
                self.assertNotIn('"different"', json.dumps(payload))

    def test_drawing_multiplicity_survives_without_inventing_keys(self):
        value = load_symbol(LEGACY).value
        unit, view = value.units[0], value.units[0].views[0]
        graphic = view.graphics[0]
        group = GraphicGroup("Named group", Point(0, 0), (graphic, graphic))
        changed = replace(
            value,
            units=(
                replace(
                    unit,
                    views=(
                        replace(
                            view,
                            graphics=(graphic, graphic),
                            groups=(group,),
                        ),
                    ),
                ),
            ),
        )
        with temporary_directory() as root:
            source = root / "symbol.toml"
            write_source(changed, source)
            restored = load_symbol(source).value
            self.assertEqual(restored, changed)
            self.assertEqual(len(restored.units[0].views[0].graphics), 2)
            self.assertEqual(len(restored.units[0].views[0].groups[0].graphics), 2)

    def test_refactor_does_not_advertise_legacy_graphic_selectors(self):
        index, _, _ = open_sources(LEGACY, (), EMPTY_RESOLVER)
        self.assertNotIn("legacy-body", {key.value for key in index.keys})
        self.assertEqual({key.kind for key in index.keys}, {"symbol", "unit"})

    def test_template_clone_preserves_legacy_graphic_id_text(self):
        with temporary_directory() as root:
            source = root / "copied.toml"
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    main(
                        [
                            "symbol",
                            "new",
                            "Copied",
                            "--template",
                            str(LEGACY),
                            "--output",
                            str(source),
                        ]
                    ),
                    0,
                )
            self.assertIn('id = "legacy-body"', source.read_text(encoding="utf-8"))
            self.assertNotIn('id = "legacy-body"', dumps(source_data(load_symbol(source).value)))
