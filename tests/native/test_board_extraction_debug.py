"""Task 145 public-CLI Board normal/debug proof for the Task 138 profile."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tomllib
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from plaineda.board import model as board_model
from plaineda.board import source as board_source
from plaineda.board.comparison import compare as compare_boards
from plaineda.core.geometry import Point
from plaineda.core.values import EntityId
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.skill import Symbol, parse
from tests.fixtures.board_component import component_sources
from tests.fixtures.board_components_regions import (
    two_component_region_board,
    two_component_routed_region_board,
)
from tests.fixtures.board_real_components import (
    real_component_region_board,
    repeated_master_multinet_board,
)
from tests.native.test_board_regions import (
    _region_board,
    _two_region_class_board,
    _two_region_geometry_board,
)

CLI_TIMEOUT = 180

_TASK169_ROUTE_DRC = r"""(defun pedaTask169PathsFor (netName)
  (let ((net (axlDBFindByName 'net netName)) (paths nil) (branch nil) (child nil))
    (unless net (error "TASK169_NET_MISSING"))
    (foreach branch net->branches
      (foreach child branch->children
        (when (and (equal child->objType "path") child->isEtch)
          (setq paths (cons child paths)))))
    (reverse paths)))
(defun pedaTask169PathFacts (netName)
  (let ((paths (pedaTask169PathsFor netName)) (path nil) (segments nil)
        (seg nil) (items nil) (item nil) (markers nil) (rows nil))
    (foreach path paths
      (setq segments nil)
      (setq markers nil)
      (foreach seg path->segments
        (setq segments (cons (list seg->objType seg->startEnd seg->width) segments)))
      (setq items (axlDRCItem t path))
      (foreach item items
        (setq markers
          (cons (list item->name item->source item->type item->actual item->expected item->xy)
                markers)))
      (setq rows
        (cons (list path->isSameWidth (reverse segments)
                    (if items (length items) 0) (reverse markers))
              rows)))
    (list netName (length paths) (reverse rows))))
(setq design (axlDBGetDesign))
(setq mode (axlCNSPhysicalModeGet 'width_min))
(setq globalWidth (axlCNSGetPhysical "GLOBAL_PHYSICAL" "TOP" 'width_min))
(setq regionAWidth (axlCNSGetPhysical "REGION_PHYSICAL_A" "TOP" 'width_min))
(setq regionBWidth (axlCNSGetPhysical "REGION_PHYSICAL_B" "TOP" 'width_min))
(setq drcCount (axlDRCUpdate t))
(axlDBRefreshId design)
(setq paths (pedaTask169PathFacts "NET_A"))
(setq facts (list "task169-route-region-drc/1" mode globalWidth regionAWidth
                  regionBWidth drcCount paths))
(setq out (outfile "task169-route-region-facts.sexp"))
(unless out (error "TASK169_FACTS_CREATE_FAILED"))
(fprintf out "%L\n" facts)
(close out)"""
_TASK169_ROUTE_DRC_SAVE = (
    _TASK169_ROUTE_DRC
    + '\n(unless (axlSaveDesign ?design "refreshed.brd" ?noMru t ?noConfirm t)\n'
    + '  (error "TASK169_SAVE_FAILED"))'
)

_TASK170_ROUTE_DRC = (
    _TASK169_ROUTE_DRC.replace(
        '(setq paths (pedaTask169PathFacts "NET_A"))',
        '(setq paths (pedaTask169PathFacts "NET_A"))\n'
        '(setq netBPaths (pedaTask169PathFacts "NET_B"))',
    )
    .replace(
        '(list "task169-route-region-drc/1" mode globalWidth regionAWidth\n'
        '                  regionBWidth drcCount paths)',
        '(list "task170-route-region-drc/1" mode globalWidth regionAWidth\n'
        '                  regionBWidth drcCount paths netBPaths)',
    )
    .replace(
        'task169-route-region-facts.sexp',
        'task170-route-region-facts.sexp',
    )
)
_TASK171_ROUTE_DRC = (
    _TASK170_ROUTE_DRC.replace('"NET_A"', '"MAIN"')
    .replace('"NET_B"', '"RETURN"')
    .replace('"REGION_PHYSICAL_A"', '"REGION_POWER"')
    .replace('"REGION_PHYSICAL_B"', '"REGION_CONTROL"')
    .replace(
        '(setq netBPaths (pedaTask169PathFacts "RETURN"))',
        '(setq netBPaths (pedaTask169PathFacts "RETURN"))\n'
        '(setq controlPaths (pedaTask169PathFacts "CONTROL"))',
    )
    .replace(
        '(list "task170-route-region-drc/1" mode globalWidth regionAWidth\n'
        '                  regionBWidth drcCount paths netBPaths)',
        '(list "task171-route-region-drc/1" mode globalWidth regionAWidth\n'
        '                  regionBWidth drcCount paths netBPaths controlPaths)',
    )
    .replace("task170-route-region-facts.sexp", "task171-route-region-facts.sexp")
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _stable_sha256(path: Path) -> str:
    before = path.stat()
    digest = _sha256(path)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns, before.st_ino) != (
        after.st_size,
        after.st_mtime_ns,
        after.st_ino,
    ):
        raise AssertionError(f"Native input changed while its digest was read: {path}")
    return digest


def _file_hashes(root: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for directory, names, files in os.walk(root, followlinks=False):
        parent = Path(directory)
        for name in tuple(names):
            candidate = parent / name
            if candidate.is_symlink() or candidate.is_junction():
                raise AssertionError(f"Source package contains a link: {candidate}")
        for name in files:
            candidate = parent / name
            if candidate.is_symlink() or candidate.is_junction():
                raise AssertionError(f"Source package contains a link: {candidate}")
            hashes[candidate.relative_to(root).as_posix()] = _sha256(candidate)
    return hashes


def _native_evidence_json(value: object) -> object:
    """Encode native atoms with explicit types for portable evidence JSON."""
    if isinstance(value, Symbol):
        return {"type": "symbol", "value": value.name}
    if isinstance(value, Decimal):
        return {"type": "decimal", "value": str(value)}
    if isinstance(value, tuple):
        return [_native_evidence_json(item) for item in value]
    if isinstance(value, list):
        return [_native_evidence_json(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _native_evidence_json(item) for key, item in value.items()}
    if value is None or isinstance(value, str | int | float | bool):
        return value
    raise TypeError(f"Unsupported native evidence value: {type(value).__name__}")


class NativeEvidenceSerializationTests(unittest.TestCase):
    def test_native_symbols_and_decimals_keep_explicit_types_in_json(self) -> None:
        encoded = _native_evidence_json((Symbol("on"), Decimal("0.200")))
        self.assertEqual(
            encoded,
            [
                {"type": "symbol", "value": "on"},
                {"type": "decimal", "value": "0.200"},
            ],
        )
        self.assertEqual(json.loads(json.dumps(encoded)), encoded)


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardExtractionDebugTests(unittest.TestCase):
    def setUp(self) -> None:
        configured = os.environ.get("PLAINEDA_NATIVE_TEST_ROOT")
        base = (
            Path(configured) if configured else Path(os.environ["TEMP"]) / "plaineda-native-tests"
        )
        base.mkdir(parents=True, exist_ok=True)
        self.root = base / f"board-debug-{uuid4()}"
        self.root.mkdir()
        self.logs = self.root / "cli-logs"
        self.logs.mkdir()
        self.commands: list[dict[str, object]] = []

    def _run_cli(
        self, name: str, arguments: list[str], *, process_timeout: int | None = None
    ) -> subprocess.CompletedProcess[str]:
        command = [sys.executable, "-m", "plaineda", *arguments]
        environment = os.environ.copy()
        source_paths = [str(ROOT / "src"), str(ROOT)]
        current_pythonpath = environment.get("PYTHONPATH")
        if current_pythonpath:
            source_paths.append(current_pythonpath)
        environment["PYTHONPATH"] = os.pathsep.join(source_paths)
        result = subprocess.run(
            command,
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=process_timeout or CLI_TIMEOUT * 2,
            check=False,
        )
        stdout = result.stdout.encode("utf-8")
        stderr = result.stderr.encode("utf-8")
        stdout_path = self.logs / f"{name}.stdout.txt"
        stderr_path = self.logs / f"{name}.stderr.txt"
        stdout_path.write_bytes(stdout)
        stderr_path.write_bytes(stderr)
        self.commands.append(
            {
                "name": name,
                "argv": command,
                "cwd": str(ROOT),
                "returncode": result.returncode,
                "stdout_sha256": hashlib.sha256(stdout).hexdigest(),
                "stderr_sha256": hashlib.sha256(stderr).hexdigest(),
                "stdout_path": stdout_path.relative_to(self.root).as_posix(),
                "stderr_path": stderr_path.relative_to(self.root).as_posix(),
            }
        )
        return result

    def _assert_cli_ok(
        self, name: str, arguments: list[str], *, process_timeout: int | None = None
    ) -> str:
        result = self._run_cli(name, arguments, process_timeout=process_timeout)
        self.assertEqual(
            result.returncode,
            0,
            f"CLI command failed: {arguments}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}",
        )
        return result.stdout

    def _init_workspace(self, name: str, path: Path) -> None:
        self._assert_cli_ok(f"{name}-workspace-init", ["init", str(path), "--json"])
        self.assertTrue((path / "plaineda.toml").is_file())

    def _save_evidence(self, payload: dict[str, object], *, task: int = 145) -> None:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, check=True, capture_output=True, text=True
        ).stdout.strip()
        evidence = {
            "schema": f"plaineda/task{task}-board-debug-evidence/1",
            "product_head": head,
            "root": str(self.root),
            "commands": self.commands,
            **payload,
        }
        (self.root / f"task{task}-evidence.json").write_text(
            json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

    def test_task170_real_components_routing_regions_and_public_roundtrip(self) -> None:
        case_root = self.root / "task170-real-components-routing-regions"
        authored_root = case_root / "authored"
        authored_root.mkdir(parents=True)
        authored = real_component_region_board(authored_root, routed=True)
        manifest = board_source.write_source(authored, authored_root / "board.toml")
        authored_hashes = _file_hashes(authored_root)

        workspace = case_root / "workspace-build-g1"
        native_g1 = case_root / "native" / "task170-integrated-g1.brd"
        native_g1.parent.mkdir(parents=True)
        self._init_workspace("task170-build-g1", workspace)
        build_payload = json.loads(
            self._assert_cli_ok(
                "task170-build-g1",
                [
                    "build",
                    str(manifest),
                    "--output",
                    str(native_g1),
                    "--workspace",
                    str(workspace),
                    "--timeout",
                    str(CLI_TIMEOUT),
                    "--json",
                ],
            )
        )
        self.assertTrue(native_g1.is_file())
        g1_sha256 = _stable_sha256(native_g1)

        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        g1_observation = port.inspect_native(native_g1, case_root / "g1-independent-reopen")
        self.assertEqual(compare_boards(authored, g1_observation.board), ())
        self.assertEqual(
            {
                component.refdes: (
                    component.footprint,
                    component.at,
                    component.rotation,
                    component.side.value,
                )
                for component in g1_observation.board.placement.components
            },
            {
                "R1": ("R0402", Point(Decimal("20"), Decimal("20")), Decimal("0"), "top"),
                "C1": ("SMC0402", Point(Decimal("30"), Decimal("20")), Decimal("90"), "top"),
            },
        )
        self.assertEqual(
            {item.id.value: item.footprint.units.name for item in g1_observation.board.footprints},
            {"R0402": "mm", "SMC0402": "mm"},
        )
        self.assertEqual(
            {net.name: tuple(sorted(net.pins)) for net in g1_observation.board.logical.nets},
            {"NET_A": ("C1.1", "R1.1"), "NET_B": ("C1.2", "R1.2")},
        )
        self.assertEqual(len(g1_observation.board.routing.routes), 4)
        self.assertEqual(len(g1_observation.board.routing.vias), 2)
        self.assertEqual(len(g1_observation.board.constraints.regions), 2)
        self.assertEqual(
            {item.name: item.rules[0].value for item in g1_observation.board.constraints.csets},
            {"GLOBAL_PHYSICAL": Decimal("0.20"), "REGION_PHYSICAL_A": Decimal("0.40"),
             "REGION_PHYSICAL_B": Decimal("0.20")},
        )
        self.assertEqual(
            {item.refdes: tuple((prop.name, prop.value) for prop in item.properties)
             for item in g1_observation.board.placement.components},
            {"R1": (), "C1": (("PLACEMENT_NOTE", "real source master"),)},
        )

        drc_saved = runtime.run(
            case_root / "native-region-refresh-save",
            _TASK169_ROUTE_DRC_SAVE,
            source=native_g1,
            new_kind="BOARD",
            required=(
                *BASE_FUNCTIONS,
                "axlCNSPhysicalModeGet",
                "axlCNSGetPhysical",
                "axlDBFindByName",
                "axlDBRefreshId",
                "axlDRCUpdate",
                "axlDRCItem",
                "axlSaveDesign",
            ),
        )
        self.assertEqual(drc_saved.errors, ())
        refreshed_g1 = drc_saved.directory / "refreshed.brd"
        self.assertTrue(refreshed_g1.is_file())
        refreshed_sha256 = _stable_sha256(refreshed_g1)

        drc_observation = runtime.run(
            case_root / "native-region-refresh-independent-reopen",
            _TASK170_ROUTE_DRC,
            source=refreshed_g1,
            new_kind="BOARD",
            required=(
                *BASE_FUNCTIONS,
                "axlCNSPhysicalModeGet",
                "axlCNSGetPhysical",
                "axlDBFindByName",
                "axlDBRefreshId",
                "axlDRCUpdate",
                "axlDRCItem",
            ),
        )
        self.assertEqual(drc_observation.errors, ())
        facts = parse(
            (drc_observation.directory / "task170-route-region-facts.sexp").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(facts[0], "task170-route-region-drc/1")
        self.assertEqual(
            facts[1:5],
            (Symbol("on"), Decimal("0.20"), Decimal("0.40"), Decimal("0.20")),
        )
        self.assertEqual(facts[5], 3)
        rows = facts[6][2]
        self.assertEqual(len(rows), 3)
        keyed = {}
        for row in rows:
            segment_rows = row[1]
            endpoints = frozenset(
                (Decimal(str(point[0])), Decimal(str(point[1])))
                for point in (segment_rows[0][1][0], segment_rows[-1][1][-1])
            )
            keyed[endpoints] = row
        inside = frozenset({(Decimal("19.5"), Decimal("20")), (Decimal("18.5"), Decimal("20"))})
        outside = frozenset({(Decimal("30"), Decimal("20")), (Decimal("25"), Decimal("16"))})
        bridge = frozenset({(Decimal("18.5"), Decimal("20")), (Decimal("25"), Decimal("16"))})
        self.assertEqual(set(keyed), {inside, outside, bridge})
        self.assertEqual(len(keyed[inside][3]), 1)
        self.assertIsNone(keyed[outside][3])
        self.assertEqual(len(keyed[bridge][3]), 2)
        self.assertTrue(all(marker[1] == "REGION_PHYSICAL_A" for marker in keyed[inside][3]))
        self.assertTrue(all(marker[1] == "REGION_PHYSICAL_A" for marker in keyed[bridge][3]))
        net_b_paths = facts[7]
        self.assertEqual(net_b_paths[:2], ("NET_B", 1))
        self.assertEqual(len(net_b_paths[2]), 1)
        net_b_row = net_b_paths[2][0]
        net_b_endpoints = frozenset(
            (Decimal(str(point[0])), Decimal(str(point[1])))
            for point in (net_b_row[1][0][1][0], net_b_row[1][-1][1][-1])
        )
        self.assertEqual(
            net_b_endpoints,
            frozenset({(Decimal("20.5"), Decimal("20")), (Decimal("30"), Decimal("21.0668"))}),
        )
        self.assertEqual(net_b_row[2], 0)
        self.assertIsNone(net_b_row[3])
        self.assertEqual(_stable_sha256(native_g1), g1_sha256)

        outputs: dict[str, Path] = {}
        payloads: dict[str, dict[str, object]] = {}
        reports: dict[str, dict[str, object]] = {}
        for mode in ("normal", "debug"):
            out = case_root / f"source-{mode}"
            mode_workspace = case_root / f"workspace-{mode}"
            self._init_workspace(f"task170-{mode}", mode_workspace)
            payload = json.loads(
                self._assert_cli_ok(
                    f"task170-extract-{mode}",
                    [
                        "extract",
                        str(refreshed_g1),
                        "--mode",
                        mode,
                        "--output",
                        str(out),
                        "--workspace",
                        str(mode_workspace),
                        "--timeout",
                        str(CLI_TIMEOUT),
                        "--json",
                    ],
                    process_timeout=CLI_TIMEOUT * 3 if mode == "debug" else None,
                )
            )
            report_path = Path(str(payload["report_path"]))
            report = tomllib.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["operation_status"], "COMPLETED")
            self.assertTrue(report["canonical_source_published"])
            self.assertTrue(report["input_unchanged"])
            self.assertEqual(report["input_digest_before"], report["input_digest_after"])
            extracted = board_source.load(out / "board.toml").value
            self.assertEqual(compare_boards(authored, extracted), ())
            outputs[mode] = out
            payloads[mode] = payload
            reports[mode] = report
            if mode == "debug":
                stages = {row["name"]: row for row in report["stages"]}
                for name in (
                    "generation_1_source_write",
                    "generation_1_materialize",
                    "generation_1_reopen",
                    "generation_1_semantic_compare",
                    "generation_2_source_generation",
                    "generation_2_materialize",
                    "generation_2_reopen",
                    "generation_2_semantic_compare",
                ):
                    self.assertEqual(stages[name]["status"], "PASS", name)

        normal = board_source.load(outputs["normal"] / "board.toml").value
        debug = board_source.load(outputs["debug"] / "board.toml").value
        self.assertEqual(board_source.data(normal), board_source.data(debug))
        normal_hashes = _file_hashes(outputs["normal"])
        debug_hashes = _file_hashes(outputs["debug"])
        self.assertEqual(normal_hashes, debug_hashes)

        debug_report = reports["debug"]
        generation_2 = Path(debug_report["generation_2_native_path"])
        self.assertTrue(generation_2.is_file())
        generation_2_observation = port.inspect_native(
            generation_2, case_root / "generation-2-independent-reopen"
        )
        self.assertEqual(compare_boards(authored, generation_2_observation.board), ())
        wrong_net = replace(
            authored,
            logical=replace(
                authored.logical,
                nets=(
                    replace(authored.logical.nets[0], pins=("R1.1", "C1.2")),
                    replace(authored.logical.nets[1], pins=("R1.2", "C1.1")),
                ),
            ),
        )
        self.assertTrue(compare_boards(authored, wrong_net))
        broken_routes = replace(
            authored,
            routing=replace(
                authored.routing,
                routes=(
                    replace(authored.routing.routes[0], net="NET_B"),
                    *authored.routing.routes[1:],
                ),
            ),
        )
        self.assertTrue(compare_boards(authored, broken_routes))
        self.assertEqual(_stable_sha256(refreshed_g1), refreshed_sha256)
        self.assertEqual(_file_hashes(authored_root), authored_hashes)
        source_bytes = b"\n".join(
            path.read_bytes() for path in authored_root.rglob("*.toml") if path.is_file()
        )
        self.assertNotIn(b"PLAINEDA_ENTITY_ID", source_bytes)
        self.assertNotIn(b"PLAINEDA_STATE_V1", source_bytes)

        self._save_evidence(
            {
                "task": "Task170-integrated-real-components-routing-regions",
                "cadence": "Allegro 25.1 S010",
                "authored_manifest": str(manifest),
                "authored_source_hashes": authored_hashes,
                "g1": {
                    "path": str(native_g1),
                    "sha256_before_after": [g1_sha256, _stable_sha256(native_g1)],
                    "independent_reopen_semantic_compare": "PASS",
                    "components": {
                        "R1": {"master": "R0402", "source_units": "mm", "rotation": "0"},
                        "C1": {"master": "SMC0402", "source_units": "mil", "rotation": "90"},
                    },
                    "nets": {net.name: list(net.pins) for net in g1_observation.board.logical.nets},
                    "routes": 4,
                    "vias": 2,
                    "regions": 2,
                    "region_width_min_drc_after_refresh": _native_evidence_json(facts),
                },
                "refreshed_g1": {"path": str(refreshed_g1), "sha256": refreshed_sha256},
                "public_extraction": {
                    mode: {
                        "report": str(payloads[mode]["report_path"]),
                        "report_sha256": _sha256(Path(str(payloads[mode]["report_path"]))),
                        "source_hashes": _file_hashes(outputs[mode]),
                        "input_unchanged": reports[mode]["input_unchanged"],
                    }
                    for mode in ("normal", "debug")
                },
                "normal_debug_source_equal": True,
                "debug_g1_g2_independent_reopen": "PASS",
                "adversarial_wrong_net_and_wrong_route_detected": "PASS",
                "authored_source_unchanged": True,
                "private_identity_transport_in_source": "ABSENT",
                "build_result": build_payload,
            },
            task=170,
        )

    def test_public_cli_board_normal_debug_sources_match_and_repeat(self) -> None:
        case_root = self.root / "int1-004-board-normal-debug"
        authored_root = case_root / "authored"
        authored_root.mkdir(parents=True)
        authored_manifest = board_source.write_source(_region_board(), authored_root / "board.toml")
        authored_hashes = _file_hashes(authored_root)
        build_workspace = case_root / "workspace-build"
        native = case_root / "native" / "task138-region-board.brd"
        native.parent.mkdir(parents=True)
        self._init_workspace("int1-004-build", build_workspace)
        self._assert_cli_ok(
            "int1-004-build-task138-board",
            [
                "build",
                str(authored_manifest),
                "--output",
                str(native),
                "--workspace",
                str(build_workspace),
                "--timeout",
                str(CLI_TIMEOUT),
                "--json",
            ],
        )
        self.assertTrue(native.is_file())
        original_native_sha256 = _stable_sha256(native)
        self.assertEqual(_file_hashes(authored_root), authored_hashes)

        workspaces: dict[str, Path] = {}
        outputs: dict[str, Path] = {}
        cli_results: dict[str, dict[str, object]] = {}
        reports: dict[str, dict[str, object]] = {}
        original_native_content_digest: str | None = None
        for mode in ("normal", "debug"):
            for repetition in (1, 2):
                key = f"{mode}-{repetition}"
                workspace = case_root / f"workspace-{key}"
                output = case_root / f"source-{key}"
                self._init_workspace(f"int1-004-{key}", workspace)
                command = [
                    "extract",
                    str(native),
                    "--mode",
                    mode,
                    "--output",
                    str(output),
                    "--workspace",
                    str(workspace),
                    "--timeout",
                    str(CLI_TIMEOUT),
                    "--json",
                ]
                payload = json.loads(self._assert_cli_ok(f"int1-004-extract-{key}", command))
                self.assertTrue((output / "board.toml").is_file())
                report_path = Path(str(payload["report_path"]))
                self.assertTrue(report_path.is_file())
                report = tomllib.loads(report_path.read_text(encoding="utf-8"))
                self.assertEqual(report["mode"], mode)
                self.assertEqual(report["operation_status"], "COMPLETED")
                self.assertTrue(report["canonical_source_published"])
                self.assertTrue(report["input_unchanged"])
                if original_native_content_digest is None:
                    original_native_content_digest = report["input_digest_before"]
                self.assertEqual(report["input_digest_before"], original_native_content_digest)
                self.assertEqual(report["input_digest_after"], original_native_content_digest)
                if mode == "normal":
                    stages = {row["name"]: row for row in report["stages"]}
                    self.assertEqual(stages["generation_1_materialize"]["status"], "NOT_RUN")
                    self.assertEqual(
                        stages["generation_1_materialize"]["reason"],
                        "normal_mode_skips_debug_proof",
                    )
                else:
                    stages = {row["name"]: row for row in report["stages"]}
                    for stage in (
                        "generation_1_source_write",
                        "generation_1_materialize",
                        "generation_1_reopen",
                        "generation_1_semantic_compare",
                        "generation_2_source_generation",
                        "generation_2_materialize",
                        "generation_2_reopen",
                        "generation_2_semantic_compare",
                    ):
                        with self.subTest(repetition=repetition, stage=stage):
                            self.assertEqual(stages[stage]["status"], "PASS")
                    proof = Path(report["proof_directory"])
                    for generation in (1, 2):
                        native = Path(report[f"generation_{generation}_native_path"])
                        materialization = (
                            proof / f"generation-{generation}" / "materialize"
                        ).resolve()
                        with self.subTest(
                            repetition=repetition, artifact=f"generation-{generation}-native"
                        ):
                            self.assertTrue(native.is_file(), native)
                            self.assertTrue(native.is_relative_to(materialization), native)
                    for relative in (
                        "generation-1-source/board.toml",
                        "generation-1/reopen/independent/observation.sexp",
                        "generation-2-source/board.toml",
                        "generation-2/reopen/independent/observation.sexp",
                    ):
                        with self.subTest(repetition=repetition, artifact=relative):
                            self.assertTrue((proof / relative).is_file(), relative)
                    report["proof_file_hashes"] = _file_hashes(proof)
                workspaces[key] = workspace
                outputs[key] = output
                cli_results[key] = payload
                reports[key] = report

        final_native_sha256 = _stable_sha256(native)
        self.assertEqual(final_native_sha256, original_native_sha256)
        source_hashes = {key: _file_hashes(output) for key, output in outputs.items()}
        self.assertEqual(source_hashes["normal-1"], source_hashes["normal-2"])
        self.assertEqual(source_hashes["debug-1"], source_hashes["debug-2"])
        for key in ("normal-1", "normal-2"):
            self.assertEqual(source_hashes[key], source_hashes["debug-1"])

        comparisons: dict[str, dict[str, object]] = {}
        for name, first, second in (
            ("normal-debug-first", "normal-1", "debug-1"),
            ("normal-debug-repeat", "normal-2", "debug-2"),
            ("normal-repeat", "normal-1", "normal-2"),
            ("debug-repeat", "debug-1", "debug-2"),
        ):
            comparison = json.loads(
                self._assert_cli_ok(
                    f"int1-004-diff-{name}",
                    [
                        "diff",
                        str(outputs[first] / "board.toml"),
                        str(outputs[second] / "board.toml"),
                        "--json",
                    ],
                )
            )
            self.assertTrue(comparison["equivalent"], comparison)
            comparisons[name] = comparison

        base = board_source.load(outputs["normal-1"] / "board.toml").value
        selected_cset = base.constraints.csets[0]
        changed_cset = replace(
            selected_cset,
            rules=tuple(
                replace(rule, value=Decimal("0.25")) if rule.name == "width_min" else rule
                for rule in selected_cset.rules
            ),
        )
        mutated_board = replace(
            base,
            constraints=replace(base.constraints, csets=(changed_cset,)),
        )
        mutation_root = case_root / "intentional-semantic-mutation"
        mutation_root.mkdir()
        mutated_manifest = board_source.write_source(mutated_board, mutation_root / "board.toml")
        mutation_result = self._run_cli(
            "int1-004-diff-intentional-mutation",
            [
                "diff",
                str(outputs["normal-1"] / "board.toml"),
                str(mutated_manifest),
                "--json",
            ],
        )
        self.assertEqual(
            mutation_result.returncode, 2, mutation_result.stdout + mutation_result.stderr
        )
        mutation_comparison = json.loads(mutation_result.stdout)
        self.assertFalse(mutation_comparison["equivalent"], mutation_comparison)

        self._save_evidence(
            {
                "criterion": "INT1-004",
                "profile": (
                    "Allegro 25.1 S010; Task138 rectangular Region / Region-Class Physical slice"
                ),
                "native_input": str(native),
                "native_input_sha256_before_after": [
                    original_native_sha256,
                    final_native_sha256,
                ],
                "authored_source_hashes": authored_hashes,
                "workspaces": {key: str(path) for key, path in workspaces.items()},
                "outputs": {key: str(path) for key, path in outputs.items()},
                "output_source_hashes": source_hashes,
                "operation_reports": {
                    key: {
                        "path": str(cli_results[key]["report_path"]),
                        "sha256": _sha256(Path(str(cli_results[key]["report_path"]))),
                        "operation_status": reports[key]["operation_status"],
                        "mode": reports[key]["mode"],
                        "stages": reports[key]["stages"],
                        "proof_file_hashes": reports[key].get("proof_file_hashes", {}),
                    }
                    for key in cli_results
                },
                "semantic_comparisons": comparisons,
                "intentional_mutation": {
                    "changed_fact": "Region Physical width_min from 0.20 to 0.25 mm",
                    "exit_code": mutation_result.returncode,
                    "comparison": mutation_comparison,
                },
                "artifact_tier": "not applicable to Board; no retention tier selected",
                "original_unchanged_between_runs": True,
            }
        )

    def test_task168_two_region_profiles_pass_public_normal_and_debug_roundtrips(self) -> None:
        profiles = (
            ("two-region-geometry", _two_region_geometry_board()),
            ("two-region-physical-relations", _two_region_class_board()),
        )
        evidence_profiles: dict[str, dict[str, object]] = {}
        for profile_name, authored in profiles:
            case_root = self.root / profile_name
            authored_root = case_root / "authored"
            authored_root.mkdir(parents=True)
            authored_manifest = board_source.write_source(authored, authored_root / "board.toml")
            authored_hashes = _file_hashes(authored_root)
            workspace_build = case_root / "workspace-build"
            native = case_root / "native" / f"{profile_name}.brd"
            native.parent.mkdir(parents=True)
            self._init_workspace(f"{profile_name}-build", workspace_build)
            self._assert_cli_ok(
                f"{profile_name}-build",
                [
                    "build",
                    str(authored_manifest),
                    "--output",
                    str(native),
                    "--workspace",
                    str(workspace_build),
                    "--timeout",
                    str(CLI_TIMEOUT),
                    "--json",
                ],
            )
            self.assertTrue(native.is_file())
            native_sha256 = _stable_sha256(native)

            outputs: dict[str, Path] = {}
            cli_payloads: dict[str, dict[str, object]] = {}
            reports: dict[str, dict[str, object]] = {}
            for mode in ("normal", "debug"):
                workspace = case_root / f"workspace-{mode}"
                output = case_root / f"source-{mode}"
                self._init_workspace(f"{profile_name}-{mode}", workspace)
                payload = json.loads(
                    self._assert_cli_ok(
                        f"{profile_name}-{mode}",
                        [
                            "extract",
                            str(native),
                            "--mode",
                            mode,
                            "--output",
                            str(output),
                            "--workspace",
                            str(workspace),
                            "--timeout",
                            str(CLI_TIMEOUT),
                            "--json",
                        ],
                    )
                )
                report_path = Path(str(payload["report_path"]))
                report = tomllib.loads(report_path.read_text(encoding="utf-8"))
                self.assertEqual(report["mode"], mode)
                self.assertEqual(report["operation_status"], "COMPLETED")
                self.assertTrue(report["canonical_source_published"])
                self.assertTrue(report["input_unchanged"])
                self.assertTrue((output / "board.toml").is_file())
                extracted = board_source.load(output / "board.toml").value
                self.assertEqual(board_source.data(extracted), board_source.data(authored))
                outputs[mode] = output
                cli_payloads[mode] = payload
                reports[mode] = report

                if mode == "debug":
                    stages = {row["name"]: row for row in report["stages"]}
                    for stage_name in (
                        "generation_1_source_write",
                        "generation_1_materialize",
                        "generation_1_reopen",
                        "generation_1_semantic_compare",
                        "generation_2_source_generation",
                        "generation_2_materialize",
                        "generation_2_reopen",
                        "generation_2_semantic_compare",
                    ):
                        self.assertEqual(stages[stage_name]["status"], "PASS", stage_name)
                    proof = Path(report["proof_directory"])
                    for relative in (
                        "generation-1-source/board.toml",
                        "generation-1/reopen/independent/observation.sexp",
                        "generation-2-source/board.toml",
                        "generation-2/reopen/independent/observation.sexp",
                    ):
                        self.assertTrue((proof / relative).is_file(), relative)

            comparison = json.loads(
                self._assert_cli_ok(
                    f"{profile_name}-normal-debug-diff",
                    [
                        "diff",
                        str(outputs["normal"] / "board.toml"),
                        str(outputs["debug"] / "board.toml"),
                        "--json",
                    ],
                )
            )
            self.assertTrue(comparison["equivalent"], comparison)

            base = board_source.load(outputs["normal"] / "board.toml").value
            if profile_name == "two-region-geometry":
                altered_region = replace(
                    base.constraints.regions[1],
                    boundary=replace(
                        base.constraints.regions[1].boundary,
                        segments=tuple(
                            replace(
                                segment,
                                start=replace(
                                    segment.start,
                                    x=segment.start.x + Decimal("10"),
                                ),
                                end=replace(
                                    segment.end,
                                    x=segment.end.x + Decimal("10"),
                                ),
                            )
                            for segment in (base.constraints.regions[1].boundary.segments)
                        ),
                    ),
                )
                altered = replace(
                    base,
                    constraints=replace(
                        base.constraints,
                        regions=(base.constraints.regions[0], altered_region),
                    ),
                )
                changed_fact = "REGION_B boundary geometry"
            else:
                altered_region = replace(
                    base.constraints.regions[1],
                    class_rules=(
                        replace(
                            base.constraints.regions[1].class_rules[0],
                            class_name="POWER_A",
                            cset="REGION_PHYSICAL_A",
                        ),
                    ),
                )
                altered = replace(
                    base,
                    constraints=replace(
                        base.constraints,
                        regions=(base.constraints.regions[0], altered_region),
                    ),
                )
                changed_fact = "REGION_B Region-Class owner/cset"
            mutation_root = case_root / "intentional-mutation"
            mutation_root.mkdir()
            mutation_manifest = board_source.write_source(altered, mutation_root / "board.toml")
            mutation_result = self._run_cli(
                f"{profile_name}-intentional-mutation",
                [
                    "diff",
                    str(outputs["normal"] / "board.toml"),
                    str(mutation_manifest),
                    "--json",
                ],
            )
            self.assertEqual(
                mutation_result.returncode,
                2,
                mutation_result.stdout + mutation_result.stderr,
            )
            mutation_comparison = json.loads(mutation_result.stdout)
            self.assertFalse(mutation_comparison["equivalent"], mutation_comparison)
            self.assertEqual(_file_hashes(authored_root), authored_hashes)
            self.assertEqual(_stable_sha256(native), native_sha256)

            evidence_profiles[profile_name] = {
                "native_input": str(native),
                "native_input_sha256_before_after": [native_sha256, _stable_sha256(native)],
                "authored_source_hashes": authored_hashes,
                "outputs": {key: str(value) for key, value in outputs.items()},
                "output_source_hashes": {
                    key: _file_hashes(value) for key, value in outputs.items()
                },
                "reports": {
                    key: {
                        "path": str(cli_payloads[key]["report_path"]),
                        "sha256": _sha256(Path(str(cli_payloads[key]["report_path"]))),
                        "stages": reports[key]["stages"],
                    }
                    for key in reports
                },
                "normal_debug_comparison": comparison,
                "intentional_mutation": {
                    "changed_fact": changed_fact,
                    "exit_code": mutation_result.returncode,
                    "comparison": mutation_comparison,
                },
            }

        self._save_evidence(
            {
                "task": "Task168",
                "profiles": evidence_profiles,
                "cadence": "Allegro 25.1 S010",
                "scope": [
                    (
                        "Two disjoint axis-aligned rectangular Region owners on "
                        "CONSTRAINT REGION/OUTER_LAYERS."
                    ),
                    (
                        "Two distinct Physical Region-Class relations, one per Region, "
                        "directly populated NetClasses and Physical Csets."
                    ),
                ],
            },
            task=168,
        )

    def test_task169_two_component_region_profile_passes_public_normal_debug_and_g2(self) -> None:
        case_root = self.root / "task169-two-component-region-integration"
        authored_root = case_root / "authored"
        authored_root.mkdir(parents=True)
        authored = two_component_region_board(authored_root)
        manifest = board_source.write_source(authored, authored_root / "board.toml")
        authored_hashes = _file_hashes(authored_root)

        build_workspace = case_root / "workspace-build"
        native = case_root / "native" / "task169-integrated-board.brd"
        native.parent.mkdir(parents=True)
        self._init_workspace("task169-build", build_workspace)
        self._assert_cli_ok(
            "task169-build-integrated-board",
            [
                "build",
                str(manifest),
                "--output",
                str(native),
                "--workspace",
                str(build_workspace),
                "--timeout",
                str(CLI_TIMEOUT),
                "--json",
            ],
        )
        native_sha256 = _stable_sha256(native)

        outputs: dict[str, Path] = {}
        payloads: dict[str, dict[str, object]] = {}
        reports: dict[str, dict[str, object]] = {}
        for mode in ("normal", "debug"):
            workspace = case_root / f"workspace-{mode}"
            output = case_root / f"source-{mode}"
            self._init_workspace(f"task169-{mode}", workspace)
            payload = json.loads(
                self._assert_cli_ok(
                    f"task169-extract-{mode}",
                    [
                        "extract",
                        str(native),
                        "--mode",
                        mode,
                        "--output",
                        str(output),
                        "--workspace",
                        str(workspace),
                        "--timeout",
                        str(CLI_TIMEOUT),
                        "--json",
                    ],
                )
            )
            report_path = Path(str(payload["report_path"]))
            report = tomllib.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["mode"], mode)
            self.assertEqual(report["operation_status"], "COMPLETED")
            self.assertTrue(report["canonical_source_published"])
            self.assertTrue(report["input_unchanged"])
            extracted = board_source.load(output / "board.toml").value
            self.assertEqual(compare_boards(authored, extracted), ())
            outputs[mode] = output
            payloads[mode] = payload
            reports[mode] = report
            if mode == "debug":
                stages = {row["name"]: row for row in report["stages"]}
                for stage_name in (
                    "generation_1_source_write",
                    "generation_1_materialize",
                    "generation_1_reopen",
                    "generation_1_semantic_compare",
                    "generation_2_source_generation",
                    "generation_2_materialize",
                    "generation_2_reopen",
                    "generation_2_semantic_compare",
                ):
                    self.assertEqual(stages[stage_name]["status"], "PASS", stage_name)
                proof = Path(report["proof_directory"])
                for relative in (
                    "generation-1-source/board.toml",
                    "generation-1/reopen/independent/observation.sexp",
                    "generation-2-source/board.toml",
                    "generation-2/reopen/independent/observation.sexp",
                ):
                    self.assertTrue((proof / relative).is_file(), relative)

        normal_source = board_source.load(outputs["normal"] / "board.toml").value
        debug_source = board_source.load(outputs["debug"] / "board.toml").value
        self.assertEqual(board_source.data(normal_source), board_source.data(debug_source))
        self.assertEqual(_file_hashes(outputs["normal"]), _file_hashes(outputs["debug"]))

        independent = AllegroBoardPort(Runtime.discover(timeout=180)).inspect_native(
            native, case_root / "independent-native-observation"
        )
        self.assertEqual(compare_boards(authored, independent.board), ())
        self.assertCountEqual(
            [component.refdes for component in independent.board.placement.components],
            ["R1", "R2"],
        )
        self.assertEqual(
            {net.name: (net.pins, net.classes.physical) for net in independent.board.logical.nets},
            {
                "NET_A": (("R1.1", "R2.1"), "POWER_A"),
                "NET_B": (("R1.2", "R2.2"), "POWER_B"),
            },
        )
        self.assertEqual(len(independent.board.constraints.regions), 2)
        self.assertEqual(
            {
                region.name: tuple(
                    (rule.domain.value, rule.class_name, rule.cset)
                    for rule in region.class_rules
                )
                for region in independent.board.constraints.regions
            },
            {
                "REGION_A": (("physical", "POWER_A", "REGION_PHYSICAL_A"),),
                "REGION_B": (("physical", "POWER_B", "REGION_PHYSICAL_B"),),
            },
        )
        self.assertEqual(_stable_sha256(native), native_sha256)
        self.assertEqual(_file_hashes(authored_root), authored_hashes)

        self._save_evidence(
            {
                "task": "Task169-package-A",
                "profile": (
                    "Allegro 25.1 S010; two local components, pin membership, "
                    "two Region-Class owners"
                ),
                "native_input": str(native),
                "native_input_sha256_before_after": [native_sha256, _stable_sha256(native)],
                "authored_source_hashes": authored_hashes,
                "outputs": {key: str(value) for key, value in outputs.items()},
                "output_source_hashes": {
                    key: _file_hashes(value) for key, value in outputs.items()
                },
                "operation_reports": {
                    key: {
                        "path": str(payloads[key]["report_path"]),
                        "sha256": _sha256(Path(str(payloads[key]["report_path"]))),
                        "mode": reports[key]["mode"],
                        "stages": reports[key]["stages"],
                    }
                    for key in payloads
                },
                "independent_native_observation": {
                    "component_refdes": [
                        component.refdes for component in independent.board.placement.components
                    ],
                    "net_pin_memberships": {
                        net.name: list(net.pins) for net in independent.board.logical.nets
                    },
                    "region_class_owners": {
                        region.name: [
                            [rule.domain.value, rule.class_name, rule.cset]
                            for rule in region.class_rules
                        ]
                        for region in independent.board.constraints.regions
                    },
                },
                "normal_debug_semantically_equal": True,
                "debug_generation_1_and_2_reopen": "PASS",
            },
            task=169,
        )

    def test_task179_two_occurrence_local_padstack_recipes_pass_public_debug(self) -> None:
        case_root = self.root / "task179-two-occurrence-local-padstack-debug"
        authored_root = case_root / "authored"
        authored_root.mkdir(parents=True)
        authored = two_component_routed_region_board(authored_root)
        base_recipe = component_sources().padstacks[0]

        def local_recipe(name: str, width: Decimal, height: Decimal):
            return replace(
                base_recipe,
                id=EntityId(name),
                name=name,
                pads=tuple(
                    replace(pad, shape="CIRCLE", width=width, height=height)
                    for pad in base_recipe.pads
                ),
            )

        recipe_a = local_recipe("DEBUG_LOCAL_PAD_A", Decimal("0.9"), Decimal("0.9"))
        recipe_b = local_recipe("DEBUG_LOCAL_PAD_B", Decimal("0.8"), Decimal("0.8"))
        overrides = {"R1": recipe_a.name, "R2": recipe_b.name}
        authored = replace(
            authored,
            padstacks=(*authored.padstacks, recipe_a, recipe_b),
            placement=replace(
                authored.placement,
                components=tuple(
                    replace(
                        component,
                        pin_overrides=(
                            board_model.PinOverride("2", padstack=overrides[component.refdes]),
                        ),
                    )
                    for component in authored.placement.components
                ),
            ),
        )
        manifest = board_source.write_source(authored, authored_root / "board.toml")
        authored_hashes = _file_hashes(authored_root)

        build_workspace = case_root / "workspace-build"
        self._init_workspace("task179-two-local-padstacks-build", build_workspace)
        native = case_root / "native" / "two-local-padstack-board.brd"
        native.parent.mkdir(parents=True)
        self._assert_cli_ok(
            "task179-two-local-padstacks-build",
            [
                "build",
                str(manifest),
                "--output",
                str(native),
                "--workspace",
                str(build_workspace),
                "--timeout",
                str(CLI_TIMEOUT),
                "--json",
            ],
        )
        native_sha256 = _stable_sha256(native)

        output = case_root / "source-debug"
        workspace = case_root / "workspace-debug"
        self._init_workspace("task179-two-local-padstacks-debug", workspace)
        payload = json.loads(
            self._assert_cli_ok(
                "task179-two-local-padstacks-extract-debug",
                [
                    "extract",
                    str(native),
                    "--mode",
                    "debug",
                    "--output",
                    str(output),
                    "--workspace",
                    str(workspace),
                    "--timeout",
                    str(CLI_TIMEOUT),
                    "--json",
                ],
                process_timeout=CLI_TIMEOUT * 5,
            )
        )
        report_path = Path(str(payload["report_path"]))
        report = tomllib.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["mode"], "debug")
        self.assertEqual(report["operation_status"], "COMPLETED")
        self.assertTrue(report["canonical_source_published"])
        self.assertTrue(report["input_unchanged"])
        self.assertEqual(report["input_digest_before"], report["input_digest_after"])
        extracted = board_source.load(output / "board.toml").value
        self.assertEqual(compare_boards(authored, extracted), ())
        self.assertEqual(
            {
                component.refdes: component.pin_overrides[0].padstack
                for component in extracted.placement.components
            },
            overrides,
        )
        stages = {row["name"]: row for row in report["stages"]}
        for stage_name in (
            "debug_profile_preflight",
            "generation_1_materialize",
            "generation_1_reopen",
            "generation_1_semantic_compare",
            "generation_2_materialize",
            "generation_2_reopen",
            "generation_2_semantic_compare",
            "canonical_source_publication",
        ):
            self.assertEqual(stages[stage_name]["status"], "PASS", stage_name)
        for key in ("generation_1_native_path", "generation_2_native_path"):
            self.assertTrue(Path(report[key]).is_file())
        self.assertEqual(_stable_sha256(native), native_sha256)
        self.assertEqual(_file_hashes(authored_root), authored_hashes)

        self._save_evidence(
            {
                "task": "Task179-two-occurrence-local-padstack-public-debug",
                "profile": (
                    "Allegro 25.1 S010; two placed TOP components, each with one Board-owned "
                    "circular TOP SMD pin padstack recipe; recipes differ by occurrence; routed "
                    "two-Region Physical Board; public debug G1/reopen/extract/G2"
                ),
                "product_head": subprocess.run(
                    ["git", "rev-parse", "HEAD"],
                    cwd=ROOT,
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout.strip(),
                "native_input": str(native),
                "native_input_sha256_before_after": [native_sha256, _stable_sha256(native)],
                "authored_source_hashes": authored_hashes,
                "output_source_hashes": _file_hashes(output),
                "operation_report": {
                    "path": str(report_path),
                    "sha256": _sha256(report_path),
                    "stages": report["stages"],
                },
                "occurrence_padstack_bindings": overrides,
                "debug_generation_1_and_2_reopen": "PASS",
                "normal_extraction_native_evidence": (
                    "Existing Task179 local-pin-padstack G1/reopen/extract/G2 proof remains "
                    "separate."
                ),
            },
            task=179,
        )

    def test_task171_repeated_master_multinet_second_topology(self) -> None:
        case_root = self.root / "task171-repeated-master-multinet"
        authored_root = case_root / "authored"
        authored_root.mkdir(parents=True)
        authored = repeated_master_multinet_board(authored_root)
        manifest = board_source.write_source(authored, authored_root / "board.toml")
        authored_hashes = _file_hashes(authored_root)
        source_bytes = b"\n".join(
            path.read_bytes() for path in authored_root.rglob("*.toml") if path.is_file()
        )
        self.assertNotIn(b"PLAINEDA_ENTITY_ID", source_bytes)
        self.assertNotIn(b"PLAINEDA_STATE_V1", source_bytes)

        workspace_g1 = case_root / "workspace-g1"
        native_g1 = case_root / "native" / "task171-second-topology-g1.brd"
        native_g1.parent.mkdir(parents=True)
        self._init_workspace("task171-build-g1", workspace_g1)
        g1_build = json.loads(
            self._assert_cli_ok(
                "task171-build-g1",
                [
                    "build",
                    str(manifest),
                    "--output",
                    str(native_g1),
                    "--workspace",
                    str(workspace_g1),
                    "--timeout",
                    str(CLI_TIMEOUT),
                    "--json",
                ],
            )
        )
        self.assertTrue(native_g1.is_file())
        g1_sha256 = _stable_sha256(native_g1)

        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)
        g1_reopen = port.inspect_native(native_g1, case_root / "g1-independent-reopen")
        self.assertEqual(compare_boards(authored, g1_reopen.board), ())
        expected_components = {
            item.refdes: (item.footprint, item.at, item.rotation, item.side.value)
            for item in authored.placement.components
        }
        observed_components = {
            item.refdes: (item.footprint, item.at, item.rotation, item.side.value)
            for item in g1_reopen.board.placement.components
        }
        self.assertEqual(observed_components, expected_components)
        expected_nets = {item.name: tuple(sorted(item.pins)) for item in authored.logical.nets}
        observed_nets = {
            item.name: tuple(sorted(item.pins)) for item in g1_reopen.board.logical.nets
        }
        self.assertEqual(observed_nets, expected_nets)
        self.assertEqual(
            {name: len(pins) for name, pins in observed_nets.items()},
            {"MAIN": 2, "RETURN": 3, "CONTROL": 3},
        )
        self.assertEqual(
            {route.layer for route in g1_reopen.board.routing.routes}, {"TOP", "BOTTOM"}
        )
        self.assertEqual(len(g1_reopen.board.routing.vias), 3)
        self.assertEqual(len(g1_reopen.board.constraints.regions), 2)
        self.assertEqual(
            {item.name: item.rules[0].value for item in g1_reopen.board.constraints.csets},
            {
                "GLOBAL_PHYSICAL": Decimal("0.20"),
                "REGION_POWER": Decimal("0.40"),
                "REGION_CONTROL": Decimal("0.35"),
            },
        )

        drc_result = runtime.run(
            case_root / "independent-drc-refresh",
            _TASK171_ROUTE_DRC,
            source=native_g1,
            new_kind="BOARD",
            required=(
                *BASE_FUNCTIONS,
                "axlCNSPhysicalModeGet",
                "axlCNSGetPhysical",
                "axlDBFindByName",
                "axlDBRefreshId",
                "axlDRCUpdate",
                "axlDRCItem",
            ),
        )
        self.assertEqual(drc_result.errors, ())
        drc_facts = parse(
            (drc_result.directory / "task171-route-region-facts.sexp").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(drc_facts[0], "task171-route-region-drc/1")
        self.assertEqual(
            drc_facts[1:5],
            (Symbol("on"), Decimal("0.20"), Decimal("0.40"), Decimal("0.35")),
        )
        self.assertGreater(drc_facts[5], 0)
        self.assertEqual([row[0] for row in drc_facts[6:9]], ["MAIN", "RETURN", "CONTROL"])
        self.assertTrue(all(row[1] > 0 for row in drc_facts[6:9]))

        g2_source = case_root / "source-only-g2"
        g2_source.mkdir()
        g2_manifest = board_source.write_source(g1_reopen.board, g2_source / "board.toml")
        g2_source_hashes = _file_hashes(g2_source)
        native_g2 = case_root / "native" / "task171-source-only-g2.brd"
        workspace_g2 = case_root / "workspace-g2"
        self._init_workspace("task171-build-g2", workspace_g2)
        g2_build = json.loads(
            self._assert_cli_ok(
                "task171-build-source-only-g2",
                [
                    "build",
                    str(g2_manifest),
                    "--output",
                    str(native_g2),
                    "--workspace",
                    str(workspace_g2),
                    "--timeout",
                    str(CLI_TIMEOUT),
                    "--json",
                ],
            )
        )
        self.assertTrue(native_g2.is_file())
        g2_sha256 = _stable_sha256(native_g2)
        g2_reopen = port.inspect_native(native_g2, case_root / "g2-independent-reopen")
        self.assertEqual(compare_boards(authored, g2_reopen.board), ())

        normal_output = case_root / "source-normal"
        normal_workspace = case_root / "workspace-normal"
        self._init_workspace("task171-normal", normal_workspace)
        normal_payload = json.loads(
            self._assert_cli_ok(
                "task171-extract-normal",
                [
                    "extract",
                    str(native_g1),
                    "--mode",
                    "normal",
                    "--output",
                    str(normal_output),
                    "--workspace",
                    str(normal_workspace),
                    "--timeout",
                    str(CLI_TIMEOUT),
                    "--json",
                ],
            )
        )
        normal_report_path = Path(str(normal_payload["report_path"]))
        normal_report = tomllib.loads(normal_report_path.read_text(encoding="utf-8"))
        self.assertEqual(normal_report["operation_status"], "COMPLETED")
        self.assertTrue(normal_report["canonical_source_published"])
        self.assertTrue(normal_report["input_unchanged"])
        self.assertEqual(
            normal_report["input_digest_before"], normal_report["input_digest_after"]
        )
        normal = board_source.load(normal_output / "board.toml").value
        self.assertEqual(compare_boards(authored, normal), ())

        debug_output = case_root / "source-debug"
        debug_workspace = case_root / "workspace-debug"
        self._init_workspace("task172-debug-task171-topology", debug_workspace)
        debug_payload = json.loads(
            self._assert_cli_ok(
                "task172-extract-debug-task171-topology",
                [
                    "extract",
                    str(native_g1),
                    "--mode",
                    "debug",
                    "--output",
                    str(debug_output),
                    "--workspace",
                    str(debug_workspace),
                    "--timeout",
                    str(CLI_TIMEOUT),
                    "--json",
                ],
                process_timeout=CLI_TIMEOUT * 5,
            )
        )
        debug_report_path = Path(str(debug_payload["report_path"]))
        debug_report = tomllib.loads(debug_report_path.read_text(encoding="utf-8"))
        self.assertEqual(debug_report["operation_status"], "COMPLETED")
        self.assertEqual(debug_report["mode"], "debug")
        self.assertTrue(debug_report["canonical_source_published"])
        self.assertTrue(debug_report["input_unchanged"])
        self.assertEqual(
            debug_report["input_digest_before"], debug_report["input_digest_after"]
        )
        debug_source = board_source.load(debug_output / "board.toml").value
        self.assertEqual(compare_boards(authored, debug_source), ())
        self.assertEqual(board_source.data(normal), board_source.data(debug_source))
        debug_source_hashes = _file_hashes(debug_output)
        self.assertEqual(normal_source_hashes := _file_hashes(normal_output), debug_source_hashes)

        debug_stages = {row["name"]: row for row in debug_report["stages"]}
        for stage_name in (
            "debug_profile_preflight",
            "canonical_source_serialization",
            "canonical_source_validation",
            "generation_1_source_write",
            "generation_1_materialize",
            "generation_1_reopen",
            "generation_1_semantic_compare",
            "generation_2_source_generation",
            "generation_2_materialize",
            "generation_2_reopen",
            "generation_2_semantic_compare",
            "input_integrity",
            "canonical_source_publication",
        ):
            self.assertEqual(debug_stages[stage_name]["status"], "PASS", stage_name)

        debug_g1 = Path(debug_report["generation_1_native_path"])
        debug_g2 = Path(debug_report["generation_2_native_path"])
        self.assertTrue(debug_g1.is_file())
        self.assertTrue(debug_g2.is_file())
        debug_g1_reopen = port.inspect_native(debug_g1, case_root / "debug-g1-independent-reopen")
        debug_g2_reopen = port.inspect_native(debug_g2, case_root / "debug-g2-independent-reopen")
        self.assertEqual(compare_boards(authored, debug_g1_reopen.board), ())
        self.assertEqual(compare_boards(authored, debug_g2_reopen.board), ())

        def canonical_drc_facts(facts):
            self.assertEqual(facts[0], "task171-route-region-drc/1")
            net_rows = []
            for net_name, route_count, path_rows in facts[6:]:
                normalized_paths = []
                for same_width, segments, item_count, markers in path_rows:
                    normalized_markers = tuple(sorted(markers or (), key=repr))
                    normalized_paths.append(
                        (same_width, tuple(segments), item_count, normalized_markers)
                    )
                net_rows.append(
                    (net_name, route_count, tuple(sorted(normalized_paths, key=repr)))
                )
            return (
                facts[0],
                facts[1],
                facts[2],
                facts[3],
                facts[4],
                facts[5],
                tuple(sorted(net_rows, key=lambda item: item[0])),
            )

        def observe_drc(native_path: Path, label: str):
            result = runtime.run(
                case_root / f"task172-drc-{label}",
                _TASK171_ROUTE_DRC,
                source=native_path,
                new_kind="BOARD",
                required=(
                    *BASE_FUNCTIONS,
                    "axlCNSPhysicalModeGet",
                    "axlCNSGetPhysical",
                    "axlDBFindByName",
                    "axlDBRefreshId",
                    "axlDRCUpdate",
                    "axlDRCItem",
                ),
            )
            self.assertEqual(result.errors, ())
            facts = parse(
                (result.directory / "task171-route-region-facts.sexp").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(
                canonical_drc_facts(facts),
                canonical_drc_facts(drc_facts),
                f"DRC facts differ for {label}",
            )
            return {
                "path": str(result.directory / "task171-route-region-facts.sexp"),
                "sha256": _sha256(result.directory / "task171-route-region-facts.sexp"),
                "same_semantic_multiset_as_input_g1": True,
            }

        debug_g1_drc = observe_drc(debug_g1, "debug-g1")
        debug_g2_drc = observe_drc(debug_g2, "debug-g2")

        self.assertEqual(_stable_sha256(native_g1), g1_sha256)
        self.assertEqual(_stable_sha256(native_g2), g2_sha256)
        self.assertEqual(_file_hashes(authored_root), authored_hashes)
        self.assertEqual(_file_hashes(g2_source), g2_source_hashes)

        normal_source_hashes = _file_hashes(normal_output)
        normal_report_sha256 = _sha256(normal_report_path)
        debug_report_sha256 = _sha256(debug_report_path)

        self._save_evidence(
            {
                "task": "Task172-public-debug-Task171-second-topology-regression",
                "cadence": "Allegro 25.1 S010",
                "authored_manifest": str(manifest),
                "authored_source_hashes": authored_hashes,
                "topology": {
                    "components": {
                        refdes: {
                            "footprint": facts[0],
                            "at": [str(facts[1].x), str(facts[1].y)],
                            "rotation": str(facts[2]),
                            "side": facts[3],
                        }
                        for refdes, facts in expected_components.items()
                    },
                    "nets": expected_nets,
                    "route_layers": sorted({route.layer for route in authored.routing.routes}),
                    "vias": len(authored.routing.vias),
                    "regions": [item.name for item in authored.constraints.regions],
                },
                "g1": {
                    "path": str(native_g1),
                    "sha256": g1_sha256,
                    "independent_reopen_semantic_compare": "PASS",
                    "observed_components": {
                        refdes: {
                            "footprint": facts[0],
                            "at": [str(facts[1].x), str(facts[1].y)],
                            "rotation": str(facts[2]),
                            "side": facts[3],
                        }
                        for refdes, facts in observed_components.items()
                    },
                    "observed_nets": observed_nets,
                    "observed_vias": len(g1_reopen.board.routing.vias),
                },
                "refreshed_drc_facts": _native_evidence_json(drc_facts),
                "public_debug_drc_comparison": {
                    "input_g1": _native_evidence_json(drc_facts),
                    "debug_generation_1": debug_g1_drc,
                    "debug_generation_2": debug_g2_drc,
                    "comparison": "semantic_multisets_equal_after_native_refresh",
                    "nine_facts_are_markers": False,
                },
                "source_only_g2": {
                    "manifest": str(g2_manifest),
                    "source_hashes": g2_source_hashes,
                    "path": str(native_g2),
                    "sha256": g2_sha256,
                    "independent_reopen_semantic_compare": "PASS",
                },
                "public_extraction": {
                    "normal": {
                        "report_path": str(normal_report_path),
                        "report_sha256": normal_report_sha256,
                        "source_hashes": normal_source_hashes,
                        "stages": normal_report["stages"],
                        "semantic_match_to_authored_source": True,
                    },
                    "debug": {
                        "report_path": str(debug_report_path),
                        "report_sha256": debug_report_sha256,
                        "source_hashes": debug_source_hashes,
                        "stages": debug_report["stages"],
                        "canonical_source_published": True,
                        "input_unchanged": debug_report["input_unchanged"],
                        "semantic_match_to_authored_source": True,
                        "generation_1_reopen": "PASS",
                        "generation_2_reopen": "PASS",
                    },
                },
                "native_inputs_unchanged": True,
                "private_identity_transport_in_source": "ABSENT",
                "g1_build": g1_build,
                "g2_build": g2_build,
            },
            task=172,
        )

    def test_task169_package_b_rebuilds_connected_routing_under_region_override(self) -> None:
        case_root = self.root / "task169-region-override-routing-integration"
        authored_root = case_root / "authored"
        authored_root.mkdir(parents=True)
        authored = two_component_routed_region_board(authored_root)
        manifest = board_source.write_source(authored, authored_root / "board.toml")
        authored_hashes = _file_hashes(authored_root)

        build_workspace = case_root / "workspace-build"
        initial_native = case_root / "native" / "task169-routed-board-initial.brd"
        initial_native.parent.mkdir(parents=True)
        self._init_workspace("task169-package-b-build", build_workspace)
        self._assert_cli_ok(
            "task169-package-b-build-board",
            [
                "build",
                str(manifest),
                "--output",
                str(initial_native),
                "--workspace",
                str(build_workspace),
                "--timeout",
                str(CLI_TIMEOUT),
                "--json",
            ],
        )
        initial_sha256 = _stable_sha256(initial_native)

        drc_root = case_root / "native-drc-refresh"
        drc_result = Runtime.discover(timeout=180).run(
            drc_root,
            _TASK169_ROUTE_DRC_SAVE,
            source=initial_native,
            new_kind="BOARD",
            required=(
                *BASE_FUNCTIONS,
                "axlCNSPhysicalModeGet",
                "axlCNSGetPhysical",
                "axlDBFindByName",
                "axlDBRefreshId",
                "axlDRCUpdate",
                "axlDRCItem",
                "axlSaveDesign",
            ),
        )
        self.assertEqual(drc_result.errors, ())
        refreshed_native = drc_result.directory / "refreshed.brd"
        self.assertTrue(refreshed_native.is_file())

        def check_drc_facts(path: Path, run_name: str) -> tuple:
            runtime = Runtime.discover(timeout=180)
            result = runtime.run(
                case_root / run_name,
                _TASK169_ROUTE_DRC,
                source=path,
                new_kind="BOARD",
                required=(
                    *BASE_FUNCTIONS,
                    "axlCNSPhysicalModeGet",
                    "axlCNSGetPhysical",
                    "axlDBFindByName",
                    "axlDBRefreshId",
                    "axlDRCUpdate",
                    "axlDRCItem",
                ),
            )
            self.assertEqual(result.errors, (), run_name)
            facts = parse(
                (result.directory / "task169-route-region-facts.sexp").read_text(
                    encoding="utf-8"
                )
            )
            self.assertIsInstance(facts, tuple)
            self.assertEqual(facts[0], "task169-route-region-drc/1")
            self.assertEqual(facts[5], 3)
            self.assertEqual(
                facts[1:5],
                (Symbol("on"), Decimal("0.2"), Decimal("0.4"), Decimal("0.2")),
            )
            routes = facts[6]
            self.assertEqual(routes[:2], ("NET_A", 3))
            route_rows = routes[2]
            self.assertEqual(len(route_rows), 3)
            keyed: dict[frozenset[tuple[Decimal, Decimal]], tuple] = {}
            for row in route_rows:
                self.assertTrue(row[1])
                self.assertTrue(all(segment[0] == "line" for segment in row[1]))
                start = row[1][0][1][0]
                end = row[1][-1][1][-1]
                points = frozenset(
                    (Decimal(str(point[0])), Decimal(str(point[1]))) for point in (start, end)
                )
                keyed[points] = row
            inside = frozenset(
                {(Decimal("19.5"), Decimal("20")), (Decimal("18.5"), Decimal("20"))}
            )
            outside = frozenset(
                {(Decimal("25"), Decimal("16")), (Decimal("29.5"), Decimal("25"))}
            )
            bridge = frozenset(
                {(Decimal("18.5"), Decimal("20")), (Decimal("25"), Decimal("16"))}
            )
            self.assertEqual(set(keyed), {inside, outside, bridge})
            inside_markers = keyed[inside][3]
            outside_markers = keyed[outside][3]
            bridge_markers = keyed[bridge][3]
            self.assertEqual(len(keyed[inside][1]), 1)
            self.assertEqual(len(keyed[outside][1]), 1)
            self.assertEqual(len(keyed[bridge][1]), 2)
            self.assertEqual(keyed[inside][2], 1)
            self.assertEqual(
                inside_markers[0][:5],
                (
                    "Maximum Neck Length",
                    "REGION_PHYSICAL_A",
                    "PHYSICAL CONSTRAINTS",
                    "1 MM",
                    "0 MM",
                ),
            )
            self.assertEqual(keyed[outside][2], 0)
            self.assertFalse(outside_markers)
            self.assertEqual(keyed[bridge][2], 2)
            self.assertEqual(len(bridge_markers), 2)
            for marker in bridge_markers:
                self.assertEqual(
                    marker[:3],
                    ("Maximum Neck Length", "REGION_PHYSICAL_A", "PHYSICAL CONSTRAINTS"),
                )
                self.assertEqual(marker[4], "0 MM")
                marker_x, marker_y = (Decimal(str(value)) for value in marker[5])
                self.assertTrue(Decimal("14") <= marker_x <= Decimal("22"))
                self.assertTrue(Decimal("17") <= marker_y <= Decimal("23"))
            return facts

        refreshed_facts = check_drc_facts(refreshed_native, "native-drc-independent-reopen")
        self.assertEqual(_stable_sha256(initial_native), initial_sha256)
        refreshed_sha256 = _stable_sha256(refreshed_native)

        outputs: dict[str, Path] = {}
        payloads: dict[str, dict[str, object]] = {}
        reports: dict[str, dict[str, object]] = {}
        for mode in ("normal", "debug"):
            workspace = case_root / f"workspace-{mode}"
            output = case_root / f"source-{mode}"
            self._init_workspace(f"task169-package-b-{mode}", workspace)
            payload = json.loads(
                self._assert_cli_ok(
                    f"task169-package-b-extract-{mode}",
                    [
                        "extract",
                        str(refreshed_native),
                        "--mode",
                        mode,
                        "--output",
                        str(output),
                        "--workspace",
                        str(workspace),
                        "--timeout",
                        str(CLI_TIMEOUT),
                        "--json",
                    ],
                )
            )
            report_path = Path(str(payload["report_path"]))
            report = tomllib.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["operation_status"], "COMPLETED")
            self.assertTrue(report["canonical_source_published"])
            self.assertTrue(report["input_unchanged"])
            self.assertEqual(report["input_digest_before"], report["input_digest_after"])
            extracted = board_source.load(output / "board.toml").value
            self.assertEqual(compare_boards(authored, extracted), ())
            outputs[mode] = output
            payloads[mode] = payload
            reports[mode] = report
            if mode == "debug":
                stages = {row["name"]: row for row in report["stages"]}
                for stage_name in (
                    "generation_1_source_write",
                    "generation_1_materialize",
                    "generation_1_reopen",
                    "generation_1_semantic_compare",
                    "generation_2_source_generation",
                    "generation_2_materialize",
                    "generation_2_reopen",
                    "generation_2_semantic_compare",
                ):
                    self.assertEqual(stages[stage_name]["status"], "PASS", stage_name)

        normal_source = board_source.load(outputs["normal"] / "board.toml").value
        debug_source = board_source.load(outputs["debug"] / "board.toml").value
        self.assertEqual(board_source.data(normal_source), board_source.data(debug_source))
        self.assertEqual(_file_hashes(outputs["normal"]), _file_hashes(outputs["debug"]))
        self.assertEqual(_stable_sha256(refreshed_native), refreshed_sha256)
        self.assertEqual(_file_hashes(authored_root), authored_hashes)

        self._save_evidence(
            {
                "task": "Task169-package-B",
                "profile": (
                    "Allegro 25.1 S010; two NET_A component-pin branches joined through two "
                    "BOARD_THROUGH vias; one branch wholly inside REGION_A width_min=0.4, "
                    "one wholly outside all Regions under global 0.2, and a two-segment via bridge "
                    "joins them while avoiding unrelated SMD-pin spacing markers"
                ),
                "initial_native": {
                    "path": str(initial_native),
                    "sha256_before_after": [initial_sha256, _stable_sha256(initial_native)],
                },
                "refreshed_native": {
                    "path": str(refreshed_native),
                    "sha256": refreshed_sha256,
                    "independent_reopen_drc_facts": _native_evidence_json(refreshed_facts),
                },
                "authored_source_hashes": authored_hashes,
                "outputs": {key: str(value) for key, value in outputs.items()},
                "output_source_hashes": {
                    key: _file_hashes(value) for key, value in outputs.items()
                },
                "operation_reports": {
                    key: {
                        "path": str(payloads[key]["report_path"]),
                        "sha256": _sha256(Path(str(payloads[key]["report_path"]))),
                        "mode": reports[key]["mode"],
                        "stages": reports[key]["stages"],
                    }
                    for key in payloads
                },
                "same_net_spatial_result": {
                    "inside_region": "one REGION_PHYSICAL_A width_min marker",
                    "outside_all_regions": "no path DRC markers under GLOBAL_PHYSICAL width_min",
                    "via_bridge": "two regional markers; no unrelated SMD-pin spacing markers",
                    "refreshed_and_independent_reopen": "PASS",
                },
                "normal_debug_source_identical": True,
                "debug_generation_1_and_2_reopen": "PASS",
            },
            task=169,
        )
