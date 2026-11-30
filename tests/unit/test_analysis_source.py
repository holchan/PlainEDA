"""Exercise the analysis descriptor through the existing source operations."""

from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from pathlib import Path

from plaineda.analysis.application import SCHEMA
from plaineda.analysis.application import descriptors as analysis_descriptors
from plaineda.application import Context, Registry
from plaineda.board.application import descriptors as board_descriptors
from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import digest, freeze, sequence, table
from plaineda.core.provenance import Provenance
from plaineda.core.resolution import Resolver
from plaineda.core.source_graph import Edge
from plaineda.core.source_reference import ReferenceRequest
from plaineda.core.transactions import bytes_digest
from plaineda.footprint.application import descriptors as footprint_descriptors
from plaineda.schematic.application import descriptors as schematic_descriptors
from plaineda.symbol.application import descriptors as symbol_descriptors

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "analysis" / "rc"


def source_registry() -> Registry:
    return Registry(
        (
            *footprint_descriptors(),
            *symbol_descriptors(),
            *schematic_descriptors(),
            *board_descriptors(),
            *analysis_descriptors(),
        )
    )


def context() -> Context:
    return Context(Resolver(()))


class AnalysisSourceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.application = source_registry()

    def catalog_study(self, root: Path, family: str) -> tuple[Path, Path, Path]:
        fixture, filename, selected = {
            "rc": ("rc", "transient.toml", "nominal"),
            "em": ("em-ports", "study.toml", "launch"),
            "thermal": ("thermal-power-map", "study.toml", "nominal"),
        }[family]
        library = root / "library"
        shutil.copytree(FIXTURE.parent / fixture, library)
        control = library / filename
        original = control.read_text(encoding="utf-8")
        if family == "thermal":
            for destination in (root / "grouped-load", library / "grouped-load"):
                shutil.copytree(FIXTURE.parent / "grouped-load", destination)
            board = library / "board.toml"
            board.write_text(
                board.read_text(encoding="utf-8").replace(
                    "../grouped-load/footprint.toml", "grouped-load/footprint.toml"
                ),
                encoding="utf-8",
            )
            (root / "board.toml").write_text(
                board.read_text(encoding="utf-8").replace("[10, 5]", "[100, 50]"),
                encoding="utf-8",
            )
            (root / "map.toml").write_text(
                (library / "map.toml")
                .read_text(encoding="utf-8")
                .replace("power = 600", "power = 60"),
                encoding="utf-8",
            )
        elif family == "rc":
            (root / "discharge.cir").write_bytes(
                (library / "discharge.cir").read_bytes().replace(b"1k", b"9k")
            )
        else:
            shutil.copytree(library / "geometry", root / "geometry")
            geometry = root / "geometry/launch.toml"
            geometry.write_text(
                geometry.read_text(encoding="utf-8").replace("1200", "2200"),
                encoding="utf-8",
            )

        def section(name: str, text: str) -> str:
            lines = [f"[studies.{name}]"]
            for line in text.splitlines():
                if line.startswith("[["):
                    line = f"[[studies.{name}." + line[2:]
                elif line.startswith("["):
                    line = f"[studies.{name}." + line[1:]
                lines.append(line)
            return "\n".join(lines) + "\n"

        catalog = library / "catalog.toml"
        content = section(selected, original)
        if family == "rc":
            content += section(
                "equilibrium", original.replace("device-initial-conditions", "equilibrium")
            )
        elif family == "thermal":
            content += section("bottom", original.replace('"U1"', '"U10"'))
            content += section("invalid", original.replace('"U1"', '"U99"'))
        catalog.write_text(content, encoding="utf-8")
        entry = root / "entry.toml"
        entry.write_text(
            f'ref = "library/catalog.toml"\nsection = "studies.{selected}"\n',
            encoding="utf-8",
        )
        return entry, catalog, control

    def public_json(self, *arguments: str, status: int = 0) -> dict:
        output = io.StringIO()
        with redirect_stdout(output):
            observed = main([*arguments, "--json"])
        self.assertEqual(observed, status, output.getvalue())
        return json.loads(output.getvalue(), parse_float=Decimal)

    def test_catalog_rc_selection_public_operations_and_deck(self) -> None:
        with tempfile.TemporaryDirectory(prefix="catalog RC ") as temporary:
            entry, catalog, control = self.catalog_study(Path(temporary), "rc")
            self.public_json("validate", "--portable", str(entry))
            inspection = self.public_json("inspect", str(entry))
            self.assertEqual(
                inspection["readiness"]["issues"][0]["location"],
                f"{catalog.resolve()}:studies.nominal.kind",
            )
            self.assertEqual(
                inspection["natural_response"]["time_constant"]["value"], Decimal("1e-6")
            )
            self.assertTrue(self.public_json("diff", str(control), str(entry))["equivalent"])
            selected = self.application.load(entry, context(), portable=True)
            self.assertEqual(
                {row.path for row in selected.snapshot.inputs},
                {entry.resolve(), catalog.resolve(), (catalog.parent / "discharge.cir").resolve()},
            )
            graph = self.public_json("graph", str(entry))
            self.assertEqual(
                {Path(row["path"]) for row in graph["inputs"]},
                {row.path for row in selected.snapshot.inputs},
            )
            decks = [Path(temporary) / f"{name}.cir" for name in ("control", "selected")]
            for source, deck in zip((control, entry), decks, strict=True):
                self.public_json("build", str(source), "--output", str(deck))
            self.assertEqual(decks[0].read_bytes(), decks[1].read_bytes())
            reading = self.public_json("why", str(entry), "natural_response.time_constant.value")
            self.assertEqual(reading["value"], Decimal("1e-6"))
            self.assertIn(
                (str(catalog.resolve()), "studies.nominal.circuit", None),
                [(o.get("source"), o["field"], o.get("line")) for o in reading["origins"]],
            )
            self.assertEqual(
                {(o["line"], o["field"]) for o in reading["origins"] if "line" in o},
                {(2, "Rload.value"), (3, "Cstore.value")},
            )
            for origin in reading["origins"]:
                if "line" in origin:
                    self.assertEqual(
                        origin["source"], str((catalog.parent / "discharge.cir").resolve())
                    )
            self.assertEqual(
                inspection["natural_response"]["voltages"][0]["initial_voltage"]["value"], 1
            )
            entry.write_text(
                entry.read_text(encoding="utf-8").replace("nominal", "equilibrium"),
                encoding="utf-8",
            )
            sibling = self.public_json("inspect", str(entry))["natural_response"]
            self.assertEqual(sibling["voltages"][0]["initial_voltage"]["value"], 0)
            self.assertEqual(sibling["time_constant"]["value"], Decimal("1e-6"))

    def test_catalog_em_selection_lines_and_origins(self) -> None:
        with tempfile.TemporaryDirectory(prefix="catalog EM ") as temporary:
            root = Path(temporary)
            entry, catalog, control = self.catalog_study(root, "em")
            whole = root / "whole.toml"
            whole.write_text('ref = "library/study.toml"\n', encoding="utf-8")
            for source in (entry, whole):
                self.public_json("validate", "--portable", str(source))
                inspection = self.public_json("inspect", str(source))
                self.assertEqual(
                    inspection["ports"][0]["line"], {"from_mm": [0, 0, 0], "to_mm": [0, 0, 1]}
                )
                self.assertTrue(self.public_json("diff", str(control), str(source))["equivalent"])
                self.public_json("graph", str(source))
            selected = self.application.load(entry, context(), portable=True)
            self.assertEqual(
                {row.path for row in selected.snapshot.inputs},
                {
                    entry.resolve(),
                    catalog.resolve(),
                    (catalog.parent / "geometry/launch.toml").resolve(),
                },
            )
            graph = self.public_json("graph", str(entry))
            self.assertEqual(
                {Path(row["path"]) for row in graph["inputs"]},
                {row.path for row in selected.snapshot.inputs},
            )
            reading = self.public_json("why", str(entry), "ports[name=input].line.from_mm")
            origins = {(o.get("source"), o["field"]) for o in reading["origins"]}
            self.assertIn(
                (str(catalog.resolve()), "studies.launch.ports[index=0].reference"), origins
            )
            self.assertNotIn("default/derived", {o["category"] for o in reading["origins"]})
            self.assertIn((str(catalog.resolve()), "studies.launch.geometry.ref"), origins)
            for field in ("min", "max"):
                self.assertIn(
                    (
                        str((catalog.parent / "geometry/launch.toml").resolve()),
                        f'conductors."REF".{field}',
                    ),
                    origins,
                )

    def test_catalog_thermal_direct_forwarded_and_sibling(self) -> None:
        with tempfile.TemporaryDirectory(prefix="catalog thermal ") as temporary:
            root = Path(temporary)
            entry, catalog, control = self.catalog_study(root, "thermal")
            forward = root / "forward.toml"
            forward.write_text('ref = "entry.toml"\n', encoding="utf-8")
            direct = self.application.load(control, context(), portable=True)
            for source in (entry, forward):
                self.public_json("validate", "--portable", str(source))
                self.public_json("inspect", str(source))
                graph = self.public_json("graph", str(source))
                self.assertTrue(self.public_json("diff", str(control), str(source))["equivalent"])
                selected = self.application.load(source, context(), portable=True)
                expected = {row.path for row in direct.snapshot.inputs} - {control.resolve()}
                expected |= {entry.resolve(), catalog.resolve()}
                if source == forward:
                    expected.add(forward.resolve())
                self.assertEqual({row.path for row in selected.snapshot.inputs}, expected)
                self.assertEqual({Path(row["path"]) for row in graph["inputs"]}, expected)
                if source == forward:
                    self.assertIn(
                        {
                            "owner": str(forward.resolve()),
                            "target": str(entry.resolve()),
                            "relationship": "ref",
                        },
                        graph["edges"],
                    )
                reading = self.public_json("why", str(source), "power_map.blocks[name=core].center")
                self.assertEqual(reading["value"], [Decimal("9.5"), Decimal("5.5")])
                origins = {(o.get("source"), o["field"]) for o in reading["origins"]}
                self.assertIn(
                    (str(catalog.resolve()), "studies.nominal.power_map.component"), origins
                )
                self.assertIn(
                    (
                        str((catalog.parent / "board.toml").resolve()),
                        'placement.components[refdes="U1"].at',
                    ),
                    origins,
                )
                for field in ("origin", "size"):
                    self.assertIn(
                        (
                            str((catalog.parent / "map.toml").resolve()),
                            f'blocks[name="core"].{field}',
                        ),
                        origins,
                    )
                density = self.public_json(
                    "why", str(source), "power_map.blocks[name=core].density"
                )
                self.assertEqual(density["value"], Decimal("0.6"))
                self.assertEqual(
                    {o["field"] for o in density["origins"]},
                    {
                        'blocks[name="core"].power',
                        'blocks[name="core"].size',
                        "power_unit",
                        "length_unit",
                    },
                )
            entry.write_text(
                entry.read_text(encoding="utf-8").replace("nominal", "bottom"), encoding="utf-8"
            )
            bottom = self.public_json("why", str(forward), "power_map.blocks[name=core].center")
            self.assertEqual(bottom["value"], [Decimal("19.5"), Decimal("8.5")])
            self.assertEqual(
                self.public_json("why", str(forward), "power_map.blocks[name=core].density")[
                    "value"
                ],
                Decimal("0.6"),
            )
            entry.write_text(
                entry.read_text(encoding="utf-8").replace("bottom", "invalid"), encoding="utf-8"
            )
            for operation in ("validate", "inspect", "graph"):
                diagnostic = self.public_json(operation, str(forward), status=1)
                self.assertEqual(diagnostic["error"], "COMPONENT_NOT_FOUND")
                self.assertEqual(
                    diagnostic["location"],
                    f"{catalog.resolve()}:studies.invalid.power_map.component",
                )
            for arguments in (
                ("diff", str(control), str(forward)),
                ("why", str(forward), "power_map.blocks[name=core].center"),
            ):
                diagnostic = self.public_json(*arguments, status=1)
                self.assertEqual(diagnostic["error"], "COMPONENT_NOT_FOUND")
                self.assertEqual(
                    diagnostic["location"],
                    f"{catalog.resolve()}:studies.invalid.power_map.component",
                )

    def test_catalog_board_kinds_retain_original_entry_for_dispatch(self) -> None:
        with tempfile.TemporaryDirectory(prefix="catalog Board kinds ") as temporary:
            root = Path(temporary)
            shutil.copytree(FIXTURE.parent / "board", root / "board")
            for filename in ("dc-drop.toml", "channel.toml"):
                with self.subTest(study=filename):
                    control = root / "board/studies" / filename
                    authored = control.read_text(encoding="utf-8")
                    selected = (
                        "[studies.selected]\n"
                        + "\n".join(
                            "[[studies.selected." + line[2:]
                            if line.startswith("[[")
                            else "[studies.selected." + line[1:]
                            if line.startswith("[")
                            else line
                            for line in authored.splitlines()
                        )
                        + "\n"
                    )
                    catalog = control.with_name("catalog.toml")
                    catalog.write_text(selected, encoding="utf-8")
                    entry = root / "entry.toml"
                    entry.write_text(
                        'ref = "board/studies/catalog.toml"\nsection = "studies.selected"\n',
                        encoding="utf-8",
                    )
                    self.public_json("validate", "--portable", str(entry))
                    self.public_json("inspect", str(entry))
                    self.assertTrue(
                        self.public_json("diff", str(control), str(entry))["equivalent"]
                    )

    def test_catalog_selected_field_diagnostics_and_dependency_locations(self) -> None:
        cases = (
            ("rc", 'circuit = "discharge.cir"', "", "MISSING_FIELD", "circuit"),
            (
                "rc",
                'initial_state = "device-initial-conditions"',
                'initial_state = "other"',
                "INITIAL_STATE_UNSUPPORTED",
                "initial_state",
            ),
            ("rc", 'stop = "5 us"', "", "MISSING_FIELD", "time.stop"),
            (
                "rc",
                'maximum_step = "10 ns"',
                'maximum_step = "-1 ns"',
                "INTERVAL_NOT_POSITIVE",
                "time.maximum_step",
            ),
            ("em", 'reference = "REF"', "", "MISSING_FIELD", "ports[0].reference"),
            (
                "em",
                'reference = "REF"',
                'reference = "MISSING"',
                "CONDUCTOR_NOT_FOUND",
                "ports[0].reference",
            ),
            (
                "em",
                'reference_impedance = "50 ohm"',
                "",
                "MISSING_FIELD",
                "ports[0].reference_impedance",
            ),
            (
                "em",
                'reference_impedance = "50 ohm"',
                'reference_impedance = "0 ohm"',
                "REFERENCE_IMPEDANCE_NOT_POSITIVE",
                "ports[0].reference_impedance",
            ),
        )
        with tempfile.TemporaryDirectory(prefix="catalog diagnostics ") as temporary:
            for index, (family, before, after, code, field) in enumerate(cases):
                with self.subTest(family=family, field=field, code=code):
                    entry, catalog, _ = self.catalog_study(Path(temporary) / str(index), family)
                    catalog.write_text(
                        catalog.read_text(encoding="utf-8").replace(before, after), encoding="utf-8"
                    )
                    diagnostic = self.public_json("validate", "--portable", str(entry), status=1)
                    self.assertEqual(diagnostic["error"], code)
                    section = "nominal" if family == "rc" else "launch"
                    self.assertEqual(
                        diagnostic["location"], f"{catalog.resolve()}:studies.{section}.{field}"
                    )
            for family in ("rc", "em"):
                entry, catalog, _ = self.catalog_study(Path(temporary) / family, family)
                if family == "rc":
                    dependency = catalog.parent / "discharge.cir"
                    dependency.write_bytes(dependency.read_bytes().replace(b"1k", b"bad"))
                else:
                    dependency = catalog.parent / "geometry/launch.toml"
                    dependency.write_text(
                        dependency.read_text(encoding="utf-8").replace(
                            "max = [10000, 1000, 1200]", ""
                        ),
                        encoding="utf-8",
                    )
                diagnostic = self.public_json("validate", str(entry), status=1)
                self.assertTrue(diagnostic["location"].startswith(str(dependency.resolve()) + ":"))
                self.assertNotIn("studies.", diagnostic["location"])

    def test_catalog_snapshot_guards_only_selected_closure(self) -> None:
        with tempfile.TemporaryDirectory(prefix="catalog snapshot ") as temporary:
            for family in ("rc", "em", "thermal"):
                with self.subTest(family=family):
                    root = Path(temporary) / family
                    entry, catalog, _ = self.catalog_study(root, family)
                    forward = root / "forward.toml"
                    forward.write_text('ref = "entry.toml"\n', encoding="utf-8")
                    selected = self.application.load(forward, context(), portable=True)
                    decoy = (
                        root
                        / {
                            "rc": "discharge.cir",
                            "em": "geometry/launch.toml",
                            "thermal": "map.toml",
                        }[family]
                    )
                    decoy.write_bytes(decoy.read_bytes() + b"\n# unselected edit\n")
                    selected.snapshot.verify()
                    for dependency in (forward, entry, catalog):
                        original = dependency.read_bytes()
                        dependency.write_bytes(original + b"\n# changed\n")
                        with self.assertRaises(PlainEDAError) as changed:
                            selected.snapshot.verify()
                        self.assertEqual(changed.exception.diagnostic.code, "INPUT_CHANGED")
                        self.assertEqual(
                            changed.exception.diagnostic.location, str(dependency.resolve())
                        )
                        dependency.write_bytes(original)

    def validate_json(self, path: Path, *, portable: bool = False) -> tuple[int, dict]:
        output = io.StringIO()
        arguments = ["validate", str(path), "--json"]
        if portable:
            arguments.append("--portable")
        with redirect_stdout(output):
            status = main(arguments)
        return status, json.loads(output.getvalue())

    def port_geometry_chain(self, root: Path) -> tuple[Path, Path, Path]:
        shutil.copytree(FIXTURE.parent / "em-ports", root)
        entry = root / "top.toml"
        intermediate = root / "links/port.toml"
        intermediate.parent.mkdir()
        entry.write_text('ref = "links/port.toml"\n', encoding="utf-8")
        intermediate.write_text('ref = "../geometry/launch.toml"\n', encoding="utf-8")
        return entry, intermediate, root / "geometry/launch.toml"

    def test_forwarded_port_geometry_public_operations_and_origins(self) -> None:
        with tempfile.TemporaryDirectory(prefix="forwarded port geometry ") as temporary:
            entry, intermediate, geometry = self.port_geometry_chain(Path(temporary) / "em")
            for path in (geometry, entry):
                self.assertEqual(self.validate_json(path, portable=True)[0], 0)
            direct = self.application.load(geometry, context(), portable=True)
            forwarded = self.application.load(entry, context(), portable=True)
            self.assertEqual(forwarded.display, direct.display)
            self.assertEqual(forwarded.semantic, direct.semantic)
            self.assertEqual({row.path for row in direct.snapshot.inputs}, {geometry.resolve()})
            self.assertEqual(
                {row.path for row in forwarded.snapshot.inputs},
                {entry.resolve(), intermediate.resolve(), geometry.resolve()},
            )
            for edge in (
                Edge(str(entry.resolve()), str(intermediate.resolve()), "ref"),
                Edge(str(intermediate.resolve()), str(geometry.resolve()), "ref"),
            ):
                self.assertIn(edge, forwarded.snapshot.edges)
                self.assertNotIn(edge, direct.snapshot.edges)
            inspections = []
            for arguments in (
                ["diff", str(geometry), str(entry), "--json"],
                ["inspect", str(geometry), "--json"],
                ["inspect", str(entry), "--json"],
                ["why", str(entry), "conductors.SIG.max", "--json"],
            ):
                output = io.StringIO()
                with redirect_stdout(output):
                    status = main(arguments)
                self.assertEqual(status, 0, output.getvalue())
                if arguments[0] == "inspect":
                    inspections.append(json.loads(output.getvalue(), parse_float=Decimal))
                if arguments[0] == "why":
                    reading = json.loads(output.getvalue(), parse_float=Decimal)
                    self.assertEqual(reading["value"], [10, 1, Decimal("1.2")])
                    self.assertEqual(reading["origins"][-1]["source"], str(geometry.resolve()))
                    self.assertEqual(reading["origins"][-1]["field"], "conductors.SIG.max")
                    self.assertEqual(reading["origins"][-1]["category"], "shared-ref")
            self.assertEqual(len(inspections), 2)
            self.assertEqual(inspections[0], inspections[1])
            self.assertEqual(forwarded.display.require("length_unit"), "mm")

    def test_forwarded_port_geometry_snapshot_and_portability(self) -> None:
        with tempfile.TemporaryDirectory(prefix="forwarded port snapshot ") as temporary:
            entry, intermediate, geometry = self.port_geometry_chain(Path(temporary) / "em")
            direct = self.application.load(geometry, context(), portable=True)
            forwarded = self.application.load(entry, context(), portable=True)
            intermediate.write_text(
                intermediate.read_text(encoding="utf-8") + "# edited\n", encoding="utf-8"
            )
            with self.assertRaises(PlainEDAError) as changed:
                forwarded.snapshot.verify()
            self.assertEqual(changed.exception.diagnostic.code, "INPUT_CHANGED")
            self.assertEqual(changed.exception.diagnostic.location, str(intermediate.resolve()))
            direct.snapshot.verify()
            intermediate.write_text(f'ref = "{geometry.as_posix()}"\n', encoding="utf-8")
            status, diagnostic = self.validate_json(entry, portable=True)
            self.assertEqual(status, 1)
            self.assertEqual(diagnostic["error"], "NONPORTABLE_REFERENCE")

    def test_forwarded_port_geometry_diagnostics_and_authored_face_order(self) -> None:
        with tempfile.TemporaryDirectory(prefix="forwarded port faces ") as temporary:
            entry, _, geometry = self.port_geometry_chain(Path(temporary) / "em")
            original = geometry.read_text(encoding="utf-8")
            geometry.write_text(
                original.replace("max = [10000, 1000, 1200]\n", ""), encoding="utf-8"
            )
            expected = self.validate_json(geometry, portable=True)
            self.assertEqual(expected[0], 1)
            self.assertEqual(expected[1]["error"], "MISSING_FIELD")
            self.assertEqual(expected[1]["location"], f"{geometry.resolve()}:conductors.SIG.max")
            self.assertEqual(self.validate_json(entry, portable=True), expected)
            geometry.write_text(original, encoding="utf-8")
            before = self.application.load(geometry, context(), portable=True)
            first = "  { min = [0, -1000, 0], max = [0, 1000, 1000] },"
            second = "  { min = [10000, -1000, 0], max = [10000, 1000, 1000] },"
            geometry.write_text(
                original.replace(first + "\n" + second, second + "\n" + first), encoding="utf-8"
            )
            direct = self.application.load(geometry, context(), portable=True)
            forwarded = self.application.load(entry, context(), portable=True)
            self.assertEqual(direct.display, forwarded.display)
            self.assertNotEqual(before.display, direct.display)
            self.assertEqual(before.semantic, direct.semantic)
            self.assertEqual(direct.semantic, forwarded.semantic)
            faces = sequence(
                table(table(direct.display.require("sheets")).require("launch")).require("faces")
            )
            self.assertEqual(table(faces[0]).require("min"), (Decimal(10), Decimal(-1), Decimal(0)))

    def test_resolved_schema_dispatch_preserves_dielectric_characterization(self) -> None:
        with tempfile.TemporaryDirectory(prefix="forwarded dielectric ") as temporary:
            root = Path(temporary)
            geometry = FIXTURE.parent / "board/studies/laminate.toml"
            selected = root / "laminate.toml"
            shutil.copyfile(geometry, selected)
            entry = root / "top.toml"
            entry.write_text('ref = "laminate.toml"\n', encoding="utf-8")
            direct = self.application.load(selected, context(), portable=True)
            forwarded = self.application.load(entry, context(), portable=True)
            self.assertEqual(direct.display, forwarded.display)
            self.assertEqual(direct.semantic, forwarded.semantic)
            self.assertEqual(
                direct.document.require("schema"), "plaineda/dielectric-characterization/1"
            )

    def test_board_decoder_diagnostic_survives_dc_and_network_validation(self) -> None:
        fixture = FIXTURE.parent / "board"
        with tempfile.TemporaryDirectory(prefix="analysis board diagnostics ") as temporary:
            root = Path(temporary) / "board"
            shutil.copytree(fixture, root)
            logical = root / "coupon/board.sources/logical.toml"
            original = logical.read_bytes()
            logical.write_bytes(original.replace(b"[[nets]]", b"[[nets]", 1))
            paths = (
                root / "coupon/board.toml",
                root / "studies/dc-drop.toml",
                root / "studies/channel.toml",
            )
            status, expected = self.validate_json(paths[0])
            self.assertEqual(status, 1)
            self.assertEqual(expected["error"], "INVALID_TOML")
            self.assertEqual(expected["location"], str(logical.resolve()))
            self.assertIn("line 3, column 7", expected["message"])
            for path in paths[1:]:
                with self.subTest(path=path):
                    self.assertEqual(self.validate_json(path), (1, expected))
            logical.write_bytes(original)
            for path in paths:
                with self.subTest(restored=path):
                    status, result = self.validate_json(path)
                    self.assertEqual(status, 0, result)

    def test_missing_board_dependency_and_thermal_decoder_keep_board_locations(self) -> None:
        with tempfile.TemporaryDirectory(prefix="analysis missing board input ") as temporary:
            root = Path(temporary)
            shutil.copytree(FIXTURE.parent / "board", root / "board")
            logical = root / "board/coupon/board.sources/logical.toml"
            logical.unlink()
            status, expected = self.validate_json(root / "board/coupon/board.toml")
            self.assertEqual(status, 1)
            self.assertEqual(expected["error"], "SOURCE_NOT_FOUND")
            self.assertEqual(expected["location"], str(logical.resolve()))
            for study in ("dc-drop.toml", "channel.toml"):
                with self.subTest(study=study):
                    self.assertEqual(
                        self.validate_json(root / "board/studies" / study), (1, expected)
                    )

            thermal = root / "thermal-power-map"
            shutil.copytree(FIXTURE.parent / "thermal-power-map", thermal)
            shutil.copytree(FIXTURE.parent / "grouped-load", root / "grouped-load")
            board = thermal / "board.toml"
            original = board.read_bytes()
            board.write_bytes(original.replace(b"[[footprints]]", b"[[footprints]", 1))
            status, expected = self.validate_json(board)
            self.assertEqual(status, 1)
            self.assertEqual(expected["error"], "INVALID_TOML")
            self.assertEqual(expected["location"], str(board.resolve()))
            self.assertEqual(self.validate_json(thermal / "study.toml"), (1, expected))
            board.write_bytes(original)
            for path in (board, thermal / "study.toml"):
                status, result = self.validate_json(path)
                self.assertEqual(status, 0, result)

    def test_invalid_and_nonportable_board_locators_identify_study_field(self) -> None:
        with tempfile.TemporaryDirectory(prefix="analysis board locators ") as temporary:
            root = Path(temporary) / "board"
            shutil.copytree(FIXTURE.parent / "board", root)
            for name in ("dc-drop.toml", "channel.toml"):
                manifest = root / "studies" / name
                original = manifest.read_text(encoding="utf-8")
                for locator, code, remedy in (
                    ("coupon.brd", "BOARD_SOURCE_REQUIRED", "Select a relative board.toml source."),
                    (
                        (root / "coupon/board.toml").as_posix(),
                        "NONPORTABLE_REFERENCE",
                        "relative",
                    ),
                ):
                    with self.subTest(study=name, locator=locator):
                        manifest.write_text(
                            original.replace("../coupon/board.toml", locator), encoding="utf-8"
                        )
                        status, result = self.validate_json(manifest, portable=True)
                        self.assertEqual(status, 1)
                        self.assertEqual(result["error"], code)
                        self.assertEqual(result["location"], f"{manifest.resolve()}:board")
                        self.assertIn(remedy, result["remedy"])
                manifest.write_text(original, encoding="utf-8")
                status, result = self.validate_json(manifest, portable=True)
                self.assertEqual(status, 0, result)
                value = self.application.load(manifest, context(), portable=True)
                self.assertIn(
                    Edge(
                        str(manifest.resolve()), str((root / "coupon/board.toml").resolve()), "ref"
                    ),
                    value.snapshot.edges,
                )

    def test_component_field_origins_identify_each_statement_operand(self) -> None:
        value = self.application.load(FIXTURE / "transient.toml", context(), portable=True)
        cases = (
            ("resistor.name", "Rload", "Rload", "name", 2),
            ("resistor.terminals", ("out", "0"), "Rload", "positive", 2),
            ("resistor.authored_value", "1k", "Rload", "value", 2),
            (
                "resistor.resistance",
                table(freeze({"value": Decimal(1000), "unit": "ohm"})),
                "Rload",
                "value",
                2,
            ),
            ("resistor.resistance.value", Decimal(1000), "Rload", "value", 2),
            ("resistor.resistance.unit", "ohm", "Rload", "value", 2),
            ("capacitor.name", "Cstore", "Cstore", "name", 3),
            ("capacitor.positive", "out", "Cstore", "positive", 3),
            ("capacitor.negative", "0", "Cstore", "negative", 3),
            ("capacitor.authored_capacitance", "1n", "Cstore", "value", 3),
            ("capacitor.capacitance.value", Decimal("1e-9"), "Cstore", "value", 3),
            ("capacitor.capacitance.unit", "F", "Cstore", "value", 3),
            ("capacitor.authored_initial_voltage", "1", "Cstore", "IC", 3),
            ("capacitor.initial_voltage.value", Decimal(1), "Cstore", "IC", 3),
            ("capacitor.initial_voltage.unit", "V", "Cstore", "IC", 3),
        )
        for field, expected, name, operand, line in cases:
            with self.subTest(field=field):
                reading = self.application.read(
                    value, tuple(f"circuit_semantics.{field}".split("."))
                )
                self.assertEqual(reading.value, expected)
                self.assertEqual(reading.origins[0].source, str(value.path))
                self.assertEqual(reading.origins[0].field, ("circuit",))
                self.assertIsNone(reading.origins[0].line)
                self.assertIn(
                    Provenance(
                        "asset",
                        str((FIXTURE / "discharge.cir").resolve()),
                        (name, operand),
                        line=line,
                    ),
                    reading.origins,
                )
                self.assertEqual(len(reading.origins), 3 if field == "resistor.terminals" else 2)
                self.assertNotIn("default/derived", tuple(o.category for o in reading.origins))
        terminals = self.application.read(value, ("circuit_semantics", "resistor", "terminals"))
        self.assertEqual(
            tuple(o.field for o in terminals.origins if o.category == "asset"),
            (("Rload", "positive"), ("Rload", "negative")),
        )
        for component in ("resistor", "capacitor"):
            reading = self.application.read(value, ("circuit_semantics", component))
            self.assertTrue(any(o.line is not None for o in reading.origins))
        for field in ("capacitor.IC.value", "resistor.initial_voltage.value"):
            with self.subTest(field=field), self.assertRaises(PlainEDAError) as missing:
                self.application.read(value, tuple(f"circuit_semantics.{field}".split(".")))
            self.assertEqual(missing.exception.diagnostic.code, "FIELD_NOT_FOUND")

    def test_reordered_relocated_assets_preserve_values_and_update_physical_lines(self) -> None:
        original = self.application.load(FIXTURE / "transient.toml", context(), portable=True)
        with tempfile.TemporaryDirectory(prefix="analysis statement origins ") as temporary:
            for index, ending in enumerate((b"\n", b"\r\n")):
                root = Path(temporary) / str(index)
                shutil.copytree(FIXTURE, root)
                (root / "discharge.cir").write_bytes(
                    ending.join(
                        (
                            b"Capacitor discharge",
                            b"Cstore out 0 1n IC=1",
                            b"* moved resistor",
                            b"Rload out 0 1k",
                            b".END",
                            b"",
                        )
                    )
                )
                moved = self.application.load(root / "transient.toml", context(), portable=True)
                self.assertEqual(digest(original.semantic), digest(moved.semantic))
                self.assertNotEqual(original.snapshot.digest, moved.snapshot.digest)
                for field, expected, name, operand, line in (
                    ("capacitor.initial_voltage.value", Decimal(1), "Cstore", "IC", 2),
                    ("resistor.resistance.value", Decimal(1000), "Rload", "value", 4),
                ):
                    with self.subTest(ending=ending, field=field):
                        reading = self.application.read(
                            moved, tuple(f"circuit_semantics.{field}".split("."))
                        )
                        self.assertEqual(reading.value, expected)
                        self.assertEqual(
                            reading.origins[-1],
                            Provenance(
                                "asset",
                                str((root / "discharge.cir").resolve()),
                                (name, operand),
                                line=line,
                            ),
                        )
                        self.assertEqual(reading.origins[0].source, str(moved.path))

    def test_asset_edit_invalidates_old_read_and_preserves_new_polarity_and_owners(self) -> None:
        with tempfile.TemporaryDirectory(prefix="analysis edited origins ") as temporary:
            root = Path(temporary) / "study"
            shutil.copytree(FIXTURE, root)
            manifest, asset = root / "transient.toml", root / "discharge.cir"
            before = self.application.load(manifest, context(), portable=True)
            asset.write_bytes(
                asset.read_bytes().replace(b"Cstore out 0 1n IC=1", b"Cstore 0 out 1n IC=-2m")
            )
            for field in (
                ("circuit_semantics", "capacitor", "initial_voltage", "value"),
                ("circuit",),
            ):
                with self.subTest(field=field), self.assertRaises(PlainEDAError) as changed:
                    self.application.read(before, field)
                self.assertEqual(changed.exception.diagnostic.code, "INPUT_CHANGED")
                self.assertEqual(Path(changed.exception.diagnostic.location), asset.resolve())
            with self.assertRaises(PlainEDAError) as changed:
                self.application.explain(before, ("circuit_semantics", "capacitor", "positive"))
            self.assertEqual(changed.exception.diagnostic.code, "INPUT_CHANGED")

            fresh = self.application.load(manifest, context(), portable=True)
            for field, expected, operand in (
                ("positive", "0", "positive"),
                ("negative", "out", "negative"),
                ("initial_voltage.value", Decimal("-0.002"), "IC"),
                ("authored_initial_voltage", "-2m", "IC"),
                ("authored_capacitance", "1n", "value"),
            ):
                reading = self.application.read(
                    fresh, ("circuit_semantics", "capacitor", *field.split("."))
                )
                self.assertEqual(reading.value, expected)
                self.assertEqual(
                    reading.origins[-1],
                    Provenance(
                        "asset",
                        str(asset.resolve()),
                        ("Cstore", operand),
                        line=3,
                    ),
                )
            declaration = self.application.read(fresh, ("circuit",))
            self.assertEqual(declaration.value, "discharge.cir")
            self.assertEqual(
                declaration.origins, (Provenance("inline", str(manifest.resolve()), ("circuit",)),)
            )
            self.assertIsNone(declaration.origins[0].document().get("line"))

    def test_documented_rc_commands_report_locations_and_formatted_quantities(self) -> None:
        guide = (ROOT / "docs/modules/ROOT/pages/architecture/command-contract.adoc").read_text(
            encoding="utf-8"
        )
        commands = tuple(
            line
            for line in guide.splitlines()
            if line.startswith("plaineda ") and "docs/examples/analysis/rc/" in line
        )
        self.assertEqual(len(commands), 3)
        for command in commands:
            output = io.StringIO()
            with self.subTest(command=command), redirect_stdout(output):
                status = main(command.split()[1:])
            self.assertEqual(status, 0, output.getvalue())
            if "--json" in command:
                result = json.loads(output.getvalue(), parse_float=Decimal)
                self.assertEqual(result["value"], 1)
                self.assertEqual(result["origins"][0]["field"], "circuit")
                self.assertNotIn("line", result["origins"][0])
                self.assertEqual(result["origins"][-1]["category"], "asset")
                self.assertEqual(result["origins"][-1]["field"], "Cstore.IC")
                self.assertEqual(result["origins"][-1]["line"], 3)
                self.assertTrue(result["origins"][-1]["source"].endswith("discharge.cir"))
            elif " why " in command:
                self.assertIn("resistance.value = 1E+3", output.getvalue())
                self.assertIn("discharge.cir:line 2", output.getvalue())
                self.assertIn("Rload.value", output.getvalue())
            else:
                self.assertIn("Rload = 1E+3 ohm", output.getvalue())
                self.assertIn("Cstore = 1E-9 F", output.getvalue())
                self.assertNotIn("Table(", output.getvalue())
        output = io.StringIO()
        with redirect_stdout(output):
            status = main(
                [
                    "why",
                    "docs/examples/analysis/rc/transient.toml",
                    "circuit_semantics.capacitor.initial_voltage.value",
                ]
            )
        self.assertEqual(status, 0, output.getvalue())
        self.assertIn("discharge.cir:line 3", output.getvalue())
        self.assertIn("Cstore.IC", output.getvalue())

    def test_descriptor_reference_and_blank_are_registered_in_an_isolated_registry(self) -> None:
        descriptor = self.application.descriptor("analysis")
        self.assertEqual(descriptor.sources[0].schema, SCHEMA)
        self.assertEqual(descriptor.domain, "analysis")
        self.assertIsNotNone(descriptor.build)
        self.assertIsNotNone(descriptor.extract)

        reference = self.application.reference(
            "analysis", ReferenceRequest(schema="circuit-transient")
        )
        self.assertEqual(reference.require("format"), "plaineda/source-reference/1")
        self.assertEqual(reference.require("schema"), SCHEMA)
        fields = tuple(table(row).require("name") for row in sequence(reference.require("fields")))
        self.assertEqual(fields, ("schema", "kind", "circuit", "initial_state", "time", "save"))
        blank = self.application.reference("analysis", ReferenceRequest(blank="circuit-transient"))
        self.assertEqual(blank.require("schema"), SCHEMA)
        self.assertEqual(blank.require("kind"), "circuit-transient")
        self.assertEqual(
            tuple(table(blank.require("time")).entries),
            (("maximum_step", "10 ns"), ("output_step", "50 ns"), ("stop", "5 us")),
        )

    def test_offline_inspection_provenance_asset_edge_and_digest(self) -> None:
        value = self.application.load(FIXTURE / "transient.toml", context(), portable=True)
        self.assertEqual(value.source_type, "analysis")
        self.assertEqual(value.document.require("kind"), "circuit-transient")
        inspected = value.display
        time = table(inspected.require("time"))
        self.assertEqual(table(time.require("stop")).require("value"), Decimal("0.000005"))
        self.assertEqual(table(time.require("stop")).require("unit"), "s")
        readiness = table(inspected.require("readiness"))
        self.assertEqual(readiness.require("status"), "blocked")
        issues = tuple(table(row) for row in sequence(readiness.require("issues")))
        self.assertEqual(issues[0].require("code"), "NATIVE_EXECUTION_UNQUALIFIED")
        self.assertTrue(str(issues[0].require("location")))
        self.assertTrue(str(issues[0].require("remedy")))
        circuit = table(inspected.require("circuit_semantics"))
        capacitor = table(circuit.require("capacitor"))
        self.assertEqual(capacitor.require("positive"), "out")
        self.assertEqual(capacitor.require("negative"), "0")
        self.assertEqual(table(capacitor.require("initial_voltage")).require("value"), 1)

        expected_asset = (FIXTURE / "discharge.cir").resolve()
        asset = next(row for row in value.snapshot.inputs if row.path == expected_asset)
        self.assertEqual(asset.digest, bytes_digest(expected_asset.read_bytes()))
        self.assertIn(Edge(str(value.path), str(expected_asset), "asset"), value.snapshot.edges)
        origins = self.application.explain(value, ("time", "maximum_step"))
        self.assertTrue(any(Path(origin.source).resolve() == value.path for origin in origins))

    def test_unrelated_cwd_path_spaces_and_relocation_preserve_semantics(self) -> None:
        with tempfile.TemporaryDirectory(prefix="analysis relocation ") as temporary:
            root = Path(temporary)
            original = root / "study package with spaces"
            moved = root / "relocated package with spaces"
            unrelated = root / "unrelated working directory"
            shutil.copytree(FIXTURE, original)
            shutil.copytree(FIXTURE, moved)
            unrelated.mkdir()
            previous = Path.cwd()
            try:
                os.chdir(unrelated)
                before = self.application.load(
                    original / "transient.toml", context(), portable=True
                )
                after = self.application.load(moved / "transient.toml", context(), portable=True)
            finally:
                os.chdir(previous)
        self.assertEqual(digest(before.semantic), digest(after.semantic))
        self.assertNotEqual(before.snapshot.digest, after.snapshot.digest)

    def test_semantic_diff_uses_parsed_circuit_values_and_ignores_comment_bytes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="analysis semantic ") as temporary:
            root = Path(temporary)
            original = root / "original"
            resistor_edit = root / "resistor edit"
            comment_edit = root / "comment edit"
            shutil.copytree(FIXTURE, original)
            shutil.copytree(FIXTURE, resistor_edit)
            shutil.copytree(FIXTURE, comment_edit)
            resistor_path = resistor_edit / "discharge.cir"
            resistor_path.write_bytes(resistor_path.read_bytes().replace(b"0 1k", b"0 2k"))
            comment_path = comment_edit / "discharge.cir"
            comment_path.write_bytes(comment_path.read_bytes().replace(b".END", b"* note\n.END"))

            base = self.application.load(original / "transient.toml", context(), portable=True)
            changed = self.application.load(
                resistor_edit / "transient.toml", context(), portable=True
            )
            noted = self.application.load(comment_edit / "transient.toml", context(), portable=True)
            base_asset = next(
                row for row in base.snapshot.inputs if row.path.name == "discharge.cir"
            )
            changed_asset = next(
                row for row in changed.snapshot.inputs if row.path.name == "discharge.cir"
            )
            noted_asset = next(
                row for row in noted.snapshot.inputs if row.path.name == "discharge.cir"
            )
            self.assertNotEqual(base_asset.digest, changed_asset.digest)
            self.assertNotEqual(digest(base.semantic), digest(changed.semantic))
            self.assertEqual(digest(base.semantic), digest(noted.semantic))
            self.assertNotEqual(base_asset.digest, noted_asset.digest)
            _, _, changes = self.application.diff(
                original / "transient.toml", resistor_edit / "transient.toml", context()
            )
            self.assertTrue(any(change.path.endswith("resistance.value") for change in changes))
            self.assertEqual(
                self.application.diff(
                    original / "transient.toml", comment_edit / "transient.toml", context()
                )[2],
                (),
            )

    def test_missing_asset_and_portable_absolute_asset_are_located(self) -> None:
        with tempfile.TemporaryDirectory(prefix="analysis invalid source ") as temporary:
            root = Path(temporary)
            shutil.copytree(FIXTURE, root / "missing")
            (root / "missing" / "discharge.cir").unlink()
            with self.assertRaises(PlainEDAError) as missing:
                self.application.load(root / "missing" / "transient.toml", context(), portable=True)
            self.assertEqual(missing.exception.diagnostic.code, "SOURCE_NOT_FOUND")
            self.assertIn("circuit", missing.exception.diagnostic.location)

            shutil.copytree(FIXTURE, root / "absolute")
            manifest = root / "absolute" / "transient.toml"
            source = manifest.read_text(encoding="utf-8")
            manifest.write_text(
                source.replace(
                    'circuit = "discharge.cir"',
                    f'circuit = "{(root / "absolute" / "discharge.cir").as_posix()}"',
                ),
                encoding="utf-8",
            )
            with self.assertRaises(PlainEDAError) as absolute:
                self.application.load(manifest, context(), portable=True)
            self.assertEqual(absolute.exception.diagnostic.code, "NONPORTABLE_REFERENCE")
            self.assertTrue(absolute.exception.diagnostic.location.endswith(":circuit"))

    def test_unknown_nested_fields_and_mismatched_kind_are_rejected_at_the_source(self) -> None:
        with tempfile.TemporaryDirectory(prefix="analysis field checks ") as temporary:
            root = Path(temporary)
            shutil.copytree(FIXTURE, root / "unknown-root")
            manifest = root / "unknown-root" / "transient.toml"
            manifest.write_text(
                manifest.read_text(encoding="utf-8").replace(
                    "[time]", "unexpected = true\n\n[time]", 1
                ),
                encoding="utf-8",
            )
            with self.assertRaises(PlainEDAError) as root_unknown:
                self.application.load(manifest, context(), portable=True)
            self.assertEqual(root_unknown.exception.diagnostic.code, "UNKNOWN_AUTHORED_FIELD")
            self.assertTrue(root_unknown.exception.diagnostic.location.endswith(":unexpected"))

            shutil.copytree(FIXTURE, root / "unknown")
            manifest = root / "unknown" / "transient.toml"
            manifest.write_text(
                manifest.read_text(encoding="utf-8").replace(
                    'output_step = "50 ns"', 'output_step = "50 ns"\nspeling = true'
                ),
                encoding="utf-8",
            )
            with self.assertRaises(PlainEDAError) as unknown:
                self.application.load(manifest, context(), portable=True)
            self.assertEqual(unknown.exception.diagnostic.code, "UNKNOWN_AUTHORED_FIELD")
            self.assertTrue(unknown.exception.diagnostic.location.endswith(":time.speling"))

            shutil.copytree(FIXTURE, root / "kind")
            manifest = root / "kind" / "transient.toml"
            manifest.write_text(
                manifest.read_text(encoding="utf-8").replace(
                    'kind = "circuit-transient"', 'kind = "unsupported-study"'
                ),
                encoding="utf-8",
            )
            with self.assertRaises(PlainEDAError) as wrong_kind:
                self.application.load(manifest, context(), portable=True)
            self.assertEqual(wrong_kind.exception.diagnostic.code, "UNSUPPORTED_ANALYSIS_KIND")
            self.assertTrue(wrong_kind.exception.diagnostic.location.endswith(":kind"))

    def test_parent_asset_and_shared_study_follow_declaring_source(self) -> None:
        with tempfile.TemporaryDirectory(prefix="analysis parent asset ") as temporary:
            root = Path(temporary)
            shutil.copytree(FIXTURE, root / "source")
            assets = root / "circuit data"
            assets.mkdir()
            circuit = assets / "discharge.cir"
            circuit.write_bytes((FIXTURE / "discharge.cir").read_bytes())
            manifest = root / "source/transient.toml"
            manifest.write_text(
                manifest.read_text(encoding="utf-8").replace(
                    '"discharge.cir"', '"../circuit data/discharge.cir"'
                ),
                encoding="utf-8",
            )
            direct = self.application.load(manifest, context(), portable=True)
            self.assertEqual(
                {item.path for item in direct.snapshot.inputs},
                {manifest.resolve(), circuit.resolve()},
            )
            entry = root / "entry.toml"
            entry.write_text('ref = "source/transient.toml"\n', encoding="utf-8")
            shared = self.application.load(entry, context(), portable=True)
            self.assertEqual(shared.semantic, direct.semantic)
            reading = self.application.read(
                shared, ("circuit_semantics", "capacitor", "initial_voltage", "value")
            )
            self.assertEqual(reading.origins[0].source, str(manifest.resolve()))
            self.assertEqual(reading.origins[0].field, ("circuit",))
            self.assertEqual(
                reading.origins[-1],
                Provenance("asset", str(circuit.resolve()), ("Cstore", "IC"), line=3),
            )
            self.assertEqual(
                {item.path for item in shared.snapshot.inputs},
                {entry.resolve(), manifest.resolve(), circuit.resolve()},
            )


if __name__ == "__main__":
    unittest.main()
