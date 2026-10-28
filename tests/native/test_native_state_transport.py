"""Real Native attachment limits and independent multipart save/reopen."""

import os
import sys
import unittest
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.values import EntityId, Units
from plaineda.native.allegro import metadata
from plaineda.native.allegro.observation import observe
from plaineda.native.allegro.runtime import Runtime
from tests.fixtures.native_legacy_state import (
    encode_legacy_state,
    legacy_attachment_plan,
    legacy_curve_carrier,
    split_legacy_state,
)


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class NativeStateTransportTests(unittest.TestCase):
    def test_large_identity_frame_is_complete_after_independent_native_reopen(self):
        base = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = base / uuid4().hex[:8]
        root.mkdir(parents=True)
        print(f"Native state transport evidence: {root}", flush=True)
        members = tuple(
            metadata.ArtworkMember(EntityId("entity:" + str(uuid5(NAMESPACE_URL, f"member-{i}"))))
            for i in range(250_000)
        )
        expected = metadata.Frame(
            metadata.Catalog(
                EntityId("footprint:transport"),
                "Transport",
                artworks=(metadata.ArtworkIdentity(EntityId("artwork:large"), members),),
                padstacks=(), pins=(), texts=(), text_blocks=(),
            ),
            legacy_curve_carrier((), Units("mil", 2)),
        )
        bundle = split_legacy_state(encode_legacy_state(expected))
        self.assertGreater(len(bundle), 2)
        code = "\n".join(
            (
                *legacy_attachment_plan(expected),
                '(unless (axlSaveDesign ?design "result.dra" ?noMru t ?noConfirm t) '
                '(error "SAVE_FAILED"))',
            )
        )
        runtime = Runtime.discover(timeout=120)
        runtime.run(
            root / "writer",
            code,
            new_name="state_transport",
            required=("axlCreateAttachment", "axlDBControl", "axlSaveDesign", "axlKillDesign"),
        )
        observed = observe(root / "writer/result.dra", root / "observer", runtime)
        self.assertEqual(metadata.read(observed), expected)
        self.assertEqual(metadata.owned_names(observed), frozenset(name for name, _ in bundle))
