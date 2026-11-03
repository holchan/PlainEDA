"""Adversarial checks for the isolated DRA dictionary research reader."""

import hashlib
import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from dra_property_dictionary_probe import analyze_corpus, parse_bytes, parse_file  # noqa: E402

from tests.support import temporary_directory  # noqa: E402

HEADER = bytes.fromhex("00001500030000000200000003000000")
SOURCE_BUILT_HEADER = bytes.fromhex("00011600030000000200000003000000")
TRAILER = b"allegro 25.1 S010 - 11/23/2025\x00\x00"


def make_dra(names: tuple[str, ...] | None, *, extra_section: bool = False) -> bytearray:
    data = bytearray(HEADER + bytes(112))
    if names is not None:
        sections = 2 if extra_section else 1
        for _ in range(sections):
            data += struct.pack("<5I", 25, len(names), len(names) - 1, 0, 0)
            for name in names:
                encoded = name.encode("ascii")
                data += (encoded + b"\x00").ljust(32, b"\x00") + bytes(76)
    data += bytes(64) + TRAILER
    struct.pack_into("<Q", data, 32, len(data))
    return data


class DRAPropertyDictionaryProbeTests(unittest.TestCase):
    def test_recovers_visible_and_hidden_names_without_name_input(self):
        data = make_dra(("VISIBLE", "HIDDEN_USED", "HIDDEN_UNUSED"))
        before = hashlib.sha256(data).hexdigest()
        result = parse_bytes(data)
        self.assertEqual(result.status, "RECOGNIZED_COMPLETE")
        self.assertEqual(result.names, ("VISIBLE", "HIDDEN_USED", "HIDDEN_UNUSED"))
        self.assertEqual(result.declared_count, result.decoded_count)
        self.assertIn("whole-dictionary completeness remains unproved", result.reason)
        self.assertEqual(hashlib.sha256(data).hexdigest(), before)

    def test_absent_section_is_uncertain_not_empty(self):
        result = parse_bytes(make_dra(None))
        self.assertEqual(result.status, "RECOGNIZED_UNCERTAIN")
        self.assertEqual(result.names, ())

    def test_observed_source_built_envelope_variant_uses_same_bounded_section_reader(self):
        data = make_dra(("PEDA_UNUSED", "PEDA_OTHER"))
        data[:16] = SOURCE_BUILT_HEADER
        result = parse_bytes(data)
        self.assertEqual(result.status, "RECOGNIZED_COMPLETE")
        self.assertEqual(result.names, ("PEDA_UNUSED", "PEDA_OTHER"))
        self.assertIn("whole-dictionary completeness remains unproved", result.reason)

    def test_multiple_structurally_matching_sections_are_ambiguous(self):
        self.assertEqual(
            parse_bytes(make_dra(("ONE",), extra_section=True)).status,
            "RECOGNIZED_UNCERTAIN",
        )

    def test_corrupted_count_and_truncated_file_refuse(self):
        data = make_dra(("ONE", "TWO"))
        section = 128
        struct.pack_into("<I", data, section + 4, 3)
        self.assertEqual(parse_bytes(data).status, "MALFORMED")
        truncated = make_dra(("ONE", "TWO"))[:-20]
        self.assertEqual(parse_bytes(truncated).status, "MALFORMED")
        out_of_bounds = make_dra(("ONE",))
        struct.pack_into("<2I", out_of_bounds, section + 4, 2, 1)
        self.assertEqual(parse_bytes(out_of_bounds).status, "MALFORMED")

    def test_size_header_corruption_refuses(self):
        data = make_dra(("ONE",))
        struct.pack_into("<Q", data, 32, len(data) + 108)
        self.assertEqual(parse_bytes(data).status, "MALFORMED")

    def test_bad_names_and_padding_refuse(self):
        original = make_dra(("ONE", "TWO"))
        duplicate = bytearray(original)
        duplicate[128 + 20 + 108 : 128 + 20 + 108 + 4] = b"ONE\x00"
        self.assertEqual(parse_bytes(duplicate).status, "MALFORMED")
        invalid = bytearray(original)
        invalid[128 + 20] = 0xFF
        self.assertEqual(parse_bytes(invalid).status, "MALFORMED")
        padding = bytearray(original)
        padding[128 + 20 + 10] = ord("X")
        self.assertEqual(parse_bytes(padding).status, "MALFORMED")
        unterminated = bytearray(original)
        unterminated[128 + 20 : 128 + 20 + 32] = b"A" * 32
        self.assertEqual(parse_bytes(unterminated).status, "MALFORMED")
        empty = bytearray(original)
        empty[128 + 20 : 128 + 20 + 32] = bytes(32)
        self.assertEqual(parse_bytes(empty).status, "MALFORMED")

    def test_name_length_is_bounded_by_observed_field(self):
        self.assertEqual(parse_bytes(make_dra(("X" * 31,))).names, ("X" * 31,))
        self.assertEqual(parse_bytes(make_dra(("X" * 32,))).status, "MALFORMED")

    def test_unknown_envelopes_refuse_without_guessing(self):
        data = make_dra(("ONE",))
        data[0] = 1
        self.assertEqual(parse_bytes(data).status, "UNRECOGNIZED")
        data = make_dra(("ONE",))
        data[-8] = ord("X")
        self.assertEqual(parse_bytes(data).status, "UNRECOGNIZED")

    def test_corpus_deduplicates_by_bytes_and_never_modifies_input(self):
        with temporary_directory() as root:
            first = root / "first.dra"
            second = root / "second.dra"
            third = root / "third.dra"
            data = make_dra(("ONE",))
            first.write_bytes(data)
            second.write_bytes(data)
            third.write_bytes(make_dra(None))
            before = hashlib.sha256(first.read_bytes()).hexdigest()
            summary = analyze_corpus(root, include_manifest=True)
            self.assertEqual(summary["files_read"], 3)
            self.assertEqual(summary["unique_sha256"], 2)
            self.assertEqual(summary["duplicate_copies"], 1)
            self.assertEqual(len(summary["unique_files"]), 2)
            self.assertEqual(summary["unique_statuses"]["RECOGNIZED_COMPLETE"], 1)
            self.assertEqual(parse_file(first).names, ("ONE",))
            self.assertEqual(hashlib.sha256(first.read_bytes()).hexdigest(), before)


if __name__ == "__main__":
    unittest.main()
