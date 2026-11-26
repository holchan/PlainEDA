"""Selected source fingerprints and cycles follow the requested subdocument."""

import shutil
import unittest

from plaineda.board import source as board_source
from plaineda.core.composition import Composition, Source, resolve
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, freeze, table
from plaineda.footprint.package import blank, read
from plaineda.footprint.sources import Sources
from tests.support import temporary_directory


def document(value) -> Table:
    return table(freeze(value))


class SelectedSectionCompositionTests(unittest.TestCase):
    def test_board_sources_select_distinct_sections_of_one_unchanged_file(self):
        with temporary_directory() as root:
            bundle = root / "parts.toml"
            bundle.write_text(
                dumps(
                    document(
                        {
                            "base": {
                                "schema": board_source.section_schema("design"),
                                "description": "base",
                            },
                            "variant": {"description": "variant"},
                        }
                    )
                ),
                encoding="utf-8",
            )
            selected = root / "board.toml"
            selected.write_text(
                dumps(
                    board_source.blank().with_field(
                        "design",
                        document(
                            {
                                "compose": [
                                    {"source": "parts.toml", "section": "base"},
                                    {"source": "parts.toml", "section": "variant"},
                                    {"source": "parts.toml", "section": "base"},
                                ],
                            }
                        ),
                    )
                ),
                encoding="utf-8",
            )
            before = board_source.load(selected)
            self.assertEqual(before.value.design.description, "base")
            emitted = board_source.write_source(before.value, root / "emitted/board.toml")
            self.assertEqual(board_source.load(emitted).document, before.document)
            bundle.write_text(bundle.read_text(encoding="utf-8") + "\n", encoding="utf-8")
            with self.assertRaises(PlainEDAError) as caught:
                before.snapshot.verify()
            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")

    def test_footprint_selected_file_and_ref_chains_keep_sibling_sections_distinct(self):
        with temporary_directory() as root:
            for kind in ("file", "ref"):
                with self.subTest(kind=kind):
                    original = root / kind
                    original.mkdir()
                    (original / "parts.toml").write_text(
                        dumps(
                            document(
                                {
                                    "base": blank("design"),
                                    "selected": {kind: "parts.toml", "section": "base"},
                                }
                            )
                        ),
                        encoding="utf-8",
                    )
                    (original / "footprint.toml").write_text(
                        dumps(
                            document(
                                {
                                    "schema": "plaineda/footprint/1",
                                    "id": "selected",
                                    "name": "Selected",
                                    "domains": {
                                        "design": {kind: "parts.toml", "section": "selected"}
                                    },
                                    "requires": {"allegro_profile": "25.1-2025-s010"},
                                }
                            )
                        ),
                        encoding="utf-8",
                    )
                    loaded = read(original)
                    self.assertEqual(loaded.section("design").require("design_type"), "PACKAGE")
                    authored = Sources.resolved(loaded)
                    first = authored.write(root / (kind + "-first"), root / "state")
                    shutil.rmtree(original)
                    relocated = root / (kind + "-relocated")
                    shutil.move(first.root, relocated)
                    actual = Sources.resolved(read(relocated))
                    self.assertEqual(actual.design, authored.design)
                    second = actual.write(root / (kind + "-second"), root / "state")
                    self.assertEqual(
                        {
                            p.relative_to(relocated): p.read_bytes()
                            for p in relocated.rglob("*.toml")
                        },
                        {
                            p.relative_to(second.root): p.read_bytes()
                            for p in second.root.rglob("*.toml")
                        },
                    )

    def test_footprint_selected_cycles_still_refuse(self):
        with temporary_directory() as root:
            for target in ("selected", "other"):
                with self.subTest(target=target):
                    (root / "parts.toml").write_text(
                        dumps(
                            document(
                                {
                                    "selected": {"file": "parts.toml", "section": target},
                                    "other": {"ref": "parts.toml", "section": "selected"},
                                }
                            )
                        ),
                        encoding="utf-8",
                    )
                    (root / "footprint.toml").write_text(
                        dumps(
                            document(
                                {
                                    "schema": "plaineda/footprint/1",
                                    "id": "cycle",
                                    "name": "Cycle",
                                    "domains": {
                                        "design": {"file": "parts.toml", "section": "selected"}
                                    },
                                    "requires": {"allegro_profile": "25.1-2025-s010"},
                                }
                            )
                        ),
                        encoding="utf-8",
                    )
                    with self.assertRaises(PlainEDAError) as caught:
                        read(root)
                    self.assertEqual(caught.exception.diagnostic.code, "DEPENDENCY_CYCLE")

    def test_selected_provider_fingerprints_each_section_before_applying_filters(self):
        operations = Composition(
            (
                Source("parts", section=("base",)),
                Source("parts", section=("variant",)),
                Source("parts", section=("base",)),
            )
        )
        sections = {"base": document({"value": "base"}), "variant": document({"value": "variant"})}
        actual = resolve(
            operations,
            Table(),
            lambda _: Table(),
            source_provider=lambda operation: sections[operation.section[0]],
        )
        self.assertEqual(actual.document, sections["base"])
        changed = iter((sections["base"], sections["variant"], document({"value": "changed"})))
        with self.assertRaises(PlainEDAError) as caught:
            resolve(operations, Table(), lambda _: Table(), source_provider=lambda _: next(changed))
        self.assertEqual(caught.exception.diagnostic.code, "DEPENDENCY_CHANGED")

    def test_whole_provider_fingerprint_still_covers_all_selected_sections(self):
        operations = Composition(
            (Source("parts", section=("base",)), Source("parts", section=("variant",)))
        )
        value = document({"base": {"value": "base"}, "variant": {"value": "variant"}})
        self.assertEqual(
            resolve(operations, Table(), lambda _: value).document, document({"value": "variant"})
        )
        changed = iter((value, value.with_field("unused", True)))
        with self.assertRaises(PlainEDAError) as caught:
            resolve(operations, Table(), lambda _: next(changed))
        self.assertEqual(caught.exception.diagnostic.code, "DEPENDENCY_CHANGED")
