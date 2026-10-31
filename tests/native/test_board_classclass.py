"""One opt-in Allegro oracle for the global Board Spacing Class-Class owner."""

import json
import os
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from uuid import uuid4

from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import blank, from_data, load, write_source
from plaineda.core.constraints import ConstraintRule, CSet
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from tests.native.test_board import retire

ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class NativeBoardClassClassTests(unittest.TestCase):
    def assert_same_native_owner(self, path: Path, directory: Path, runtime: Runtime) -> None:
        original_digest = content_digest(path)
        code = """
(setq pedaClassPairs (axlCnsClassTableFind 'classClass))
(unless (equal (length pedaClassPairs) 1) (error "CLASS_PAIR_CARDINALITY"))
(setq pedaForward (axlCnsClassTableSeek "CLASS_A" "CLASS_B" nil))
(setq pedaReverse (axlCnsClassTableSeek "CLASS_B" "CLASS_A" nil))
(unless (and pedaForward pedaReverse (eq pedaForward pedaReverse))
 (error "CLASS_PAIR_REVERSE_SEEK_NOT_SAME_OWNER"))
(setq pedaCreated (axlCnsClassTableCreate "CLASS_B" "CLASS_A" nil 'spacing "CLEARANCE"))
(unless (and pedaCreated (eq pedaForward pedaCreated))
 (error "CLASS_PAIR_REVERSED_CREATE_NOT_SAME_OWNER"))
(unless (equal (length (axlCnsClassTableFind 'classClass)) 1)
 (error "CLASS_PAIR_REVERSED_CREATE_ADDED_OWNER"))
(unless (or
 (and (equal pedaForward->netclass1->name "CLASS_A")
      (equal pedaForward->netclass2->name "CLASS_B"))
 (and (equal pedaForward->netclass1->name "CLASS_B")
      (equal pedaForward->netclass2->name "CLASS_A")))
 (error "CLASS_PAIR_ENDPOINTS_MISMATCH"))
(unless (and (not pedaForward->region)
             (not pedaForward->physical)
             (equal pedaForward->spacing "CLEARANCE")
             (not pedaForward->sameNet))
 (error "CLASS_PAIR_NATIVE_OWNER_MISMATCH"))
"""
        runtime.run(
            directory,
            code,
            source=path,
            required=(
                *BASE_FUNCTIONS,
                "axlCnsClassTableFind",
                "axlCnsClassTableSeek",
                "axlCnsClassTableCreate",
            ),
        )
        self.assertEqual(content_digest(path), original_digest)

    def assert_same_native_self_owner(self, path: Path, directory: Path, runtime: Runtime) -> None:
        original_digest = content_digest(path)
        code = """
(setq pedaClassPairs (axlCnsClassTableFind 'classClass))
(unless (equal (length pedaClassPairs) 1) (error "CLASS_PAIR_CARDINALITY"))
(setq pedaForward (axlCnsClassTableSeek "CLASS_A" "CLASS_A" nil))
(unless pedaForward (error "CLASS_PAIR_SELF_SEEK_FAILED"))
(setq pedaCreated (axlCnsClassTableCreate "CLASS_A" "CLASS_A" nil 'spacing "CLEARANCE"))
(unless (and pedaCreated (eq pedaForward pedaCreated))
 (error "CLASS_PAIR_SELF_CREATE_NOT_SAME_OWNER"))
(unless (equal (length (axlCnsClassTableFind 'classClass)) 1)
 (error "CLASS_PAIR_SELF_CREATE_ADDED_OWNER"))
(unless (and (equal pedaForward->netclass1->name "CLASS_A")
             (equal pedaForward->netclass2->name "CLASS_A"))
 (error "CLASS_PAIR_SELF_ENDPOINTS_MISMATCH"))
(unless (and (not pedaForward->region)
             (not pedaForward->physical)
             (equal pedaForward->spacing "CLEARANCE")
             (not pedaForward->sameNet))
 (error "CLASS_PAIR_SELF_NATIVE_OWNER_MISMATCH"))
"""
        runtime.run(
            directory,
            code,
            source=path,
            required=(
                *BASE_FUNCTIONS,
                "axlCnsClassTableFind",
                "axlCnsClassTableSeek",
                "axlCnsClassTableCreate",
            ),
        )
        self.assertEqual(content_digest(path), original_digest)

    def test_global_spacing_class_pair_survives_reopen_and_source_only_generation_two(self):
        base = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = base / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board global Class-Class evidence: {root}", flush=True)
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            logical=m.BoardLogical(
                nets=(
                    m.Net("NET_A", classes=m.NetClassMemberships(spacing="CLASS_A")),
                    m.Net("NET_B", classes=m.NetClassMemberships(spacing="CLASS_B")),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "CLEARANCE",
                        "spacing",
                        (ConstraintRule("shape_shape", D("0.20")),),
                    ),
                ),
                net_classes=(
                    m.NetClass("CLASS_A", m.NetClassDomain.SPACING),
                    m.NetClass("CLASS_B", m.NetClassDomain.SPACING),
                ),
                class_pairs=(m.ClassPair(("CLASS_B", "CLASS_A"), "CLEARANCE"),),
            ),
        )
        source = write_source(authored, root / "authored/board.toml")
        authored_digest = content_digest(source.parent)
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)

        first = engine.build(source, root / "first.brd", root / "state", port)
        first_digest = content_digest(first)
        self.assertEqual(content_digest(source.parent), authored_digest)
        self.assert_same_native_owner(first, root / "same-owner-first", runtime)

        extracted = engine.extract(first, root / "extracted", root / "state", port)
        self.assertEqual(compare(authored, load(extracted).value), ())
        self.assertEqual(content_digest(first), first_digest)
        self.assertEqual(content_digest(source.parent), authored_digest)
        extracted_digest = content_digest(extracted.parent)

        retire(root, first, "retired-first.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        second_digest = content_digest(second)
        self.assert_same_native_owner(second, root / "same-owner-second", runtime)
        repeated = engine.extract(second, root / "repeated", root / "state", port)
        self.assertEqual(compare(authored, load(repeated).value), ())
        self.assertEqual(content_digest(second), second_digest)

        report = {
            "native_release": runtime.release,
            "native_product": runtime.product,
            "native_root": str(runtime.root),
            "source_digest_before": authored_digest,
            "source_digest_after": content_digest(root / "retired-authored"),
            "extracted_source_digest": extracted_digest,
            "generation_one_brd_digest": first_digest,
            "generation_two_brd_digest": second_digest,
            "round_trip_class_pair": ["CLASS_A", "CLASS_B", "CLEARANCE"],
            "native_same_object_assertions": "PASS for both generations",
            "task7_and_release_qualification": "unchanged; no acceptance promoted",
        }
        evidence = root / "evidence"
        evidence.mkdir()
        (evidence / "class-class-run.json").write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        self.assertEqual(report["source_digest_before"], report["source_digest_after"])

    def test_global_spacing_self_pair_survives_reopen_and_source_only_generation_two(self):
        base = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = base / str(uuid4())
        root.mkdir(parents=True)
        print(f"Board global Class-Class self-pair evidence: {root}", flush=True)
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            logical=m.BoardLogical(
                nets=(m.Net("NET_A", classes=m.NetClassMemberships(spacing="CLASS_A")),)
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "CLEARANCE",
                        "spacing",
                        (ConstraintRule("shape_shape", D("0.20")),),
                    ),
                ),
                net_classes=(m.NetClass("CLASS_A", m.NetClassDomain.SPACING),),
                class_pairs=(m.ClassPair(("CLASS_A", "CLASS_A"), "CLEARANCE"),),
            ),
        )
        source = write_source(authored, root / "authored/board.toml")
        authored_digest = content_digest(source.parent)
        runtime = Runtime.discover(timeout=120)
        port = AllegroBoardPort(runtime)

        first = engine.build(source, root / "first.brd", root / "state", port)
        first_digest = content_digest(first)
        self.assertEqual(content_digest(source.parent), authored_digest)
        self.assert_same_native_self_owner(first, root / "same-owner-first", runtime)

        extracted = engine.extract(first, root / "extracted", root / "state", port)
        self.assertEqual(compare(authored, load(extracted).value), ())
        self.assertEqual(content_digest(first), first_digest)
        self.assertEqual(content_digest(source.parent), authored_digest)
        extracted_digest = content_digest(extracted.parent)

        retire(root, first, "retired-first.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(extracted, root / "second.brd", root / "state", port)
        second_digest = content_digest(second)
        self.assert_same_native_self_owner(second, root / "same-owner-second", runtime)
        repeated = engine.extract(second, root / "repeated", root / "state", port)
        self.assertEqual(compare(authored, load(repeated).value), ())
        self.assertEqual(content_digest(second), second_digest)

        report = {
            "native_release": runtime.release,
            "native_product": runtime.product,
            "native_root": str(runtime.root),
            "source_digest_before": authored_digest,
            "source_digest_after": content_digest(root / "retired-authored"),
            "extracted_source_digest": extracted_digest,
            "generation_one_brd_digest": first_digest,
            "generation_two_brd_digest": second_digest,
            "round_trip_class_pair": ["CLASS_A", "CLASS_A", "CLEARANCE"],
            "native_same_object_assertions": "PASS for both generations",
            "task7_and_release_qualification": "unchanged; no acceptance promoted",
        }
        evidence = root / "evidence"
        evidence.mkdir()
        (evidence / "class-class-self-run.json").write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        self.assertEqual(report["source_digest_before"], report["source_digest_after"])


if __name__ == "__main__":
    unittest.main()
