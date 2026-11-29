"""A renamed or missing protecting test must break requirement traceability."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from check_requirements import check

from tests.support import temporary_directory


class RequirementTests(unittest.TestCase):
    def test_current_requirement_references_exist(self):
        self.assertEqual(check(), [])

    def test_checker_finds_renamed_methods_without_importing_native_test_code(self):
        with temporary_directory() as root:
            registry = root / "tests/contracts/requirements.toml"
            registry.parent.mkdir(parents=True)
            registry.write_text(
                '[[requirements]]\nid = "TEST"\nimplementation_test = "partial"\n'
                'tests = ["tests.unit.test_fixture.Case.test_guard"]\n',
                encoding="utf-8",
            )
            module = root / "tests/unit/test_fixture.py"
            module.parent.mkdir()
            module.write_text(
                'raise RuntimeError("This module must never be imported")\n'
                "class Case:\n    def test_guard(self): pass\n",
                encoding="utf-8",
            )
            self.assertEqual(check(root), [])
            module.write_text("class Case:\n    def test_renamed(self): pass\n", encoding="utf-8")
            self.assertEqual(len(check(root)), 1)
            self.assertIn("Missing protecting test", check(root)[0])

    def test_registry_witness_checks_do_not_import_the_test_module(self):
        with temporary_directory() as root:
            registry = root / "tests/contracts/requirements.toml"
            registry.parent.mkdir(parents=True)
            registry.write_text(
                '[[requirements]]\nid="TEST"\nimplementation_test="partial"\n'
                'witnesses=["owned-unit"]\n',
                encoding="utf-8",
            )
            module = root / "tests/unit/test_fixture.py"
            module.parent.mkdir()
            source = (
                'raise RuntimeError("never import")\n'
                '@pytest.mark.requirement("TEST", "owned-unit")\n'
                "def test_renamable(): pass\n"
            )
            module.write_text(source, encoding="utf-8")
            self.assertEqual(check(root), [])
            module.write_text(source.replace("owned-unit", "unknown-unit"), encoding="utf-8")
            self.assertTrue(check(root))


if __name__ == "__main__":
    unittest.main()
