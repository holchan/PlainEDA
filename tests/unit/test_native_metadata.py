"""Native identity metadata is bounded, authenticated and cannot own live geometry."""

import base64
import sys
import unittest
import zlib
from dataclasses import replace
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json, read_json, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Kind
from plaineda.footprint.display import LayerStyle
from plaineda.footprint.parameters import Display
from plaineda.native.allegro import curves, layer_state, metadata
from plaineda.native.allegro.observation import Observation
from tests.fixtures.native_legacy_state import (
    encode_legacy_state,
    legacy_curve_carrier,
    split_legacy_state,
)


class NativeMetadataTests(unittest.TestCase):
    def test_large_identity_membership_catalog_remains_complete_and_bounded(self):
        members = tuple(
            metadata.ArtworkMember(EntityId("entity:" + str(uuid5(NAMESPACE_URL, f"member-{i}"))))
            for i in range(30_000)
        )
        frame = replace(
            self.frame,
            catalog=replace(
                self.frame.catalog,
                artworks=(metadata.ArtworkIdentity(EntityId("artwork:large"), members),),
            ),
        )
        encoded = encode_legacy_state(frame)
        self.assertGreater(len(encoded), 500_000)
        self.assertLess(len(encoded), metadata.MAX_BYTES)
        attachments = split_legacy_state(encoded)
        self.assertGreater(len(attachments), 2)
        acquired = dict(attachments)
        observed = replace(
            self.observation(acquired[metadata.ATTACHMENT]),
            inventory=(
                ("plaineda_state", acquired[metadata.ATTACHMENT]),
                ("plaineda_state_parts", attachments[:-1]),
            ),
        )
        self.assertEqual(metadata.read(observed), frame)
        self.assertEqual(metadata.owned_names(observed), frozenset(acquired))

    def setUp(self):
        self.frame = metadata.Frame(
            metadata.Catalog(
                EntityId("footprint:example"),
                'Readable Ω package "one"',
                (
                    metadata.ArtworkIdentity(
                        EntityId("artwork:one"),
                        (metadata.ArtworkMember(EntityId("entity:line"), Kind.LINE),),
                    ),
                ),
                (("PAD_ONE", EntityId("padstack:one")),),
                (EntityId("pin:one"),),
                (EntityId("text:one"),),
                ((0, EntityId("textblock:one")),),
            ),
            legacy_curve_carrier((), Units("mm", 4)),
        )
        self.encoded = encode_legacy_state(self.frame)

    def observation(self, value):
        return Observation("root", ("SYMBOL", "PACKAGE"), (), (), (), (("plaineda_state", value),))

    def test_unicode_identity_catalog_survives_an_ascii_deterministic_frame(self):
        self.assertTrue(self.encoded.isascii())
        self.assertEqual(encode_legacy_state(self.frame), self.encoded)
        self.assertEqual(metadata.read(self.observation(self.encoded)), self.frame)
        self.assertEqual(
            curves.read(self.observation(self.encoded), Units("mm", 4)), self.frame.curves
        )
        self.assertIsNone(metadata.read(self.observation(None)))
        with self.assertRaises(PlainEDAError):
            curves.read(
                Observation(
                    "root",
                    ("SYMBOL", "PACKAGE"),
                    (),
                    (),
                    (),
                    (
                        ("plaineda_state", self.encoded),
                        ("exact_curves", canonical_json(self.frame.curves)),
                    ),
                ),
                Units("mm", 4),
            )

    def test_property_presence_keys_preserve_the_artifact_anchor_and_contain_no_values(self):
        frame = replace(
            self.frame,
            catalog=replace(
                self.frame.catalog, property_presence=(("design", "MECH_PIN_TO_CONDUCTOR_SPACING"),)
            ),
        )
        self.assertEqual(metadata.read(self.observation(encode_legacy_state(frame))), frame)
        for invalid in (
            frame.catalog.document().with_field("property_presence", (("design", "ONE", 1),)),
            frame.catalog.document().with_field(
                "property_presence", (("design", "ONE"), ("design", "one"))
            ),
            frame.catalog.document().with_field(
                "property_presence", (("design", "PLAINEDA_FORBIDDEN"),)
            ),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(PlainEDAError):
                metadata.Catalog.read(invalid)

    def test_corrupt_lengths_payload_hash_flags_and_trailing_compression_fail(self):
        envelope = table(read_json(self.encoded))
        stored = base64.b64decode(envelope.require("payload"))
        cases = (
            envelope.with_field("version", True),
            envelope.with_field("version", 2),
            envelope.with_field("flags", "unknown"),
            envelope.with_field("raw_length", 1),
            envelope.with_field("stored_length", len(stored) + 1),
            envelope.with_field("sha256", "0" * 64),
            envelope.with_field("sha256", "Ω" * 64),
            envelope.with_field("payload", "invalid!"),
            envelope.with_field("payload", base64.b64encode(stored + b"extra").decode()).with_field(
                "stored_length", len(stored) + 5
            ),
            envelope.with_field("raw_length", metadata.MAX_RAW_BYTES + 1),
        )
        for invalid in cases:
            with self.subTest(invalid=invalid), self.assertRaises(PlainEDAError):
                metadata.read(self.observation(canonical_json(invalid)))
        bomb = zlib.compress(b"x" * 10_000)
        with self.assertRaises(PlainEDAError):
            metadata.read(
                self.observation(
                    canonical_json(
                        envelope.with_field("payload", base64.b64encode(bomb).decode())
                        .with_field("stored_length", len(bomb))
                        .with_field("raw_length", 1)
                    )
                )
            )

    def test_step_catalog_contains_only_label_to_identity_aliases(self):
        frame = replace(
            self.frame,
            catalog=replace(self.frame.catalog, step_models=(("primary", EntityId("model:body")),)),
        )
        self.assertEqual(metadata.read(self.observation(encode_legacy_state(frame))), frame)
        for rows in (
            (("secondary", "model:body"),),
            (("primary", "model:body", "cached.step"),),
            (("primary", "model:body"), ("primary", "model:other")),
            (("primary", "entity:line"),),
            (("primary", "model:primary"),),
        ):
            with self.subTest(rows=rows), self.assertRaises(PlainEDAError):
                metadata.Catalog.read(frame.catalog.document().with_field("step_models", rows))

    def test_layer_witness_keeps_only_equal_default_presence_without_values(self):
        default = layer_state.profile().style("ETCH/TOP")
        display = Display(
            layers=(("ETCH/TOP", LayerStyle(default.color, 15, default.visible)),),
            palette=layer_state.profile().palette,
        )
        presence = layer_state.presence(display)
        self.assertEqual(presence, (("ETCH/TOP", ("color", "visible")),))
        frame = replace(
            self.frame,
            catalog=replace(
                self.frame.catalog,
                layer_presence=presence,
                palette_present=layer_state.palette_presence(display),
            ),
        )
        self.assertEqual(metadata.read(self.observation(encode_legacy_state(frame))), frame)
        for rows in (
            (("ETCH/TOP", ("color",), 57),),
            (("ETCH/TOP", ("color", "color")),),
            (("ETCH/TOP", ("color",)), ("etch/top", ("visible",))),
            (("ETCH/TOP", ("cached_rgb",)),),
            (("ETCH/TOP", ()),),
            (("TOP", ("color",)),),
        ):
            with self.subTest(rows=rows), self.assertRaises(PlainEDAError):
                metadata.Catalog.read(frame.catalog.document().with_field("layer_presence", rows))
        for value in (False, 1, "true", (1, 2, 3)):
            with self.subTest(value=value), self.assertRaises(PlainEDAError):
                metadata.Catalog.read(frame.catalog.document().with_field("palette_present", value))

    def test_unknown_fields_duplicate_ids_and_fractional_block_indices_fail(self):
        data = self.frame.catalog.document()
        for invalid in (
            data.with_field("source_dra", "hidden.dra"),
            data.with_field("pins", ("entity:line",)),
            data.with_field("text_blocks", ((0.5, "textblock:new"),)),
            data.with_field("text_blocks", ((0, "textblock:a"), (0, "textblock:b"))),
            data.with_field("padstacks", (("one", "padstack:a"), ("ONE", "padstack:b"))),
            data.with_field("name", "\n"),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(PlainEDAError):
                metadata.Catalog.read(invalid)


if __name__ == "__main__":
    unittest.main()
