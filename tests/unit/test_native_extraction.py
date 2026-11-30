"""Public extraction keeps diagnostic publications and transaction journals disjoint."""

import hashlib
import json
import os
import sys
import unittest
from copy import deepcopy
from dataclasses import replace as dataclass_replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, load
from plaineda.core.project import load_project, preference_snapshot
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Point
from plaineda.footprint.contacts import Drill, Padstack, Via
from plaineda.footprint.package import Footprint
from plaineda.footprint.package import read as read_footprint
from plaineda.footprint.sources import Sources
from plaineda.native.allegro import layer_state
from plaineda.native.allegro.attachment_reader import Attachment
from plaineda.native.allegro.build import BuildResult
from plaineda.native.allegro.extraction import (
    QuickViewJsonProof,
    _quickview_candidate,
    _reconstruct_quickview_json,
    extract,
)
from plaineda.native.allegro.foreign_attachments import quickview_json_within_limits
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_reader import Decoded
from tests.fixtures.pad_masters import sources
from tests.support import directory_junction, temporary_directory


class NativeExtractionTests(unittest.TestCase):
    def test_quickview_comparison_refusals_preserve_existing_publication(self):
        # Literal moved-circle preview, including the ordinary-save label.
        value = {
            "design": {"comps": [{
                "points": [{"x": 15000, "y": 35000}, {"x": 25000, "y": 45000}],
                "type": 3, "text": "", "orientation": 3, "radius": 5000,
                "width": 0.0,
                "color": [{"r": 117, "g": 255, "b": 217, "a": 255}],
                "class": "PACKAGE GEOMETRY", "subclass": "ASSEMBLY_TOP",
            }, {}]},
            "text": {"comps": [{
                "name": "input", "type": "Package", "units": "Millimeters",
                "accuracy": 4, "pins": 0,
            }]},
        }
        for case in (
            "match", "pre-edit position", "color", "saved label", "duplicate row",
            "revision", "protected", "missing copper owner",
        ):
            with self.subTest(case=case), temporary_directory() as root:
                original = root / "input.dra"
                original.write_bytes(b"unchanged native input")
                state, published = root / "state", root / "published"
                previous = dataclass_replace(sources(), name="Previous generation")
                previous.write(published, state)
                before = {
                    path.relative_to(published): path.read_bytes()
                    for path in published.rglob("*") if path.is_file()
                }
                layer = "PACKAGE GEOMETRY/ASSEMBLY_TOP"
                circle = Entity(None, Kind.CIRCLE, layer, Circle(Point(2, 4), Decimal("0.5")))
                authored = dataclass_replace(
                    sources(), artworks=(Artwork(layer, previous.units, (circle,), layer),),
                )
                decoded = Decoded(authored, (), ())
                palette = layer_state.profile()
                objects = (NativeObject("root", Fields((
                    ("objType", "design"), ("drcs", None),
                )), None),)
                selected = ()
                if case == "missing copper owner":
                    objects += (NativeObject("copper", Fields((
                        ("objType", "shape"), ("layer", "ETCH/TOP"), ("parent", None),
                    )), None),)
                    selected = (Foreign("copper"),)
                observed = Observation(
                    "root", ("SYMBOL", "PACKAGE"), objects,
                    (("paramLayerGroup", Fields((
                        ("groupMembers", None), ("nChildren", 0), ("objType", "paramLayerGroup"),
                    ))),), selected,
                    (
                        ("attachments", ("_QuickViewJson",)),
                        ("layers", ()),
                        ("step_mappings", (None, None, None)),
                        ("layer_palette", (
                            palette.palette.background, palette.palette.colors,
                            len(palette.palette.colors), palette.patterns,
                        )),
                    ),
                )
                input_value = deepcopy(value)
                candidate = deepcopy(value)
                if case == "pre-edit position":
                    for point in input_value["design"]["comps"][0]["points"]:
                        point["y"] -= 20000
                elif case == "color":
                    candidate["design"]["comps"][0]["color"][0]["r"] += 1
                elif case == "saved label":
                    candidate["text"]["comps"][0]["name"] = "other"
                elif case == "duplicate row":
                    candidate["design"]["comps"].insert(
                        0, deepcopy(candidate["design"]["comps"][0]),
                    )

                def attachment(label, document, revision=2, protected=True):
                    payload = json.dumps(document).encode()
                    path = root / f"{label}.json"
                    path.write_bytes(payload)
                    return Attachment(
                        "_QuickViewJson", revision, protected, len(payload), len(payload),
                        hashlib.sha256(payload).hexdigest(), path,
                    )

                input_attachment = attachment("original", input_value)
                candidate_attachment = attachment(
                    "candidate", candidate, 3 if case == "revision" else 2,
                    case != "protected",
                )

                def capture(
                    path, *_args, original=original, input_attachment=input_attachment,
                    candidate_attachment=candidate_attachment,
                ):
                    if path == original.resolve():
                        return (input_attachment,)
                    if path.name == "result.dra" and path.parent.name == "factory":
                        return ()
                    return (candidate_attachment,)

                def build(_package, destination, *_args, **_kwargs):
                    destination.write_bytes(b"source-only reconstruction")
                    return BuildResult(destination, root / "build-evidence", "semantic")

                def run(directory, *_args, **_kwargs):
                    directory.mkdir(parents=True, exist_ok=True)
                    (directory / "result.dra").write_bytes(b"deterministic save")
                    return SimpleNamespace(directory=directory)

                with (
                    patch("plaineda.native.allegro.extraction.observe", return_value=observed),
                    patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
                    patch("plaineda.native.allegro.extraction.capture", side_effect=capture),
                    patch("plaineda.native.allegro.extraction.build", side_effect=build) as rebuild,
                    patch.object(Runtime, "run", side_effect=run) as native_run,
                    patch("plaineda.native.allegro.extraction._require_certified_target"),
                ):
                    if case == "match":
                        extract(original, published, state, Runtime(root, "allegro"))
                    else:
                        with self.assertRaises(PlainEDAError) as caught:
                            extract(original, published, state, Runtime(root, "allegro"))
                        self.assertEqual(
                            caught.exception.diagnostic.code, "NATIVE_PRESERVATION_UNAVAILABLE",
                        )
                        self.assertEqual(
                            caught.exception.diagnostic.location,
                            "object.copper" if case == "missing copper owner"
                            else "attachment._QuickViewJson",
                        )
                        self.assertEqual(before, {
                            path.relative_to(published): path.read_bytes()
                            for path in published.rglob("*") if path.is_file()
                        })
                self.assertEqual(original.read_bytes(), b"unchanged native input")
                rebuild.assert_called_once()
                report = load(next((state / "extraction-reports").glob("*.toml")))
                self.assertEqual(report.require("canonical_source_published"), case == "match")
                reason = report.require("quickview_json_reconstruction")
                if case in {"match", "missing copper owner"}:
                    self.assertIn("VERIFIED", reason)
                    self.assertEqual(
                        report.require("quickview_json_reconstruction_candidate"), "source-build",
                    )
                    self.assertEqual(native_run.call_count, 1)  # Fresh baseline only.
                else:
                    self.assertIn(
                        "metadata differs" if case in {"revision", "protected"} else "bytes differ",
                        reason,
                    )
                    self.assertEqual(native_run.call_count, 2)  # Baseline and ordinary save.
                if case != "match":
                    self.assertEqual(report.require("operation_status"), "REFUSED")
                    self.assertEqual(report.require("failed_stage"), "preservation_requirement")

    def test_normal_direct_quickview_match_skips_reconstruction(self):
        with temporary_directory() as root:
            original = root / "input.dra"
            original.write_bytes(b"unchanged native input")
            payload = root / "preview.json"
            payload.write_bytes(b"{}")
            attachment = Attachment(
                "_QuickViewJson", 2, True, 2, 2,
                hashlib.sha256(payload.read_bytes()).hexdigest(), payload,
            )
            authored = sources()
            observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
            with (
                patch("plaineda.native.allegro.extraction.observe", return_value=observed),
                patch(
                    "plaineda.native.allegro.extraction._decode",
                    return_value=Decoded(authored, (), ()),
                ),
                patch(
                    "plaineda.native.allegro.extraction.capture",
                    side_effect=((attachment,), ()),
                ),
                patch(
                    "plaineda.native.allegro.extraction.foreign_attachments.generated_preview",
                    return_value=True,
                ),
                patch("plaineda.native.allegro.extraction._reconstruct_quickview_json") as rebuild,
                patch(
                    "plaineda.native.allegro.extraction.preservation.audit",
                    return_value=SimpleNamespace(
                        document=lambda: Table(), require=lambda diagnostics="": None,
                    ),
                ),
                patch("plaineda.native.allegro.extraction._require_certified_target"),
            ):
                extract(original, root / "published", root / "state", Mock(), mode="normal")
            rebuild.assert_not_called()
            self.assertTrue((root / "published").exists())

    def test_quickview_preview_limits_keep_boundary_controls(self):
        self.assertTrue(quickview_json_within_limits(b" " * 8_000_000))
        self.assertTrue(quickview_json_within_limits(b"[" * 64 + b"0" + b"]" * 64))
        self.assertTrue(quickview_json_within_limits(b'{"label":"[[[\\"[[["}'))

    def test_quickview_reconstruction_keeps_existing_preview_limits_before_host_work(self):
        for payload in (b" " * 8_000_001, b"[" * 65 + b"0" + b"]" * 65, b"\xff"):
            with self.subTest(bytes=len(payload)), temporary_directory() as root:
                path = root / "preview.bin"
                path.write_bytes(payload)
                attachment = Attachment(
                    "_QuickViewJson",
                    2,
                    True,
                    len(payload),
                    len(payload),
                    hashlib.sha256(payload).hexdigest(),
                    path,
                )
                decoded = Decoded(sources(), (), ())
                observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
                with (
                    patch("plaineda.native.allegro.extraction.observe") as observe,
                    patch("plaineda.native.allegro.extraction.build") as build,
                ):
                    matched, reason, _, _ = _quickview_candidate(
                        root / "candidate.dra",
                        observed,
                        decoded,
                        attachment,
                        root / "evidence",
                        Mock(),
                        EntityId("candidate"),
                        "candidate",
                    )
                    proof, reused, reconstruction_reason = _reconstruct_quickview_json(
                        root / "input.dra",
                        decoded.sources,
                        observed,
                        decoded,
                        (attachment,),
                        root / "reconstruction",
                        Mock(),
                        EntityId("candidate"),
                        "candidate",
                    )
                self.assertFalse(matched)
                self.assertIn("preview bounds", reason)
                self.assertIsNone(proof)
                self.assertIsNone(reused)
                self.assertIn("preview bounds", reconstruction_reason)
                observe.assert_not_called()
                build.assert_not_called()

    def test_quickview_comparison_rejects_changed_materialized_snapshots(self):
        for changed in (0, 1):
            with self.subTest(changed=changed), temporary_directory() as root:
                payload = b'{"x":1}'
                paths = (root / "input.bin", root / "candidate.bin")
                for path in paths:
                    path.write_bytes(payload)
                attachments = tuple(
                    Attachment(
                        "_QuickViewJson",
                        2,
                        True,
                        len(payload),
                        len(payload),
                        hashlib.sha256(payload).hexdigest(),
                        path,
                    )
                    for path in paths
                )
                paths[changed].write_bytes(b'{"x":2}')
                decoded = Decoded(sources(), (), ())
                observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
                with (
                    patch("plaineda.native.allegro.extraction.observe", return_value=observed),
                    patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
                    patch("plaineda.native.allegro.extraction.verify", return_value=()),
                    patch(
                        "plaineda.native.allegro.extraction.capture", return_value=(attachments[1],)
                    ),
                    self.assertRaises(PlainEDAError) as caught,
                ):
                    _quickview_candidate(
                        root / "candidate.dra",
                        observed,
                        decoded,
                        attachments[0],
                        root / "evidence",
                        Mock(),
                        EntityId("candidate"),
                        "candidate",
                    )
                self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
                self.assertEqual(caught.exception.diagnostic.location, str(paths[changed]))

    def test_quickview_candidate_requires_complete_preview_bytes(self):
        with temporary_directory() as root:
            expected = (
                b'{"design":{"comps":[{"x":100,"color":"blue"},{}]},'
                b'"text":{"comps":[{"name":"input"}]}}'
            )
            input_path = root / "input.json"
            input_path.write_bytes(expected)
            input_digest = hashlib.sha256(expected).hexdigest()
            input_attachment = Attachment(
                "_QuickViewJson", 2, True, len(expected), len(expected), input_digest, input_path
            )
            decoded = Decoded(sources(), (), ())
            observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
            changed_payloads = {
                "pre-edit position": expected.replace(b'"x":100', b'"x":0'),
                "color": expected.replace(b"blue", b"red"),
                "saved label": expected.replace(b"input", b"other"),
                "duplicate row": expected.replace(b"{}", b"{},{}"),
            }

            for name, candidate_payload in (("match", expected), *changed_payloads.items()):
                with self.subTest(candidate=name):
                    candidate_path = root / f"{name.replace(' ', '-')}.json"
                    candidate_path.write_bytes(candidate_payload)
                    digest = hashlib.sha256(candidate_payload).hexdigest()
                    attachment = Attachment(
                        "_QuickViewJson",
                        2,
                        True,
                        len(candidate_payload),
                        len(candidate_payload),
                        digest,
                        candidate_path,
                    )
                    with (
                        patch("plaineda.native.allegro.extraction.observe", return_value=observed),
                        patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
                        patch("plaineda.native.allegro.extraction.verify", return_value=()),
                        patch(
                            "plaineda.native.allegro.extraction.capture",
                            return_value=(attachment,),
                        ),
                    ):
                        matched, reason, checked, _ = _quickview_candidate(
                            root / "candidate.dra",
                            observed,
                            decoded,
                            input_attachment,
                            root / f"evidence-{name.replace(' ', '-')}",
                            Mock(),
                            EntityId("footprint:candidate"),
                            "candidate",
                        )
                    self.assertIs(checked, attachment)
                    self.assertEqual(matched, name == "match")
                    self.assertEqual("bytes differ" in reason, name != "match")

    def test_quickview_reconstruction_uses_ordinary_save_after_fresh_build_label_mismatch(self):
        with temporary_directory() as root:
            source = root / "input.dra"
            source.write_bytes(b"native input")
            payload = b"exact preview bytes including row order"
            input_path = root / "input-preview.bin"
            input_path.write_bytes(payload)
            candidate_path = root / "saved-preview.bin"
            candidate_path.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            input_attachment = Attachment(
                "_QuickViewJson", 4, True, len(payload), len(payload), digest, input_path
            )
            candidate_attachment = Attachment(
                "_QuickViewJson", 4, True, len(payload), len(payload), digest, candidate_path
            )
            decoded = Decoded(sources(), (), ())
            observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
            built_path = root / "built.dra"
            built_path.write_bytes(b"built")
            saved_run = root / "ordinary-save-run"
            saved_run.mkdir()
            (saved_run / "result.dra").write_bytes(b"saved")
            runtime = Mock()
            runtime.run.return_value = SimpleNamespace(directory=saved_run)
            built = BuildResult(built_path, root / "build-diagnostics", "semantic")
            with (
                patch("plaineda.native.allegro.extraction.build", return_value=built),
                patch(
                    "plaineda.native.allegro.extraction._quickview_candidate",
                    side_effect=(
                        (False, "UNPROVEN: label differs", None, None),
                        (True, "VERIFIED: ordinary save", candidate_attachment, payload.hex()),
                    ),
                ),
                patch("plaineda.native.allegro.extraction.dataclass_replace", return_value=runtime),
            ):
                proof, reused, reason = _reconstruct_quickview_json(
                    source,
                    decoded.sources,
                    observed,
                    decoded,
                    (input_attachment,),
                    root / "evidence",
                    runtime,
                    EntityId("footprint:input"),
                    "input",
                )
            self.assertIsInstance(proof, QuickViewJsonProof)
            self.assertEqual(proof.save, "ordinary-save")
            self.assertIs(reused, built)
            self.assertEqual(reason, "VERIFIED: ordinary save")
            runtime.run.assert_called_once()
            self.assertEqual(runtime.run.call_args.kwargs["source"], built_path)

    def test_explicit_grid_ignores_later_project_edit(self):
        with temporary_directory() as root:
            original = root / "original.dra"
            original.write_bytes(b"unchanged native input")
            project_path = root / "project.toml"
            project_path.write_text(
                'schema = "plaineda/project/1"\nname = "Grid"\naccuracy = 3\n',
                encoding="utf-8",
            )
            selected = load_project(project_path)
            snapshot = preference_snapshot(selected, unit="mm", accuracy=4)
            self.assertIsNone(snapshot)
            state = root / "state"
            published = root / "published"
            report_path = root / "reports/explicit.toml"
            decoded = Decoded(
                Sources.empty(EntityId("footprint:explicit-grid"), "Explicit grid", Units("mm", 4)),
                (),
                (),
            )
            observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
            changed = False

            def edit_project_during_observation(*_args, **_kwargs):
                nonlocal changed
                if not changed:
                    project_path.write_text(
                        'schema = "plaineda/project/1"\nname = "Edited"\naccuracy = 3\n',
                        encoding="utf-8",
                    )
                    changed = True
                return observed

            with (
                patch(
                    "plaineda.native.allegro.extraction.observe",
                    side_effect=edit_project_during_observation,
                ),
                patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
                patch("plaineda.native.allegro.extraction.capture", return_value=()),
                patch(
                    "plaineda.native.allegro.extraction.preservation.audit",
                    return_value=SimpleNamespace(
                        document=lambda: Table(), require=lambda diagnostics="": None
                    ),
                ),
                patch("plaineda.native.allegro.extraction._require_certified_target"),
            ):
                result = extract(
                    original,
                    published,
                    state,
                    Mock(),
                    unit="mm",
                    accuracy=4,
                    project_unit=selected.units,
                    project_accuracy=selected.accuracy,
                    project_snapshot=snapshot,
                    report_output=report_path,
                )

            self.assertEqual(result.units, Units("mm", 4))
            self.assertEqual(read_footprint(published).units, Units("mm", 4))
            report = load(report_path)
            self.assertEqual(report.require("operation_status"), "SUCCEEDED")
            self.assertEqual(report.require("requested_target_units"), "mm")
            self.assertEqual(report.require("requested_target_accuracy"), 4)

    def test_debug_publication_rolls_back_when_project_alias_retargets_after_replace(self):
        with temporary_directory() as root:
            first_target = root / "project-one"
            second_target = root / "project-two"
            first_target.mkdir()
            second_target.mkdir()
            project_text = 'schema = "plaineda/project/1"\nname = "Grid"\naccuracy = 4\n'
            (first_target / "project.toml").write_text(project_text, encoding="utf-8")
            (second_target / "project.toml").write_text(project_text, encoding="utf-8")
            alias = root / "selected-project"

            def link(target: Path) -> None:
                if sys.platform == "win32":
                    directory_junction(alias, target)
                else:
                    alias.symlink_to(target, target_is_directory=True)

            def unlink() -> None:
                if alias.is_junction():
                    alias.rmdir()
                elif alias.is_symlink():
                    alias.unlink()

            link(first_target)
            try:
                selected = load_project(alias / "project.toml")
                original = root / "input.dra"
                original.write_bytes(b"unchanged native input")
                state = root / "state"
                published = root / "published"
                previous = dataclass_replace(sources(), name="Previous generation")
                previous.write(published, state)
                previous_digest = content_digest(published)
                decoded = Decoded(sources(), (), ())
                observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
                runtime = Mock()

                class Audit:
                    def document(self):
                        return Table()

                    def require(self, diagnostics=""):
                        return None

                def fake_build(package, destination, proof_state, runtime, **kwargs):
                    return SimpleNamespace(output=destination)

                real_replace = os.replace
                retargeted = False

                def replace_and_retarget(source, destination):
                    nonlocal retargeted
                    result = real_replace(source, destination)
                    if Path(destination) == published.absolute() and not retargeted:
                        unlink()
                        link(second_target)
                        retargeted = True
                    return result

                with (
                    patch("plaineda.native.allegro.extraction.observe", return_value=observed),
                    patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
                    patch("plaineda.native.allegro.extraction.capture", return_value=()),
                    patch(
                        "plaineda.native.allegro.extraction.preservation.audit",
                        return_value=Audit(),
                    ),
                    patch("plaineda.native.allegro.extraction._require_certified_target"),
                    patch("plaineda.native.allegro.extraction.build", side_effect=fake_build),
                    patch("plaineda.native.allegro.extraction.verify", return_value=()),
                    patch("plaineda.native.allegro.extraction.verification_report"),
                    patch(
                        "plaineda.core.transactions.os.replace",
                        side_effect=replace_and_retarget,
                    ),
                    self.assertRaises(PlainEDAError) as caught,
                ):
                    extract(
                        original,
                        published,
                        state,
                        runtime,
                        mode="debug",
                        project_accuracy=selected.accuracy,
                        project_snapshot=selected.snapshot,
                    )

                self.assertTrue(retargeted)
                self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
                self.assertEqual(
                    caught.exception.diagnostic.location,
                    str((alias / "project.toml").absolute()),
                )
                self.assertEqual(content_digest(published), previous_digest)
                self.assertEqual(original.read_bytes(), b"unchanged native input")
                report = load(next((state / "extraction-reports").glob("*.toml")))
                self.assertEqual(report.require("operation_status"), "REFUSED")
                self.assertEqual(report.require("error_code"), "INPUT_CHANGED")
                self.assertEqual(
                    report.require("error_location"),
                    str((alias / "project.toml").absolute()),
                )
            finally:
                unlink()

    def test_project_preference_snapshot_guards_extraction_and_retry_uses_new_grid(self):
        with temporary_directory() as root:
            original = root / "original.dra"
            original.write_bytes(b"unchanged native input")
            project_path = root / "project.toml"
            project_path.write_text(
                'schema = "plaineda/project/1"\nname = "Grid"\naccuracy = 3\n',
                encoding="utf-8",
            )
            selected = load_project(project_path)
            state = root / "state"
            published = root / "published"
            report_path = root / "reports/stale.toml"
            decoded = Decoded(
                Sources.empty(EntityId("footprint:grid-test"), "Grid test", Units("mm", 4)),
                (),
                (),
            )
            observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
            runtime = Mock()
            changed = False

            def change_project_during_observation(*_args, **_kwargs):
                nonlocal changed
                if not changed:
                    project_path.write_text(
                        'schema = "plaineda/project/1"\nname = "Grid"\naccuracy = 4\n',
                        encoding="utf-8",
                    )
                    changed = True
                return observed

            with (
                patch(
                    "plaineda.native.allegro.extraction.observe",
                    side_effect=change_project_during_observation,
                ),
                patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
                patch("plaineda.native.allegro.extraction.capture", return_value=()),
                patch(
                    "plaineda.native.allegro.extraction.preservation.audit",
                    return_value=SimpleNamespace(
                        document=lambda: Table(), require=lambda diagnostics="": None
                    ),
                ),
                patch("plaineda.native.allegro.extraction._require_certified_target"),
                self.assertRaises(PlainEDAError) as caught,
            ):
                extract(
                    original,
                    published,
                    state,
                    runtime,
                    unit="mm",
                    project_accuracy=selected.accuracy,
                    project_snapshot=selected.snapshot,
                    report_output=report_path,
                )

            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
            self.assertEqual(caught.exception.diagnostic.location, str(project_path.resolve()))
            self.assertEqual(original.read_bytes(), b"unchanged native input")
            self.assertFalse(published.exists())
            stale_report = load(report_path)
            self.assertEqual(stale_report.require("operation_status"), "REFUSED")
            self.assertEqual(stale_report.require("requested_target_accuracy"), 3)
            self.assertEqual(stale_report.require("error_code"), "INPUT_CHANGED")
            self.assertEqual(stale_report.require("error_location"), str(project_path.resolve()))

            retry = load_project(project_path)
            success_report = root / "reports/retry.toml"
            with (
                patch("plaineda.native.allegro.extraction.observe", return_value=observed),
                patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
                patch("plaineda.native.allegro.extraction.capture", return_value=()),
                patch(
                    "plaineda.native.allegro.extraction.preservation.audit",
                    return_value=SimpleNamespace(
                        document=lambda: Table(), require=lambda diagnostics="": None
                    ),
                ),
                patch("plaineda.native.allegro.extraction._require_certified_target"),
            ):
                result = extract(
                    original,
                    published,
                    state,
                    runtime,
                    unit="mm",
                    project_accuracy=retry.accuracy,
                    project_snapshot=retry.snapshot,
                    report_output=success_report,
                )
            self.assertEqual(result.units, Units("mm", 4))
            self.assertEqual(read_footprint(published).units, Units("mm", 4))
            self.assertEqual(original.read_bytes(), b"unchanged native input")
            successful_report = load(success_report)
            self.assertEqual(successful_report.require("operation_status"), "SUCCEEDED")
            self.assertEqual(successful_report.require("requested_target_units"), "mm")
            self.assertEqual(successful_report.require("requested_target_accuracy"), 4)

            # A Project with no accuracy still supplies a guarded preference read:
            # adding the previously absent setting during observation must abort.
            project_path.write_text(
                'schema = "plaineda/project/1"\nname = "Grid"\n', encoding="utf-8"
            )
            sparse = load_project(project_path)
            absent_report = root / "reports/absent.toml"
            absent_destination = root / "absent-published"
            changed = False

            def add_accuracy_during_observation(*_args, **_kwargs):
                nonlocal changed
                if not changed:
                    project_path.write_text(
                        'schema = "plaineda/project/1"\nname = "Grid"\naccuracy = 4\n',
                        encoding="utf-8",
                    )
                    changed = True
                return observed

            with (
                patch(
                    "plaineda.native.allegro.extraction.observe",
                    side_effect=add_accuracy_during_observation,
                ),
                patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
                patch("plaineda.native.allegro.extraction.capture", return_value=()),
                patch(
                    "plaineda.native.allegro.extraction.preservation.audit",
                    return_value=SimpleNamespace(
                        document=lambda: Table(), require=lambda diagnostics="": None
                    ),
                ),
                patch("plaineda.native.allegro.extraction._require_certified_target"),
                self.assertRaises(PlainEDAError) as absent_caught,
            ):
                extract(
                    original,
                    absent_destination,
                    state,
                    runtime,
                    unit="mm",
                    project_snapshot=sparse.snapshot,
                    report_output=absent_report,
                )
            self.assertEqual(absent_caught.exception.diagnostic.code, "INPUT_CHANGED")
            self.assertFalse(absent_destination.exists())

    def _run_fake_normal_extraction(
        self,
        original: Path,
        published: Path,
        state: Path,
        authored: Sources,
        *,
        keep_previous: bool = False,
    ) -> Footprint:
        decoded = Decoded(authored, (), ())
        observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
        runtime = Mock()

        class Audit:
            def document(self):
                return Table()

            def require(self, diagnostics=""):
                return None

        with (
            patch("plaineda.native.allegro.extraction.observe", return_value=observed),
            patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
            patch("plaineda.native.allegro.extraction.capture", return_value=()),
            patch("plaineda.native.allegro.extraction.preservation.audit", return_value=Audit()),
            patch("plaineda.native.allegro.extraction._require_certified_target"),
        ):
            return extract(
                original,
                published,
                state,
                runtime,
                mode="normal",
                keep_previous=keep_previous,
            )

    def test_same_identity_extraction_atomically_replaces_canonical_package(self):
        with temporary_directory() as root:
            original = root / "input.dra"
            original.write_bytes(b"unchanged fake native input")
            state = root / "state"
            published = root / "published"
            previous = dataclass_replace(sources(), name="Previous generation")
            previous.write(published, state)
            previous_digest = content_digest(published)

            result = self._run_fake_normal_extraction(original, published, state, sources())

            self.assertEqual(result.id, previous.id)
            self.assertEqual(read_footprint(published).name, sources().name)
            self.assertNotEqual(content_digest(published), previous_digest)
            committed = [
                transaction
                for transaction in (state / "transactions").iterdir()
                if json.loads((transaction / "journal.json").read_text(encoding="utf-8"))["phase"]
                == "committed"
            ]
            self.assertTrue(committed)
            self.assertTrue(
                all(
                    content_digest(transaction / "previous") == "absent"
                    for transaction in committed
                )
            )
            self.assertEqual(original.read_bytes(), b"unchanged fake native input")

    def test_same_identity_extraction_can_retain_previous_generation_when_requested(self):
        with temporary_directory() as root:
            original = root / "input.dra"
            original.write_bytes(b"unchanged fake native input")
            state = root / "state"
            published = root / "published"
            previous = dataclass_replace(sources(), name="Previous generation")
            previous.write(published, state)
            previous_digest = content_digest(published)

            self._run_fake_normal_extraction(
                original, published, state, sources(), keep_previous=True
            )

            replacements = [
                transaction
                for transaction in (state / "transactions").iterdir()
                if (
                    journal := json.loads(
                        (transaction / "journal.json").read_text(encoding="utf-8")
                    )
                )["phase"]
                == "committed"
                and journal["destination"] == str(published.absolute())
                and journal["initial_digest"] == previous_digest
            ]
            self.assertEqual(len(replacements), 1)
            self.assertEqual(content_digest(replacements[0] / "previous"), previous_digest)

    def test_different_and_case_fold_only_identity_refusals_preserve_both_inputs(self):
        cases = (
            ("different", EntityId("footprint:other"), "EXTRACTION_IDENTITY_MISMATCH"),
            (
                "case-fold-only",
                EntityId("footprint:PAD-MASTERS"),
                "EXTRACTION_IDENTITY_CASE_COLLISION",
            ),
        )
        for label, identity, expected_code in cases:
            with self.subTest(identity=label), temporary_directory() as root:
                original = root / "input.dra"
                original.write_bytes(b"unchanged fake native input")
                state = root / "state"
                published = root / "published"
                previous = dataclass_replace(sources(), id=identity, name="Previous generation")
                previous.write(published, state)
                previous_digest = content_digest(published)
                original_digest = content_digest(original)

                with self.assertRaises(PlainEDAError) as caught:
                    self._run_fake_normal_extraction(original, published, state, sources())

                self.assertEqual(caught.exception.diagnostic.code, expected_code)
                self.assertEqual(content_digest(published), previous_digest)
                self.assertEqual(content_digest(original), original_digest)

    def test_unparseable_occupied_extraction_destination_is_preserved(self):
        with temporary_directory() as root:
            original = root / "input.dra"
            original.write_bytes(b"unchanged fake native input")
            state = root / "state"
            published = root / "published"
            published.mkdir()
            (published / "footprint.toml").write_text(
                'schema = "plaineda/footprint/1"\nthis is not valid TOML\n', encoding="utf-8"
            )
            previous_digest = content_digest(published)
            original_digest = content_digest(original)

            with self.assertRaises(PlainEDAError) as caught:
                self._run_fake_normal_extraction(original, published, state, sources())

            self.assertEqual(caught.exception.diagnostic.code, "EXTRACTION_DESTINATION_INVALID")
            self.assertEqual(content_digest(published), previous_digest)
            self.assertEqual(content_digest(original), original_digest)

    def test_failed_same_identity_publication_restores_previous_generation(self):
        with temporary_directory() as root:
            original = root / "input.dra"
            original.write_bytes(b"unchanged fake native input")
            state = root / "state"
            published = root / "published"
            dataclass_replace(sources(), name="Previous generation").write(published, state)
            previous_digest = content_digest(published)
            original_digest = content_digest(original)
            real_replace = os.replace

            def fail_candidate_rename(source, destination):
                if Path(source).name == "candidate" and Path(destination) == published:
                    raise OSError("injected candidate rename failure")
                return real_replace(source, destination)

            with (
                patch("plaineda.core.transactions.os.replace", side_effect=fail_candidate_rename),
                self.assertRaises(PlainEDAError) as caught,
            ):
                self._run_fake_normal_extraction(original, published, state, sources())

            self.assertEqual(caught.exception.diagnostic.code, "EXTRACTION_FAILED")
            self.assertIsInstance(caught.exception.__cause__, OSError)
            self.assertEqual(content_digest(published), previous_digest)
            self.assertEqual(content_digest(original), original_digest)

    def test_normal_mode_keeps_observation_and_audit_but_skips_debug_generations(self):
        with temporary_directory() as root:
            original = root / "r0402.dra"
            original.write_bytes(b"bounded fake native input")
            state = root / "state"
            published = root / "published"
            canonical = sources()
            decoded = Decoded(canonical, (), ())
            observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
            runtime = Mock()

            class Audit:
                def document(self):
                    return Table()

                def require(self, diagnostics=""):
                    return None

            with (
                patch(
                    "plaineda.native.allegro.extraction.observe", return_value=observed
                ) as observe,
                patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
                patch("plaineda.native.allegro.extraction.capture", return_value=()),
                patch(
                    "plaineda.native.allegro.extraction.preservation.audit", return_value=Audit()
                ),
                patch("plaineda.native.allegro.extraction._require_certified_target"),
                patch("plaineda.native.allegro.extraction.build") as build,
            ):
                result = extract(original, published, state, runtime, mode="normal")

            self.assertTrue((published / "footprint.toml").is_file())
            self.assertEqual(result.root, published.resolve())
            self.assertEqual(observe.call_count, 2)  # input and fresh factory baseline
            runtime.run.assert_called_once()
            build.assert_not_called()
            run = next((state / "extractions").iterdir())
            self.assertFalse((run / "first.dra").exists())
            self.assertFalse((run / "second.dra").exists())
            self.assertFalse((run / "first-source-comparison.toml").exists())
            self.assertFalse((run / "second-source-comparison.toml").exists())
            report_path = next((state / "extraction-reports").glob("*.toml"))
            report = load(report_path)
            self.assertEqual(report.require("operation_status"), "SUCCEEDED")
            self.assertEqual(report.require("report_path"), str(report_path))
            self.assertTrue(report.require("canonical_source_published"))
            self.assertTrue(
                all(
                    row.require("status") == "NOT_RUN"
                    for row in report.require("stages")
                    if row.require("name") in {"generation_1_comparison", "generation_2_comparison"}
                )
            )

    def test_normal_mode_reopens_source_to_prove_via_geometry_before_publication(self):
        with temporary_directory() as root:
            original = root / "via.dra"
            original.write_bytes(b"bounded fake native input")
            state = root / "state"
            published = root / "published"
            recipe = Padstack(
                EntityId("padstack:via"),
                "AUTH_VIA",
                "THROUGH_VIA",
                Drill("CIRCLE_DRILL", 0.3, 0.3, "PLATED", Point(0, 0)),
                (),
            )
            via = Via(
                EntityId("via:authored"),
                7,
                recipe.id,
                Point(3, 4),
                37,
                net="",
            )
            authored = dataclass_replace(sources(), padstacks=(recipe,), vias=(via,))
            decoded = Decoded(authored, ((via.id, "source-via"),), ())
            observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
            runtime = Mock()
            proof = SimpleNamespace(normalizations=())

            class Audit:
                def document(self):
                    return Table()

                def require(self, diagnostics=""):
                    return None

            audit = Mock(return_value=Audit())
            with (
                patch(
                    "plaineda.native.allegro.extraction.observe",
                    side_effect=(observed, observed, observed),
                ) as observe,
                patch(
                    "plaineda.native.allegro.extraction._decode",
                    return_value=decoded,
                ) as decode,
                patch("plaineda.native.allegro.extraction.capture", return_value=()),
                patch(
                    "plaineda.native.allegro.extraction._regenerate_quickview_graph",
                    return_value=(False, "NOT_REQUIRED", None),
                ),
                patch(
                    "plaineda.native.allegro.extraction.preservation.audit",
                    side_effect=audit,
                ),
                patch("plaineda.native.allegro.extraction._require_certified_target"),
                patch(
                    "plaineda.native.allegro.extraction.vias.verify_geometry",
                    return_value=proof,
                ) as verify_geometry,
                patch(
                    "plaineda.native.allegro.extraction.build",
                    return_value=SimpleNamespace(output=root / "via-proof.dra"),
                ) as build,
            ):
                result = extract(original, published, state, runtime, mode="normal")

            self.assertEqual(result.root, published.resolve())
            self.assertEqual(build.call_count, 1)
            verify_geometry.assert_called_once()
            self.assertEqual(observe.call_count, 3)
            self.assertGreaterEqual(decode.call_count, 1)
            audit.assert_called_once()
            self.assertIs(audit.call_args.kwargs["via_verification"], proof)
            run = next((state / "extractions").iterdir())
            self.assertTrue((run / "via-geometry-comparison.toml").is_file())
            report = load(next((state / "extraction-reports").glob("*.toml")))
            self.assertEqual(
                report.require("via_geometry_proof_status"),
                "TARGETED_SOURCE_ONLY_REOPEN_VERIFIED",
            )
            self.assertEqual(
                next(
                    row.require("status")
                    for row in report.require("stages")
                    if row.require("name") == "via_geometry_verification"
                ),
                "COMPLETED",
            )

    def test_normal_mode_refuses_via_mismatch_without_publishing_sources(self):
        with temporary_directory() as root:
            original = root / "via.dra"
            original.write_bytes(b"bounded fake native input")
            state = root / "state"
            published = root / "published"
            recipe = Padstack(
                EntityId("padstack:via"),
                "AUTH_VIA",
                "THROUGH_VIA",
                Drill("CIRCLE_DRILL", 0.3, 0.3, "PLATED", Point(0, 0)),
                (),
            )
            via = Via(EntityId("via:authored"), 7, recipe.id, Point(3, 4), 37, net="")
            authored = dataclass_replace(sources(), padstacks=(recipe,), vias=(via,))
            decoded = Decoded(authored, ((via.id, "source-via"),), ())
            observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
            runtime = Mock()

            with (
                patch("plaineda.native.allegro.extraction.observe", return_value=observed),
                patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
                patch("plaineda.native.allegro.extraction.capture", return_value=()),
                patch(
                    "plaineda.native.allegro.extraction._regenerate_quickview_graph",
                    return_value=(False, "NOT_REQUIRED", None),
                ),
                patch("plaineda.native.allegro.extraction.preservation.audit") as audit,
                patch("plaineda.native.allegro.extraction._require_certified_target"),
                patch(
                    "plaineda.native.allegro.extraction.vias.verify_geometry",
                    side_effect=PlainEDAError(
                        "NATIVE_VIA_GEOMETRY_MISMATCH", "Via geometry changed."
                    ),
                ),
                patch(
                    "plaineda.native.allegro.extraction.build",
                    return_value=SimpleNamespace(output=root / "via-proof.dra"),
                ),
                self.assertRaises(PlainEDAError) as caught,
            ):
                extract(original, published, state, runtime, mode="normal")

            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_VIA_GEOMETRY_MISMATCH")
            self.assertFalse(published.exists())
            self.assertEqual(original.read_bytes(), b"bounded fake native input")
            audit.assert_not_called()
            report = load(next((state / "extraction-reports").glob("*.toml")))
            self.assertEqual(report.require("operation_status"), "REFUSED")
            self.assertFalse(report.require("canonical_source_published"))
            self.assertEqual(report.require("failed_stage"), "via_geometry_verification")

    def test_debug_mode_runs_both_isolated_source_generations(self):
        with temporary_directory() as root:
            original = root / "r0402.dra"
            original.write_bytes(b"bounded fake native input")
            state = root / "state"
            published = root / "published"
            previous = dataclass_replace(sources(), name="Previous generation")
            previous.write(published, state)
            previous_digest = content_digest(published)
            decoded = Decoded(sources(), (), ())
            observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
            runtime = Mock()

            class Audit:
                def document(self):
                    return Table()

                def require(self, diagnostics=""):
                    return None

            def fake_build(package, destination, proof_state, runtime, **kwargs):
                return SimpleNamespace(output=destination)

            with (
                patch(
                    "plaineda.native.allegro.extraction.observe", return_value=observed
                ) as observe,
                patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
                patch("plaineda.native.allegro.extraction.capture", return_value=()),
                patch(
                    "plaineda.native.allegro.extraction.preservation.audit", return_value=Audit()
                ),
                patch("plaineda.native.allegro.extraction._require_certified_target"),
                patch("plaineda.native.allegro.extraction.build", side_effect=fake_build) as build,
                patch("plaineda.native.allegro.extraction.verify", return_value=()),
                patch("plaineda.native.allegro.extraction.verification_report") as report,
            ):
                result = extract(
                    original,
                    published,
                    state,
                    runtime,
                    mode="debug",
                    artifact_tier="minimal",
                    keep_previous=True,
                )

            self.assertTrue((published / "footprint.toml").is_file())
            self.assertEqual(result.root, published.resolve())
            self.assertEqual(observe.call_count, 4)  # input, baseline, and two independent opens
            self.assertEqual(build.call_count, 2)
            self.assertEqual(report.call_count, 2)
            first_output, second_output = (call.args[1] for call in build.call_args_list)
            self.assertEqual((first_output.name, second_output.name), ("first.dra", "second.dra"))
            self.assertNotEqual(first_output, second_output)
            report_path = next((state / "extraction-reports").glob("*.toml"))
            report = load(report_path)
            self.assertEqual(report.require("operation_status"), "SUCCEEDED")
            stages = {
                row.require("name"): row.require("status") for row in report.require("stages")
            }
            self.assertEqual(stages["generation_1_comparison"], "COMPLETED")
            self.assertEqual(stages["generation_2_comparison"], "COMPLETED")
            self.assertTrue(report.require("canonical_source_published"))
            committed = [
                transaction
                for transaction in (state / "transactions").iterdir()
                if (
                    journal := json.loads(
                        (transaction / "journal.json").read_text(encoding="utf-8")
                    )
                )["phase"]
                == "committed"
                and journal["destination"] == str(published.absolute())
                and journal["initial_digest"] == previous_digest
            ]
            self.assertEqual(len(committed), 1)
            self.assertEqual(content_digest(committed[0] / "previous"), previous_digest)

    def test_report_lifecycle_fault_matrix_preserves_stage_truth_and_known_digests(self):
        cases = (
            ("initial_observation", "REFUSED", "native_observation", False),
            ("factory_baseline", "REFUSED", "factory_baseline", False),
            ("first_comparison", "REFUSED", "generation_1_comparison", False),
            ("source_relocation", "REFUSED", "source_relocation", False),
            ("second_comparison", "REFUSED", "generation_2_comparison", False),
            ("publication", "REFUSED", "canonical_source_publication", False),
            ("timeout", "INCONCLUSIVE", "generation_1_build", False),
            ("interruption", "INTERRUPTED", "generation_1_comparison", True),
            ("stage_exception", "FAILED", "native_observation", False),
        )
        for failure_point, expected_status, expected_stage, interrupted in cases:
            with self.subTest(failure_point=failure_point), temporary_directory() as root:
                original = root / "input.dra"
                original.write_bytes(b"unchanged extraction input")
                state = root / "state"
                published = root / "published"
                authored = sources()
                decoded = Decoded(authored, (), ())
                observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
                runtime = Mock()
                observe_count = 0
                verify_count = 0

                class Audit:
                    def document(self):
                        return Table()

                    def require(self, diagnostics=""):
                        return None

                def fake_observe(
                    *args,
                    selected_failure=failure_point,
                    selected_observed=observed,
                    **_options,
                ):
                    nonlocal observe_count
                    observe_count += 1
                    if selected_failure == "initial_observation" and observe_count == 1:
                        raise PlainEDAError("OBSERVE_FAILED", "Initial observation failed.")
                    if selected_failure == "stage_exception" and observe_count == 1:
                        raise RuntimeError("Injected native observation exception.")
                    if selected_failure == "factory_baseline" and observe_count == 2:
                        raise AssertionError("factory baseline observation should not be reached")
                    return selected_observed

                def fake_build(
                    package,
                    destination,
                    proof_state,
                    selected_runtime,
                    *,
                    selected_failure=failure_point,
                    **kwargs,
                ):
                    if selected_failure == "timeout":
                        raise PlainEDAError("NATIVE_TIMEOUT", "Injected build timeout.")
                    return SimpleNamespace(output=destination)

                def fake_verify(*args, selected_failure=failure_point, **kwargs):
                    nonlocal verify_count
                    verify_count += 1
                    if selected_failure == "first_comparison" and verify_count == 1:
                        raise PlainEDAError("FIRST_COMPARE_FAILED", "First comparison failed.")
                    if selected_failure == "second_comparison" and verify_count == 2:
                        raise PlainEDAError("SECOND_COMPARE_FAILED", "Second comparison failed.")
                    if selected_failure == "interruption" and verify_count == 1:
                        raise KeyboardInterrupt()
                    return ()

                original_write = Sources.write
                original_extracted_write = Sources.write_extracted

                def fake_write(
                    self,
                    destination,
                    selected_state,
                    *,
                    selected_failure=failure_point,
                    selected_published=published,
                    selected_original_write=original_write,
                    **kwargs,
                ):
                    selected = Path(destination)
                    if selected_failure == "source_relocation" and "relocated" in selected.parts:
                        raise PlainEDAError("RELOCATION_FAILED", "Relocation failed.")
                    if selected_failure == "publication" and selected == selected_published:
                        raise PlainEDAError("PUBLICATION_FAILED", "Publication failed.")
                    return selected_original_write(self, selected, selected_state, **kwargs)

                def fake_extracted_write(
                    self,
                    destination,
                    selected_state,
                    *,
                    selected_failure=failure_point,
                    selected_published=published,
                    selected_original_write=original_extracted_write,
                    **kwargs,
                ):
                    selected = Path(destination)
                    if selected_failure == "publication" and selected == selected_published:
                        raise PlainEDAError("PUBLICATION_FAILED", "Publication failed.")
                    return selected_original_write(self, selected, selected_state, **kwargs)

                if failure_point == "factory_baseline":
                    runtime.run.side_effect = PlainEDAError(
                        "FACTORY_FAILED", "Factory baseline failed."
                    )

                with (
                    patch("plaineda.native.allegro.extraction.observe", side_effect=fake_observe),
                    patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
                    patch("plaineda.native.allegro.extraction.capture", return_value=()),
                    patch(
                        "plaineda.native.allegro.extraction.preservation.audit",
                        return_value=Audit(),
                    ),
                    patch("plaineda.native.allegro.extraction._require_certified_target"),
                    patch("plaineda.native.allegro.extraction.build", side_effect=fake_build),
                    patch("plaineda.native.allegro.extraction.verify", side_effect=fake_verify),
                    patch(
                        "plaineda.native.allegro.extraction.verification_report",
                        side_effect=lambda path, *_: Path(path).write_text("complete = true\n"),
                    ),
                    patch.object(Sources, "write", autospec=True, side_effect=fake_write),
                    patch.object(
                        Sources,
                        "write_extracted",
                        autospec=True,
                        side_effect=fake_extracted_write,
                    ),
                ):
                    expected_error = KeyboardInterrupt if interrupted else PlainEDAError
                    with self.assertRaises(expected_error) as caught:
                        extract(original, published, state, runtime, mode="debug")

                if interrupted:
                    report_path = Path(caught.exception.report_path)
                else:
                    report_path = Path(caught.exception.diagnostic.report_path)
                    self.assertTrue(caught.exception.diagnostic.code)
                report = load(report_path)
                diagnostic = {
                    key: report.get(key)
                    for key in ("error_code", "error_message", "error_type", "failed_stage")
                }
                self.assertEqual(report.require("operation_status"), expected_status, diagnostic)
                self.assertEqual(report.require("failed_stage"), expected_stage, diagnostic)
                if failure_point == "stage_exception":
                    self.assertEqual(report.require("error_code"), "RuntimeError")
                    self.assertEqual(report.require("error_type"), "RuntimeError")
                    self.assertEqual(
                        report.require("error_message"),
                        "Injected native observation exception.",
                    )
                self.assertEqual(report.require("input_unchanged"), True)
                self.assertEqual(
                    report.require("input_digest_before"), report.require("input_digest_after")
                )
                self.assertFalse(published.exists())
                self.assertFalse(report.require("canonical_source_published"))
                stages = {
                    row.require("name"): row.require("status") for row in report.require("stages")
                }
                expected_stage_status = (
                    "BLOCKED" if expected_status in {"INCONCLUSIVE", "INTERRUPTED"} else "FAILED"
                )
                self.assertEqual(stages[expected_stage], expected_stage_status)
                if failure_point == "first_comparison":
                    run = next((state / "extractions").iterdir())
                    self.assertFalse((run / "first-source-comparison.toml").exists())
                if failure_point == "second_comparison":
                    run = next((state / "extractions").iterdir())
                    self.assertTrue((run / "first-source-comparison.toml").is_file())
                    self.assertFalse((run / "second-source-comparison.toml").exists())

    def test_normal_refuses_when_step_or_via_audit_requires_missing_proof(self):
        for required_proof in ("step",):
            with self.subTest(required_proof=required_proof), temporary_directory() as root:
                original = root / "input.dra"
                original.write_bytes(b"unchanged")
                state = root / "state"
                published = root / "published"
                base = sources()
                source_view = SimpleNamespace(
                    id=base.id,
                    name=base.name,
                    design=base.design,
                    units=base.units,
                    step=SimpleNamespace(models=(object(),) if required_proof == "step" else ()),
                    vias=(object(),) if required_proof == "via" else (),
                )
                decoded = SimpleNamespace(sources=source_view, locators=())
                observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
                runtime = Mock()
                authored = Mock()
                authored.vias = ()
                failure = PlainEDAError(
                    "NATIVE_PRESERVATION_UNAVAILABLE",
                    f"Missing independent {required_proof} proof.",
                )

                class Audit:
                    def __init__(self, error):
                        self.error = error

                    def document(self):
                        return Table()

                    def require(self, diagnostics=""):
                        raise self.error

                with (
                    patch("plaineda.native.allegro.extraction.observe", return_value=observed),
                    patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
                    patch("plaineda.native.allegro.extraction.capture", return_value=()),
                    patch(
                        "plaineda.native.allegro.extraction.preservation.audit",
                        return_value=Audit(failure),
                    ),
                    patch(
                        "plaineda.native.allegro.extraction.convert_sources_units",
                        return_value=SimpleNamespace(
                            sources=authored,
                            report=(),
                            report_document=lambda *_: Table(),
                        ),
                    ),
                    patch("plaineda.native.allegro.extraction._require_certified_target"),
                    patch("plaineda.native.allegro.extraction.build") as build,
                    self.assertRaises(PlainEDAError) as caught,
                ):
                    extract(original, published, state, runtime, mode="normal")

                self.assertEqual(
                    caught.exception.diagnostic.code, "NATIVE_PRESERVATION_UNAVAILABLE"
                )
                report_path = Path(caught.exception.diagnostic.report_path)
                report = load(report_path)
                self.assertEqual(report.require("operation_status"), "REFUSED")
                self.assertEqual(report.require("failed_stage"), "preservation_requirement")
                self.assertFalse(published.exists())
                self.assertEqual(original.read_bytes(), b"unchanged")
                build.assert_not_called()
                authored.write.assert_not_called()

    def test_incomplete_dictionary_is_reported_without_blocking_extraction(self):
        with temporary_directory() as root:
            original = root / "original.dra"
            original.write_bytes(b"unchanged native input")
            state = root / "state"
            published = root / "published"
            result = self._run_fake_normal_extraction(original, published, state, sources())

            self.assertEqual(result.root, published.resolve())
            self.assertTrue((published / "footprint.toml").is_file())
            self.assertEqual(original.read_bytes(), b"unchanged native input")
            report = load(next((state / "extraction-reports").glob("*.toml")))
            self.assertEqual(report.require("operation_status"), "SUCCEEDED")
            self.assertTrue(report.require("canonical_source_published"))
            self.assertEqual(
                report.require("hidden_unused_property_dictionary_completeness"),
                "NOT_GUARANTEED",
            )
            self.assertFalse(report.require("full_fidelity_claimed"))

    def test_requested_unit_conversion_refuses_before_loss_or_publication(self):
        with temporary_directory() as root:
            original = root / "original.dra"
            original.write_bytes(b"unchanged native input")
            state = root / "state"
            published = root / "published"
            report_path = root / "reports/conversion.toml"
            canonical = Sources.empty(
                EntityId("footprint:conversion-test"), "Conversion test", Units("mil", 5)
            )
            decoded = Decoded(canonical, (), ())
            observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
            runtime = Mock()
            with (
                patch("plaineda.native.allegro.extraction.observe", return_value=observed),
                patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
                patch("plaineda.native.allegro.extraction.build") as build,
                self.assertRaises(PlainEDAError) as caught,
            ):
                extract(original, published, state, runtime, report_output=report_path)

            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_ACCURACY_NOT_CERTIFIED")
            self.assertFalse(published.exists())
            self.assertEqual(original.read_bytes(), b"unchanged native input")
            build.assert_not_called()
            report = load(report_path)
            self.assertEqual(report.require("operation_status"), "REFUSED")
            self.assertEqual(report.require("observed_units"), "mil")
            self.assertEqual(report.require("observed_accuracy"), 5)
            self.assertTrue(report.require("source_accuracy_preserved"))
            self.assertFalse(report.require("quantization_applied"))
            self.assertFalse(report.require("canonical_source_published"))

    def test_unrelated_native_failure_remains_refused_after_dictionary_gap(self):
        with temporary_directory() as root:
            original = root / "original.dra"
            original.write_bytes(b"unchanged native input")
            state = root / "state"
            published = root / "published"
            report_path = root / "reports/conversion.toml"
            canonical = Sources.empty(
                EntityId("footprint:conversion-test"), "Conversion test", Units("mm", 4)
            )
            decoded = Decoded(canonical, (), ())
            observed = Observation("root", ("SYMBOL", "PACKAGE"), (), (), ())
            runtime = Mock()
            runtime.run.side_effect = PlainEDAError(
                "INJECTED_FACTORY_FAILURE", "Unrelated native factory failure."
            )
            with (
                patch("plaineda.native.allegro.extraction.observe", return_value=observed),
                patch("plaineda.native.allegro.extraction._decode", return_value=decoded),
                patch("plaineda.native.allegro.extraction._require_certified_target"),
                self.assertRaises(PlainEDAError) as caught,
            ):
                extract(
                    original,
                    published,
                    state,
                    runtime,
                    unit="in",
                    accuracy=2,
                    report_output=report_path,
                )
            self.assertEqual(caught.exception.diagnostic.code, "INJECTED_FACTORY_FAILURE")
            self.assertFalse(published.exists())
            self.assertEqual(original.read_bytes(), b"unchanged native input")
            report = load(report_path)
            self.assertEqual(report.require("operation_status"), "REFUSED")
            self.assertEqual(report.require("error_code"), "INJECTED_FACTORY_FAILURE")
            self.assertEqual(
                report.require("hidden_unused_property_dictionary_completeness"),
                "NOT_GUARANTEED",
            )
            self.assertFalse(report.require("full_fidelity_claimed"))
            self.assertFalse(report.require("canonical_source_published"))
