"""Guard real edit semantics: exact no-op, local inheritance, and concurrent sources."""

import sys
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, digest, dumps, freeze, load, table
from plaineda.core.resolution import Provider, Resolver
from plaineda.core.source_graph import SourceGraph
from plaineda.core.transactions import Publication, content_digest
from plaineda.core.values import EntityId, Units
from plaineda.footprint import artwork_io
from plaineda.footprint.artwork import (
    Artwork,
    Circle,
    Cubic,
    Entity,
    Kind,
    Line,
    Point,
    artwork_data,
    artwork_from_data,
    entity_from_data,
    semantic_data,
)
from plaineda.footprint.artwork import Path as GeometryPath
from plaineda.footprint.contacts import Pin, PinText
from plaineda.footprint.package import blank
from plaineda.native.max.edit_session import open_session, read_session, save, write_session
from tests.fixtures.pad_masters import sources as master_sources
from tests.support import temporary_directory


def test_saved_binding_preserves_equal_occurrences_and_direct_owner_multiplicity():
    from plaineda.native.max.edit_session import saved_bindings

    layer = "ETCH/TOP"
    first = Entity(None, Kind.SHAPE, layer, Circle(Point(D(0), D(0)), D(4)), filled=True)
    second = replace(first)
    first_hole = Entity(None, Kind.VOID, layer, Circle(Point(D(0), D(0)), D(1)), owner=first)
    second_hole = replace(first_hole, owner=second)
    line = Entity(
        None, Kind.LINE, layer, GeometryPath((Line(Point(D(8), D(0)), Point(D(9), D(0))),))
    )
    accepted = Artwork(
        layer, Units("mm", 4), (second_hole, line, first, second, first_hole, line), layer
    )
    witness = table(freeze({"nodes": [{"handle": n} for n in (14, 15, 11, 12, 13, 16)]}))
    reopened = artwork_from_data(artwork_io.source_data(accepted))
    bindings = saved_bindings(witness, accepted, reopened)
    assert len(bindings) == 6
    assert {binding.require("handle") for binding in bindings} == {11, 12, 13, 14, 15, 16}
    for binding, entity in zip(bindings, accepted.entities, strict=True):
        assert table(binding.require("entity")).require("kind") == entity.kind.value
        assert table(binding.require("entity")).get("id") is None
    # Same occurrence facts and counts, but both holes now belong to one root.
    roots = [entity for entity in reopened.entities if entity.kind is Kind.SHAPE]
    wrong_owner = reopened.with_entities(
        tuple(
            replace(entity, owner=roots[0]) if entity.kind is Kind.VOID else entity
            for entity in reopened.entities
        )
    )
    with pytest.raises(PlainEDAError, match="direct void ownership"):
        saved_bindings(witness, accepted, wrong_owner)


