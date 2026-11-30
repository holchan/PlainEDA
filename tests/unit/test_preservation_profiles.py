"""Foreign payload and aggregate ownership rules fail closed on real unknown members."""

import hashlib
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import EntityId
from plaineda.native.allegro import foreign_attachments, layer_state, preservation
from plaineda.native.allegro.attachment_reader import Attachment
from plaineda.native.allegro.extraction import QuickViewJsonProof
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from plaineda.native.allegro.source_reader import Decoded
from tests.fixtures.pad_masters import sources
from tests.support import temporary_directory


class PreservationProfileTests(unittest.TestCase):
    def test_quickview_reconstruction_requires_bound_bytes_and_metadata(self):
        observed = self.observation()
        payload = b'{"rows":[{"text":"Name: input"}]}'
        observed = replace(
            observed,
            inventory=tuple(
                (name, ("_QuickViewJson",) if name == "attachments" else value)
                for name, value in observed.inventory
            ),
        )
        decoded = Decoded(sources(), ((EntityId("net:known"), "net"),), ())
        with temporary_directory() as directory:
            path = directory / "quickview.bin"
            path.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            attachment = Attachment(
                "_QuickViewJson", 3, False, len(payload), len(payload), digest, path
            )
            proof = QuickViewJsonProof(
                "source-snapshot",
                decoded.sources.id,
                decoded.sources.name,
                decoded.sources.units,
                observed.design_type,
                digest,
                digest,
                attachment.revision,
                attachment.protected,
                "ordinary-save",
            )
            with patch(
                "plaineda.native.allegro.automatic_keepouts.verify",
                return_value=SimpleNamespace(members=()),
            ):
                accepted = preservation.audit(
                    observed,
                    decoded,
                    observed,
                    (attachment,),
                    (),
                    quickview_json_reconstruction=proof,
                    source_digest="source-snapshot",
                )
                for changed in (
                    replace(attachment, protected=True),
                    replace(attachment, revision=attachment.revision + 1),
                ):
                    with self.subTest(revision=changed.revision, protected=changed.protected):
                        rejected = preservation.audit(
                            observed,
                            decoded,
                            observed,
                            (changed,),
                            (),
                            quickview_json_reconstruction=proof,
                            source_digest="source-snapshot",
                        )
                        rejected_row = next(
                            row for row in rejected.surfaces
                            if row.name == "attachment._QuickViewJson"
                        )
                        self.assertIs(
                            rejected_row.classification, preservation.Classification.UNSUPPORTED,
                        )
                unknown = replace(attachment, name="AuthoredPayload")
                unknown_observed = replace(
                    observed,
                    inventory=tuple(
                        (name, ("_QuickViewJson", unknown.name) if name == "attachments" else value)
                        for name, value in observed.inventory
                    ),
                )
                with_unknown = preservation.audit(
                    unknown_observed,
                    decoded,
                    observed,
                    (attachment, unknown),
                    (),
                    quickview_json_reconstruction=proof,
                    source_digest="source-snapshot",
                )
        accepted_row = next(
            row for row in accepted.surfaces if row.name == "attachment._QuickViewJson"
        )
        self.assertIs(accepted_row.classification, preservation.Classification.DERIVED)
        unknown_rows = {row.name: row for row in with_unknown.surfaces}
        self.assertIs(
            unknown_rows["attachment._QuickViewJson"].classification,
            preservation.Classification.DERIVED,
        )
        self.assertIs(
            unknown_rows["attachment.AuthoredPayload"].classification,
            preservation.Classification.UNSUPPORTED,
        )
        with self.assertRaises(PlainEDAError):
            with_unknown.require()

    def test_last_save_provenance_has_bounded_complete_vendor_grammar(self):
        for payload in (
            b"allegro 25.1 S010 - 10/15/2026",
            b"dbdoctor 23.1 S - 4/5/2025",
            b"dump_libraries 25.1 S010 - 11/23/2025",
            b"sym_3d_update 25.1 S010 - 11/23/2025",
            b"allegro 16.6 S016 - 2/29/2024\r\n",
            b"dump_libraries 24.1 P001 - 9/4/2024",
        ):
            self.assertTrue(foreign_attachments.last_save_provenance(payload))
        for payload in (
            b"authored_tool 25.1 S010 - 11/23/2025",
            b"localdoctor 23.1 S - 4/5/2025",
            b"dbdoctor 23.1 S - 2/30/2025",
            b"dbdoctor 23.1 P - 4/5/2025",
            b"dbdoctor 23.1 S - 4/5/2025\nauthored payload",
            b"dump_libraries 24.1 X001 - 9/4/2024",
            b"dump_libraries 24.1 P001 - 2/29/2025",
            b"dump_libraries 24.1 P001 - 9/4/2024\0",
            b"dump_libraries 24.1 P001 - 9/4/2024\nauthored payload",
            b"dump_libraries 25.1 S010 - 2/29/2025",
            b"dump_libraries 25.1 S010 - 13/1/2025",
            b"dump_libraries 25.1 S010 - 11/23/2025\0",
            b"allegro 25.1 S010 - 10/15/2026\nauthored payload",
            b"sym_3d_update 25.1 S010 - 11/23/2025\0",
            b"sym_3d_update 25.1 S010 - 11/23/2025\nauthored payload",
            b"allegro " + b"2" * 200,
        ):
            self.assertFalse(foreign_attachments.last_save_provenance(payload))

    def test_dbdoctor_last_save_attachment_is_classified_as_ephemeral(self):
        observed = self.observation()
        observed = replace(
            observed,
            inventory=tuple(
                (
                    name,
                    ("ALLEGRO_DESIGN_WAS_LAST_SAVED",) if name == "attachments" else value,
                )
                for name, value in observed.inventory
            ),
        )
        payload = b"dbdoctor 23.1 S - 4/5/2025"
        with temporary_directory() as directory:
            path = directory / "attachment.bin"
            path.write_bytes(payload)
            attachment = Attachment(
                "ALLEGRO_DESIGN_WAS_LAST_SAVED",
                1,
                False,
                len(payload),
                len(payload),
                "fixture-hash",
                path,
            )
            decoded = Decoded(sources(), ((EntityId("net:known"), "net"),), ())
            with patch(
                "plaineda.native.allegro.automatic_keepouts.verify",
                return_value=SimpleNamespace(members=()),
            ):
                result = preservation.audit(observed, decoded, observed, (attachment,), ())
        classified = next(
            row for row in result.surfaces if row.name == "attachment.ALLEGRO_DESIGN_WAS_LAST_SAVED"
        )
        self.assertIs(classified.classification, preservation.Classification.EPHEMERAL)
        self.assertEqual(classified.reason, "Native last-save release/date provenance.")

    def test_legacy_quickview_graph_requires_a_verified_native_regeneration(self):
        observed = self.observation()
        observed = replace(
            observed,
            inventory=tuple(
                (name, ("_QuickViewGraph",) if name == "attachments" else value)
                for name, value in observed.inventory
            ),
        )
        decoded = Decoded(sources(), ((EntityId("net:known"), "net"),), ())
        with temporary_directory() as directory:
            path = directory / "attachment.bin"
            path.write_bytes(b"legacy graph payload")
            attachment = Attachment(
                "_QuickViewGraph",
                1,
                False,
                len(b"legacy graph payload"),
                len(b"legacy graph payload"),
                "fixture-hash",
                path,
            )
            with patch(
                "plaineda.native.allegro.automatic_keepouts.verify",
                return_value=SimpleNamespace(members=()),
            ):
                unproven = preservation.audit(observed, decoded, observed, (attachment,), ())
                proven = preservation.audit(
                    observed,
                    decoded,
                    observed,
                    (attachment,),
                    (),
                    quickview_graph_regenerated=True,
                )
        unproven_graph = next(
            row for row in unproven.surfaces if row.name == "attachment._QuickViewGraph"
        )
        proven_graph = next(
            row for row in proven.surfaces if row.name == "attachment._QuickViewGraph"
        )
        self.assertIs(unproven_graph.classification, preservation.Classification.UNSUPPORTED)
        self.assertIs(proven_graph.classification, preservation.Classification.DERIVED)

    def observation(self):
        def item(locator, **fields):
            return NativeObject(locator, Fields(tuple(sorted(fields.items()))), None)

        return Observation(
            "root",
            ("SYMBOL", "PACKAGE"),
            (
                item("root", objType="design", drcs=None),
                item("net", objType="net", branches=(Foreign("branch"),)),
                item("branch", objType="branch", children=(Foreign("via"),), parent=Foreign("net")),
                item("via", objType="via", parent=Foreign("branch")),
            ),
            (
                (
                    "paramLayerGroup",
                    Fields(
                        (
                            ("groupMembers", None),
                            ("nChildren", 0),
                            ("objType", "paramLayerGroup"),
                        )
                    ),
                ),
            ),
            (Foreign("net"), Foreign("via")),
            (
                ("step_mappings", (None, None, None)),
                ("attachments", None),
                ("layers", ()),
                (
                    "layer_palette",
                    (
                        layer_state.profile().palette.background,
                        layer_state.profile().palette.colors,
                        len(layer_state.profile().palette.colors),
                        layer_state.profile().patterns,
                    ),
                ),
            ),
        )

    def test_named_net_ownership_cannot_swallow_an_unmodeled_via(self):
        observed = self.observation()
        decoded = Decoded(sources(), ((EntityId("net:known"), "net"),), ())
        with patch(
            "plaineda.native.allegro.automatic_keepouts.verify",
            return_value=SimpleNamespace(members=()),
        ):
            audit = preservation.audit(observed, decoded, observed, (), ())
            self.assertEqual(
                {
                    row.name
                    for row in audit.surfaces
                    if row.classification is preservation.Classification.UNSUPPORTED
                },
                {"object.net", "object.via", "via.instance_geometry"},
            )
            with self.assertRaises(PlainEDAError) as caught:
                audit.require()
            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_PRESERVATION_UNAVAILABLE")
            covered = replace(
                decoded, locators=decoded.locators + ((EntityId("via:modeled"), "via"),)
            )
            self.assertEqual(
                {
                    row.name
                    for row in preservation.audit(observed, covered, observed, (), ()).surfaces
                    if row.classification is preservation.Classification.UNSUPPORTED
                },
                {"via.instance_geometry"},
            )

    def test_matching_quickview_does_not_cover_missing_native_owner(self):
        observed = self.observation()
        observed = replace(
            observed,
            inventory=tuple(
                (name, ("_QuickViewJson",) if name == "attachments" else value)
                for name, value in observed.inventory
            ),
        )
        decoded = Decoded(sources(), ((EntityId("net:known"), "net"),), ())
        with temporary_directory() as directory:
            path = directory / "preview.json"
            path.write_bytes(b"same preview bytes")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            attachment = Attachment(
                "_QuickViewJson", 0, True, path.stat().st_size, path.stat().st_size, digest, path
            )
            proof = QuickViewJsonProof(
                "native-source",
                decoded.sources.id,
                decoded.sources.name,
                decoded.sources.units,
                observed.design_type,
                digest,
                digest,
                attachment.revision,
                attachment.protected,
                "source-build",
            )
            with patch(
                "plaineda.native.allegro.automatic_keepouts.verify",
                return_value=SimpleNamespace(members=()),
            ):
                audit = preservation.audit(
                    observed,
                    decoded,
                    observed,
                    (attachment,),
                    (),
                    quickview_json_reconstruction=proof,
                    source_digest="native-source",
                )
        rows = {row.name: row for row in audit.surfaces}
        self.assertIs(
            rows["attachment._QuickViewJson"].classification,
            preservation.Classification.DERIVED,
        )
        self.assertIs(rows["object.via"].classification, preservation.Classification.UNSUPPORTED)
        with self.assertRaises(PlainEDAError) as caught:
            audit.require()
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_PRESERVATION_UNAVAILABLE")
        self.assertIn(
            caught.exception.diagnostic.location,
            {"object.via", "via.instance_geometry"},
        )

    def test_public_audit_requires_complete_live_palette_acquisition(self):
        observed = self.observation()
        observed = replace(
            observed,
            selected=(),
            inventory=tuple(item for item in observed.inventory if item[0] != "layer_palette"),
        )
        with patch(
            "plaineda.native.allegro.automatic_keepouts.verify",
            return_value=SimpleNamespace(members=()),
        ):
            audit = preservation.audit(observed, Decoded(sources(), (), ()), observed, (), ())
        self.assertIs(
            next(row for row in audit.surfaces if row.name == "display.palette").classification,
            preservation.Classification.UNSUPPORTED,
        )
