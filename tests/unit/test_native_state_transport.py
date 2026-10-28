"""Native metadata parts are bounded, complete, uniquely named and independently hashed."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json, read_json, table
from plaineda.native.allegro import state_transport as transport
from tests.fixtures.native_legacy_state import split_legacy_state


class NativeStateTransportTests(unittest.TestCase):
    def setUp(self):
        self.serialized = "x" * (transport.PART_BYTES + 37)
        bundle = split_legacy_state(self.serialized)
        self.parts, self.main = bundle[:-1], bundle[-1][1]

    def test_bounded_parts_reassemble_independently_of_native_enumeration_order(self):
        self.assertEqual(transport.resolve(self.main, tuple(reversed(self.parts))), self.serialized)
        self.assertTrue(all(len(payload) <= transport.PART_BYTES for _, payload in self.parts))
        self.assertEqual(split_legacy_state('{"legacy":1}'), ((transport.NAME, '{"legacy":1}'),))
        self.assertEqual(transport.resolve('{"legacy":1}', None), '{"legacy":1}')
        self.assertIsNone(transport.resolve(None, None))

    def test_partial_duplicate_changed_oversized_renamed_or_orphaned_parts_are_refused(self):
        first, last = self.parts
        for acquired in (
            (),
            self.parts[:-1],
            (*self.parts, first),
            ((first[0], first[1][:-1]), last),
            ((first[0], first[1] + "x"), last),
            ((first[0], "y" + first[1][1:]), last),
            ((first[0], "\u03a9" + first[1][1:]), last),
            ((first[0] + "-renamed", first[1]), last),
        ):
            with (
                self.subTest(names=tuple(name for name, _ in acquired)),
                self.assertRaises(PlainEDAError),
            ):
                transport.resolve(self.main, acquired)
        for main in (None, '{"legacy":1}'):
            with self.assertRaises(PlainEDAError):
                transport.resolve(main, self.parts)

    def test_manifest_membership_order_sizes_and_hash_are_authenticated(self):
        header = table(read_json(self.main))
        declared = header.require("parts")
        self.assertIsInstance(declared, tuple)
        for altered in (
            header.with_field("bytes", True),
            header.with_field("bytes", transport.MAX_BYTES + 1),
            header.with_field("sha256", "0" * 64),
            header.with_field("parts", tuple(reversed(declared))),
            header.with_field("parts", declared[:1]),
            header.with_field("extra", 1),
        ):
            with self.assertRaises(PlainEDAError):
                transport.resolve(canonical_json(altered), self.parts)

    def test_full_budget_preserves_all_parts_and_rejects_one_extra_byte(self):
        payload = "z" * transport.MAX_BYTES
        bundle = split_legacy_state(payload)
        self.assertEqual(len(bundle) - 1, transport.MAX_PARTS)
        self.assertEqual(transport.resolve(bundle[-1][1], tuple(reversed(bundle[:-1]))), payload)
        with self.assertRaises(PlainEDAError):
            split_legacy_state(payload + "z")


if __name__ == "__main__":
    unittest.main()