class GeometryEditSessionTests(unittest.TestCase):
    def setUp(self):
        temporary = temporary_directory()
        self.root = temporary.__enter__()
        self.addCleanup(temporary.__exit__, None, None, None)
        self.source = self.root / "artwork.toml"
        self.transport = self.root / "editor/session.json"
        self.state = self.root / "state"
        self.circle = Entity(
            EntityId("art:circle"),
            Kind.CIRCLE,
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            Circle(Point(D("1.1234567890123456789"), D(2)), D("3.1234567890123456789")),
            D("0.1234567890123456789"),
        )
        self.other = replace(
            self.circle, id=EntityId("art:other"), geometry=Circle(Point(D(0), D(0)), D(1))
        )
        self.artwork = Artwork("artwork:session", Units("mm", 4), (self.circle, self.other))
        artwork_io.write(self.source, self.artwork)
        self.artwork = artwork_io.read(self.source)

    def open(self):
        session = open_session(self.source)
        write_session(self.transport, session)
        self.assertEqual(read_session(self.transport), session)
        return session

    def resolve(self):
        return SourceGraph().resolve(self.source, artwork_from_data).value

    def test_inherited_publication_requires_an_owner_before_writing_anything(self):
        from plaineda.core.resolution import EMPTY_RESOLVER
        from plaineda.native.max.edit_session import _local_inherited_save

        session = self.open()
        before = self.source.read_bytes()
        with self.assertRaises(PlainEDAError) as caught:
            _local_inherited_save(session, self.artwork, self.state, EMPTY_RESOLVER, self.transport)
        self.assertEqual(caught.exception.diagnostic.code, "MAX_EDIT_OWNER_REQUIRED")
        self.assertEqual(self.source.read_bytes(), before)
        self.assertFalse(self.state.exists())

    def test_noop_does_not_rewrite_authored_source_or_exact_decimal_values(self):
        # Comments/formatting and exact source remain unchanged by a host no-op.
        self.source.write_text(
            "# Author's annotation\n" + self.source.read_text(), encoding="utf-8"
        )
        session = self.open()
        before = self.source.read_bytes()
        result = save(self.transport, self.artwork, self.state)
        self.assertEqual(self.source.read_bytes(), before)
        self.assertEqual(result.baseline, session.baseline)
        self.assertEqual(semantic_data(self.resolve()), semantic_data(self.artwork))

    def test_owner_edit_of_external_artwork_publishes_local_delta_and_keeps_shared_source(self):
        from plaineda.footprint.operations import create
        from plaineda.footprint.package import read

        owner = create(self.root / "variant", "Variant", self.state)
        document = table(owner.manifest.require("domains"))
        art = blank("artwork").without("source")
        art = art.with_field(
            "documents", (Table((("id", self.artwork.id), ("ref", self.source.as_posix()))),)
        )
        (owner.root / "footprint.toml").write_text(
            dumps(
                owner.manifest.with_field(
                    "domains", document.with_field("artwork", Table((("inline", art),)))
                )
            ),
            encoding="utf-8",
        )
        session = open_session(self.source, owner=owner.root)
        write_session(self.transport, session)
        before = self.source.read_bytes()
        candidate = replace(
            self.artwork, entities=(replace(self.circle, width=D("0.3")), self.other)
        )
        publications = []
        result = save(
            self.transport, candidate, self.state, observe_publication=publications.append
        )
        self.assertEqual(len(publications), 3)
        self.assertTrue(all(publication.phase == "committed" for publication in publications))
        self.assertEqual(self.source.read_bytes(), before)
        self.assertTrue(result.source.is_relative_to(owner.root))
        self.assertEqual(semantic_data(read(owner.root).artworks[0][1]), semantic_data(candidate))
        self.assertIsNotNone(load(result.source).get("compose"))

    def test_graph_ownership_controls_edit_routing_regardless_of_directory(self):
        from plaineda.footprint.operations import create
        from plaineda.footprint.package import read

        for owned in (False, True):
            with self.subTest(owned=owned):
                owner = create(self.root / ("owned" if owned else "shared"), "Owner", self.state)
                selected = (
                    self.root / "outside-owned.toml" if owned else owner.root / "inside-shared.toml"
                )
                artwork_io.write(selected, self.artwork)
                relation = (
                    {"file": "../outside-owned.toml"} if owned else {"ref": "inside-shared.toml"}
                )
                relation["id"] = self.artwork.id
                domains = table(owner.manifest.require("domains"))
                art = (
                    blank("artwork")
                    .without("source")
                    .with_field("documents", (table(freeze(relation)),))
                )
                manifest = owner.manifest.with_field(
                    "domains", domains.with_field("artwork", Table((("inline", art),)))
                )
                owner.manifest_path.write_text(dumps(manifest), encoding="utf-8")
                before = selected.read_bytes()
                session = open_session(selected, owner=owner.root)
                write_session(self.transport, session)
                candidate = replace(
                    self.artwork, entities=(replace(self.circle, width=D("0.3")), self.other)
                )
                result = save(self.transport, candidate, self.state)
                self.assertEqual(
                    semantic_data(read(owner.root).artworks[0][1]), semantic_data(candidate)
                )
                if owned:
                    self.assertEqual(result.source, selected)
                    self.assertNotEqual(selected.read_bytes(), before)
                else:
                    self.assertNotEqual(result.source, selected)
                    self.assertEqual(selected.read_bytes(), before)

    def test_named_source_session_retains_library_context_across_host_save(self):
        library = self.root / "symbols"
        library.mkdir()
        container = library / "graphic-container.toml"
        container.write_text(
            dumps(
                Table(
                    (
                        ("art", artwork_data(self.artwork)),
                        ("id", "symbol:graphic"),
                        ("schema", "test/graphic-container/1"),
                    )
                )
            ),
            encoding="utf-8",
        )
        index = library / "plaineda-library.toml"
        index.write_text(
            dumps(
                table(
                    freeze(
                        {
                            "schema": "plaineda/library-index/1",
                            "artifacts": [{"id": "symbol:graphic", "path": container.name}],
                        }
                    )
                )
            ),
            encoding="utf-8",
        )
        self.source.write_text('ref="symbol@parts:graphic"\nsection="art"\n', encoding="utf-8")
        resolver = Resolver((Provider("parts", library),))
        session = open_session(self.source, resolver=resolver)
        write_session(self.transport, session)
        restored = read_session(self.transport)
        self.assertEqual(restored.resolver, resolver)
        self.assertIn(index, dict(restored.inputs))
        before = container.read_bytes()
        changed = replace(self.artwork, entities=(self.circle,))
        result = save(self.transport, changed, self.state)
        self.assertEqual(result.baseline, changed)
        self.assertEqual(container.read_bytes(), before)
        self.assertEqual(
            semantic_data(resolver.source_graph().resolve(self.source, artwork_from_data).value),
            semantic_data(changed),
        )

    def test_selected_external_index_save_keeps_parent_contract_and_other_resources(self):
        from plaineda.footprint.operations import create
        from plaineda.footprint.package import read

        base = create(self.root / "base", "Base", self.state)
        artwork_io.write(base.root / "artwork.toml", self.artwork)
        index = blank("artwork").without("source")
        index = index.with_field(
            "documents", (table(freeze({"id": self.artwork.id, "file": "artwork.toml"})),)
        )
        (base.root / "footprint.toml").write_text(
            dumps(
                base.manifest.with_field(
                    "domains",
                    table(base.manifest.require("domains")).with_field(
                        "artwork", Table((("inline", index),))
                    ),
                )
            ),
            encoding="utf-8",
        )
        variant = create(self.root / "variant", "Variant", self.state)
        relationship = table(
            freeze(
                {
                    "ref": "../base/footprint.toml",
                    "id": base.id.value,
                    "schema": "plaineda/footprint/1",
                    "section": "domains.artwork",
                }
            )
        )
        (variant.root / "footprint.toml").write_text(
            dumps(
                variant.manifest.with_field(
                    "domains",
                    table(variant.manifest.require("domains")).with_field("artwork", relationship),
                )
            ),
            encoding="utf-8",
        )
        original = content_digest(base.root)
        session = open_session(base.root / "artwork.toml", owner=variant.root)
        write_session(self.transport, session)
        changed = replace(self.artwork, entities=(self.circle,))
        result = save(self.transport, changed, self.state)
        self.assertEqual(content_digest(base.root), original)
        self.assertEqual(semantic_data(read(variant.root).artworks[0][1]), semantic_data(changed))
        self.assertEqual(result.baseline, changed)

    def test_plain_save_keeps_deterministic_defaults_out_of_authored_geometry(self):
        self.open()
        save(self.transport, replace(self.artwork, entities=(self.other,)), self.state)
        row = table(load(self.source).require("entities")[0])
        self.assertIsNone(row.get("net"))
        self.assertIsNone(row.get("filled"))
        self.assertIsNone(row.get("properties"))

    def test_owner_read_refuses_dangling_legacy_artwork_property_target(self):
        from plaineda.footprint.operations import create
        from plaineda.footprint.package import blank, read

        owner = create(self.root / "owner", "Owner", self.state)
        selected = owner.root / "artwork.toml"
        artwork_io.write(selected, self.artwork)
        domains = table(owner.manifest.require("domains"))
        index = blank("artwork").without("source")
        index = index.with_field(
            "documents", (table(freeze({"id": self.artwork.id, "file": selected.name})),)
        )
        properties = (
            blank("properties")
            .with_field(
                "definitions",
                (
                    table(
                        freeze(
                            {
                                "name": "KEEP",
                                "data_type": "BOOLEAN",
                                "objects": ["shapes"],
                                "hidden": False,
                            }
                        )
                    ),
                ),
            )
            .with_field(
                "assignments",
                (
                    table(
                        freeze({"target": self.circle.id.value, "property": "KEEP", "value": True})
                    ),
                ),
            )
        )
        domains = domains.with_field("properties", Table((("inline", properties),)))
        (owner.root / "footprint.toml").write_text(
            dumps(
                owner.manifest.with_field(
                    "domains", domains.with_field("artwork", Table((("inline", index),)))
                )
            ),
            encoding="utf-8",
        )
        before = content_digest(owner.root)
        with self.assertRaises(PlainEDAError) as failure:
            read(owner.root)
        self.assertEqual(failure.exception.diagnostic.code, "PROPERTY_TARGET_NOT_FOUND")
        self.assertEqual(content_digest(owner.root), before)

    def test_scope_replacement_uses_the_submitted_collection_order(self):
        self.open()
        replacement = replace(self.artwork, entities=tuple(reversed(self.artwork.entities)))
        result = save(self.transport, replacement, self.state)
        self.assertEqual(result.baseline, replacement)
        self.assertEqual(semantic_data(self.resolve()), semantic_data(replacement))

    def test_curved_geometry_edit_refuses_before_publication(self):
        self.open()
        changed = replace(
            self.artwork,
            entities=(
                replace(self.circle, geometry=replace(self.circle.geometry, radius=D("4.25"))),
                self.other,
            ),
        )
        before = self.source.read_bytes()
        with self.assertRaises(PlainEDAError) as failure:
            save(self.transport, changed, self.state)
        self.assertEqual(failure.exception.diagnostic.code, "MAX_TOPOLOGY_UNPROVEN")
        self.assertEqual(self.source.read_bytes(), before)
        self.assertFalse(self.state.exists())

    def test_concurrent_editor_changes_are_preserved_and_save_refuses(self):
        self.open()
        self.source.write_text(self.source.read_text() + "\n# VS Code edit\n", encoding="utf-8")
        before = self.source.read_bytes()
        with self.assertRaises(PlainEDAError) as failure:
            save(self.transport, replace(self.artwork, entities=(self.circle,)), self.state)
        self.assertEqual(failure.exception.diagnostic.code, "SOURCE_CHANGED_DURING_EDIT")
        self.assertEqual(self.source.read_bytes(), before)

    def test_concurrent_dependency_change_is_guarded_even_when_visible_source_is_unchanged(self):
        base = self.root / "shared.toml"
        self.source.rename(base)
        self.source.write_text('ref = "shared.toml"\n', encoding="utf-8")
        self.open()
        base.write_text(base.read_text() + "\n# AI edit\n", encoding="utf-8")
        with self.assertRaises(PlainEDAError) as failure:
            save(self.transport, self.artwork, self.state)
        self.assertEqual(failure.exception.diagnostic.code, "SOURCE_CHANGED_DURING_EDIT")

    def test_reference_edit_replaces_the_collection_locally_and_keeps_shared_source(self):
        base = self.root / "shared.toml"
        self.source.rename(base)
        self.source.write_text('ref = "shared.toml"\n', encoding="utf-8")
        base_bytes = base.read_bytes()
        self.open()
        added = replace(
            self.circle, id=EntityId("art:new"), geometry=Circle(Point(D(-3), D(4)), D(2))
        )
        changed_circle = replace(self.circle, width=D("0.25"))
        candidate = replace(self.artwork, entities=(changed_circle, added))
        with self.assertRaises(PlainEDAError) as failure:
            save(self.transport, candidate, self.state)
        self.assertEqual(failure.exception.diagnostic.code, "MAX_TOPOLOGY_UNPROVEN")
        self.assertEqual(base.read_bytes(), base_bytes)
        self.assertEqual(load(self.source), Table((("ref", "shared.toml"),)))

    def test_composed_artwork_refuses_field_selector_without_source_identity(self):
        base = self.root / "shared.toml"
        self.source.rename(base)
        authored = table(
            freeze(
                {
                    "compose": [
                        {"source": "shared.toml"},
                        {"set": {"entities[art:circle].width": D("0.2")}},
                    ]
                }
            )
        )
        self.source.write_text(dumps(authored), encoding="utf-8")
        with self.assertRaises(PlainEDAError) as failure:
            self.open()
        self.assertEqual(failure.exception.diagnostic.code, "COMPOSITION_SELECTOR_UNSUPPORTED")
        self.assertEqual(load(self.source), authored)

    def test_selected_ref_retains_expected_parent_schema_identity_and_section(self):
        container = self.root / "container.toml"
        container.write_text(
            dumps(
                Table(
                    (
                        ("art", artwork_data(self.artwork)),
                        ("id", "container:test"),
                        ("schema", "test/container/1"),
                    )
                )
            ),
            encoding="utf-8",
        )
        self.source.write_text(
            'ref = "container.toml"\nid = "container:test"\n'
            'schema = "test/container/1"\nsection = "art"\n',
            encoding="utf-8",
        )
        self.open()
        before = container.read_bytes()
        candidate = replace(self.artwork, entities=(self.circle,))
        save(self.transport, candidate, self.state)
        self.assertEqual(semantic_data(self.resolve()), semantic_data(candidate))
        self.assertEqual(container.read_bytes(), before)
        row = load(self.source).require("compose")[0]
        self.assertEqual(row.require("source"), "container.toml")
        self.assertEqual(row.require("id"), "container:test")
        self.assertEqual(row.require("schema"), "test/container/1")
        self.assertEqual(row.require("section"), "art")

    def test_removing_variable_width_is_an_explicit_local_field_tombstone(self):
        line = Entity(
            EntityId("art:line"),
            Kind.LINE,
            self.circle.layer,
            GeometryPath(
                (
                    Line(Point(D(0), D(0)), Point(D(1), D(0))),
                    Line(Point(D(1), D(0)), Point(D(2), D(0))),
                )
            ),
            D("0.1"),
            segment_widths=(D("0.1"), D("0.2")),
        )
        artwork_io.write(self.root / "shared.toml", replace(self.artwork, entities=(line,)))
        self.source.write_text('ref = "shared.toml"\n', encoding="utf-8")
        session = self.open()
        changed = replace(
            session.baseline, entities=(replace(line, width=D("0.4"), segment_widths=()),)
        )
        save(self.transport, changed, self.state)
        self.assertEqual(semantic_data(self.resolve()), semantic_data(changed))
        self.assertIn("entities", self.source.read_text())
        self.assertNotIn("segment_widths", self.source.read_text())

    def test_publication_guard_catches_source_change_after_validation(self):
        self.open()
        original = Publication.commit

        def concurrent(publication, validate):
            self.source.write_text(self.source.read_text() + "\n# concurrent edit\n")
            return original(publication, validate)

        with patch.object(Publication, "commit", concurrent), self.assertRaises(PlainEDAError):
            save(self.transport, replace(self.artwork, entities=(self.circle,)), self.state)
        self.assertIn("concurrent edit", self.source.read_text())
        self.assertEqual(semantic_data(self.resolve()), semantic_data(self.artwork))

    def test_stale_max_scene_token_cannot_replace_a_newer_committed_generation(self):
        session = self.open()
        baseline = digest(artwork_data(session.baseline))
        newer = replace(self.artwork, entities=(self.circle,))
        save(self.transport, newer, self.state, expected_baseline=baseline)
        before = content_digest(self.source)
        with self.assertRaises(PlainEDAError) as failure:
            save(self.transport, self.artwork, self.state, expected_baseline=baseline)
        self.assertEqual(failure.exception.diagnostic.code, "SOURCE_CHANGED_DURING_EDIT")
        self.assertEqual(content_digest(self.source), before)

    def test_scope_and_electrical_freeform_fail_before_publication(self):
        session = self.open()
        cubic = Cubic(Point(D(0), D(0)), Point(D(1), D(0)), Point(D(1), D(1)), Point(D(2), D(1)))
        invalid = Entity(EntityId("art:electrical"), Kind.CLINE, "ETCH/TOP", GeometryPath((cubic,)))
        for candidate in (
            replace(self.artwork, id="artwork:other"),
            replace(self.artwork, units=Units("mil", 4)),
            Artwork("electrical", self.artwork.units, (invalid,)),
        ):
            with self.subTest(candidate=candidate), self.assertRaises(PlainEDAError):
                session.validate(candidate)
        self.assertEqual(semantic_data(self.resolve()), semantic_data(self.artwork))

    def test_unknown_session_fields_and_corrupt_baseline_fail_closed(self):
        session = self.open()
        for data in (
            session.data().with_field("unknown", True),
            session.data().with_field("semantic_digest", "0" * 64),
        ):
            from plaineda.core.document import canonical_json

            self.transport.write_text(canonical_json(data), encoding="utf-8")
            with self.assertRaises(PlainEDAError):
                read_session(self.transport)

    def test_explicit_owner_controls_pad_master_role_and_readonly_helpers(self):
        package = master_sources().write(self.root / "package", self.state)
        section = next(section for section in package.sections if section.name == "artwork")
        selected = dict(section.resources)["padmasters[name=PDM_SHAPE,role=SHAPE]"]
        standalone = open_session(selected)
        self.assertEqual(standalone.context.require("role"), "ARTWORK")
        self.assertEqual(standalone.helpers, ())
        session = open_session(selected, owner=package.root)
        self.assertEqual(session.context.require("role"), "SHAPE")
        self.assertEqual(session.context.require("layers"), ("ETCH/TOP",))
        self.assertEqual(session.context.require("name"), "PDM_SHAPE")
        self.assertEqual(
            {helper.require("type") for helper in session.helpers}, {"anchor", "bounds"}
        )
        self.assertTrue(all(helper.require("readonly") for helper in session.helpers))
        self.assertEqual(session.baseline, package.masters[0].artwork)
        with self.assertRaises(PlainEDAError) as failure:
            open_session(self.source, owner=package.root)
        self.assertEqual(failure.exception.diagnostic.code, "ARTWORK_OWNER_MISMATCH")

    def test_contextual_master_save_restores_layer_omitted_from_host_header(self):
        package = master_sources().write(self.root / "package", self.state)
        section = next(section for section in package.sections if section.name == "artwork")
        selected = dict(section.resources)["padmasters[name=PDM_SHAPE,role=SHAPE]"]
        session = open_session(selected, owner=package.root)
        write_session(self.transport, session)
        entity = session.baseline.entities[0]
        candidate = replace(
            session.baseline,
            layer="",
            entities=(replace(entity, width=D("0.25")),),
        )

        saved = save(self.transport, candidate, self.state)

        expected = replace(candidate, layer=session.baseline.layer)
        self.assertEqual(saved.baseline, expected)
        self.assertEqual(
            artwork_io.source_data(artwork_io.read(selected)), artwork_io.source_data(expected)
        )

    def test_named_pad_context_projects_geometry_with_pin_mirror_rotation_and_offset(self):
        sources = master_sources()
        zero = Point(D(0), D(0))
        pin = Pin(
            EntityId("pin:1"),
            0,
            "NUMBERED",
            "1",
            "",
            sources.padstacks[0].id,
            Point(D(5), D(6)),
            D(90),
            True,
            PinText(1, zero, D(0), False, "CENTER"),
        )
        package = replace(sources, pins=(pin,)).write(self.root / "package", self.state)
        section = next(section for section in package.sections if section.name == "artwork")
        selected = dict(section.resources)["padmasters[name=PDM_SHAPE,role=SHAPE]"]
        before = content_digest(package.root)
        session = open_session(selected, owner=package.root)
        helpers = tuple(
            helper for helper in session.helpers if helper.require("type") == "geometry"
        )
        self.assertEqual(len(helpers), 1)
        geometry = entity_from_data(table(helpers[0].require("entity"))).geometry
        self.assertEqual(geometry, Circle(Point(D("6.25"), D("4.5")), D(2)))
        self.assertTrue(helpers[0].require("readonly"))
        write_session(self.transport, session)
        save(self.transport, session.baseline, self.state)
        self.assertEqual(content_digest(package.root), before)
