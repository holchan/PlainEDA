"""Prevent a source change from silently invalidating a retained assertion proof."""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from check_assertions import check, inventory

from tests.support import temporary_directory


class AssertionAuditTests(unittest.TestCase):
    def fixture(self, root):
        source = root / "src/example.py"
        source.parent.mkdir()
        source.write_text(
            "def read(value):\n"
            "    if not isinstance(value, str):\n"
            '        raise ValueError("Expected text")\n'
            "    assert isinstance(value, str)\n"
            "    return value\n",
            encoding="utf-8",
        )
        scope = inventory(root)[0]
        catalog = root / "tools/catalog/assertions.toml"
        catalog.parent.mkdir(parents=True)
        catalog.write_text(
            'schema = "plaineda/assertion-review/1"\n[[scopes]]\n'
            'file = "src/example.py"\nscope = "read"\nkind = "A"\n'
            'reason = "Explicit preceding type check raises before narrowing."\n'
            "sha256 = " + json.dumps(scope.sha256) + "\n"
            "expressions = " + json.dumps(scope.expressions) + "\n",
            encoding="utf-8",
        )
        self.assertEqual(check(root), [])
        return source, catalog

    def test_production_assertions_have_reviewed_proofs(self):
        self.assertEqual(check(ROOT), [])

    def test_new_assertion_requires_its_own_review(self):
        with temporary_directory() as root:
            source, _ = self.fixture(root)
            source.write_text(
                source.read_text(encoding="utf-8") + "\nassert True\n", encoding="utf-8"
            )
            self.assertTrue(any("Unreviewed" in error for error in check(root)))

    def test_removing_validation_invalidates_the_review_even_if_assert_is_unchanged(self):
        with temporary_directory() as root:
            source, _ = self.fixture(root)
            source.write_text(
                "def read(value):\n    assert isinstance(value, str)\n    return value\n",
                encoding="utf-8",
            )
            self.assertTrue(any("scope changed" in error for error in check(root)))

    def test_removed_assertion_cannot_leave_an_obsolete_review(self):
        with temporary_directory() as root:
            source, _ = self.fixture(root)
            source.write_text("def read(value):\n    return value\n", encoding="utf-8")
            self.assertTrue(any("Obsolete" in error for error in check(root)))

    def test_validation_and_persistence_classifications_cannot_be_retained(self):
        for kind in ("B", "C"):
            with self.subTest(kind=kind), temporary_directory() as root:
                _, catalog = self.fixture(root)
                content = catalog.read_text(encoding="utf-8").replace(
                    'kind = "A"', f'kind = "{kind}"'
                )
                catalog.write_text(content, encoding="utf-8")
                self.assertTrue(any("A/D classification" in error for error in check(root)))

    def test_duplicate_reviews_are_refused(self):
        with temporary_directory() as root:
            _, catalog = self.fixture(root)
            content = catalog.read_text(encoding="utf-8")
            catalog.write_text(
                content + "\n[[scopes]]\n" + content.split("[[scopes]]\n")[1], encoding="utf-8"
            )
            self.assertTrue(any("Duplicate" in error for error in check(root)))
