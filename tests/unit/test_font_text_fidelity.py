"""Exact text content, presentation owners and immutable source fixed points."""

from __future__ import annotations

import shutil
import unittest
from dataclasses import replace
from decimal import Decimal as D
from decimal import Inexact, Rounded, localcontext
from fractions import Fraction
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import sequence, table
from plaineda.core.textbytes import octets
from plaineda.core.values import EntityId, QuantizationPolicy, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.package import blank, read
from plaineda.footprint.parameters import TextBlock
from plaineda.footprint.sources import Sources
from plaineda.footprint.text import (
    FontStyle,
    Text,
    TextReference,
    convert_font_style_units,
    convert_text_units,
    matching_text_ids,
    validate_font_style_references,
)
from plaineda.native.allegro import fontstyles, text
from plaineda.native.allegro.build import require_certified_accuracy
from plaineda.native.allegro.observation import (
    Fields,
    Foreign,
    NativeObject,
    NativeValue,
    Observation,
)
from plaineda.native.allegro.observation import read as read_observation
from plaineda.native.allegro.skill import ByteString, byte_string
from tests.support import temporary_directory

ROOT = Path(__file__).resolve().parents[2]
BLOCK = TextBlock(EntityId("text-block:21"), 20, D(1), D(2), D("0.1"), D("0.2"), D(3))
STYLE = FontStyle("LABEL", "Arial", D("25.4"), D("50.8"), 83, True, False, True)


def label(value: str = "REF*", encoding: str = "utf-8") -> Text:
    return Text(
        EntityId("text:label"),
        0,
        value,
        Point(D(0), D(0)),
        D(0),
        False,
        "REF DES/ASSEMBLY_TOP",
        BLOCK.id,
        encoding=encoding,
        block_number=21,
    )


def observed_label(item: Text, **changes: NativeValue) -> Observation:
    fields: dict[str, NativeValue] = {
        "objType": "text",
        "text": ByteString(octets(item.value, item.encoding)),
        "textBlock": "21",
        "layer": item.layer,
        "justify": item.justify,
        "isMirrored": True if item.mirrored else None,
        "mirrorType": "YES" if item.mirrored else "NO",
        "rotation": item.rotation,
        "xy": (item.position.x, item.position.y),
    }
    fields.update(changes)
    return Observation(
        "root",
        ("SYMBOL", "PACKAGE"),
        (
            NativeObject("root", Fields((("text", (Foreign("label"),)),)), None),
            NativeObject("label", Fields(tuple(fields.items())), None),
        ),
        (),
        (),
    )


class FontTextFidelityTests(unittest.TestCase):
    def test_typed_byte_alias_has_canonical_selector_and_source_facts(self) -> None:
        escaped = label(r"\x52EF*\\path", "escaped-bytes")
        ordinary = label("REF*\\path")
        self.assertEqual(octets(escaped.value, escaped.encoding), b"REF*\\path")
        self.assertEqual(escaped.source_document(), ordinary.source_document())
        reference = TextReference.for_text(escaped, {BLOCK.id: 21})
        self.assertEqual(TextReference.from_key(reference.key), reference)
        self.assertEqual(
            matching_text_ids(reference.key, (ordinary,), {BLOCK.id: 21}), (ordinary.id.value,)
        )

    def test_native_rotation_aliases_compare_symmetrically(self) -> None:
        for authored, observed in ((90, -270), (-90, 270), (0, 360), (450, 90)):
            with self.subTest(authored=authored, observed=observed):
                item = replace(label(), rotation=D(authored))
                text.verify(
                    (item,), (BLOCK,), Units("mm", 4), observed_label(item, rotation=D(observed))
                )
                self.assertEqual(item.rotation, D(authored))

    def test_exact_bytes_and_literal_reference_like_content_are_not_interpreted(self) -> None:
        for value, encoding in (
            ("", "utf-8"),
            ("REF*", "utf-8"),
            ("pin:1", "utf-8"),
            ("text-selector:{}", "utf-8"),
            (' A "B" \\ 中 ', "utf-8"),
            (r"REF*\xAD\xB1\\", "escaped-bytes"),
        ):
            with self.subTest(value=value):
                item = label(value, encoding)
                raw = octets(value, encoding)
                document = blank("text").with_field("texts", (item.source_document(),))
                (parsed,) = Text.read_all(document)
                self.assertEqual(octets(parsed.value, parsed.encoding), raw)
                self.assertEqual(parsed.source_document(), item.source_document())
                program = "\n".join(text.plan((item,), (BLOCK,), Units("mm", 4)))
                self.assertIn(byte_string(raw), program)
                text.verify((item,), (BLOCK,), Units("mm", 4), observed_label(item))

    def test_immutable_conversion_all_units_and_accuracies(self) -> None:
        source_units = tuple(
            Units(name, accuracy) for name in ("mm", "mil", "in", "um") for accuracy in range(7)
        )
        for source in source_units:
            # 127 mm is integral in all supported units, including accuracy zero.
            dimension = Units("mm", 6).convert(D(127), source)
            item = replace(
                label(r"literal\xAD", "escaped-bytes"),
                position=Point(dimension, dimension.copy_negate()),
                rotation=D("-90"),
                mirrored=True,
                font_style=STYLE.name,
            )
            style = replace(STYLE, height=dimension, line_spacing=dimension)
            original = (item, style)
            for target in source_units:
                with self.subTest(source=source, target=target), localcontext() as context:
                    context.prec = 6
                    context.traps[Inexact] = True
                    context.traps[Rounded] = True
                    context.clear_flags()
                    converted, anchors = convert_text_units((item,), source, target)
                    styles, dimensions = convert_font_style_units((style,), source, target)
                    self.assertFalse(any(context.flags.values()))
                    self.assertEqual((item, style), original)
                    self.assertEqual(replace(converted[0], position=item.position), item)
                    self.assertEqual(
                        replace(styles[0], height=dimension, line_spacing=dimension), style
                    )
                    self.assertEqual(
                        Fraction(converted[0].position.x) * Fraction(target.millimeters),
                        Fraction(127),
                    )
                    self.assertTrue(
                        all(report.difference_mm == 0 for report in (*anchors, *dimensions))
                    )
                program = "\n".join(text.plan(converted, (BLOCK,), target, styles=styles))
                self.assertIn('?textStyle "LABEL"', program)
                self.assertIn('"Arial"', "\n".join(fontstyles.plan(styles, target)))

    def test_quantization_is_explicit_owner_scoped_and_nonmutating(self) -> None:
        style = replace(STYLE, height=D("1.115"), line_spacing=D("1.125"))
        units, target = Units("mil", 3), Units("mil", 2)
        with self.assertRaises(PlainEDAError) as refused:
            convert_font_style_units((style,), units, target)
        self.assertEqual(refused.exception.diagnostic.code, "UNCHARACTERIZED_QUANTIZATION")
        policy = QuantizationPolicy("ROUND_HALF_EVEN", "fixture:style-owner-only")
        converted, reports = convert_font_style_units(
            (style,),
            units,
            target,
            policies={(style.name, "height"): policy, (style.name, "line_spacing"): policy},
        )
        self.assertEqual((converted[0].height, converted[0].line_spacing), (D("1.12"), D("1.12")))
        self.assertEqual(style.height, D("1.115"))
        self.assertTrue(all(row.quantization_evidence == policy.evidence for row in reports))
        with self.assertRaises(PlainEDAError) as stale:
            convert_font_style_units(
                (style,), units, units, policies={(style.name, "font"): policy}
            )
        self.assertEqual(stale.exception.diagnostic.code, "UNUSED_QUANTIZATION_POLICY")

    def test_style_precedence_dangling_names_and_block_conflicts(self) -> None:
        empty = Sources.empty(EntityId("footprint:text"), "Text", Units("mm", 4))
        item = replace(label(), font_style=STYLE.name)
        sources = replace(empty, texts=(item,), text_blocks=(BLOCK,), font_styles=(STYLE,))
        program = "\n".join(
            text.plan(sources.texts, sources.text_blocks, sources.units, styles=sources.font_styles)
        )
        self.assertIn('?textStyle "LABEL"', program)
        self.assertNotIn("?textBlock", program)
        self.assertIsNone(item.source_document().get("text_block"))
        for invalid in (replace(item, font_style="label"), replace(item, font_style="RENAMED")):
            with self.assertRaises(PlainEDAError) as missing:
                validate_font_style_references((invalid,), (STYLE,))
            self.assertEqual(missing.exception.diagnostic.code, "FONT_STYLE_NOT_FOUND")
        with self.assertRaises(PlainEDAError) as conflict:
            replace(sources, texts=(replace(item, block_number=22),))
        self.assertEqual(conflict.exception.diagnostic.code, "TEXT_BLOCK_NUMBER_MISMATCH")
        with self.assertRaises(PlainEDAError) as duplicate:
            replace(sources, font_styles=(STYLE, replace(STYLE, name="label")))
        self.assertEqual(duplicate.exception.diagnostic.code, "DUPLICATE_FONT_STYLE_NAME")
        renamed = replace(STYLE, name="RENAMED")
        self.assertEqual(
            replace(
                sources, font_styles=(renamed,), texts=(replace(item, font_style=renamed.name),)
            ).font_styles,
            (renamed,),
        )

    def test_native_binding_and_presentation_mutations_refuse(self) -> None:
        item = replace(label(), position=Point(D(1), D(-2)), rotation=D(90), mirrored=True)
        changes: tuple[dict[str, NativeValue], ...] = (
            {"text": "REF?"},
            {"textBlock": "22"},
            {"layer": "REF DES/ASSEMBLY_BOTTOM"},
            {"justify": "RIGHT"},
            {"rotation": D(91)},
            {"xy": (D(2), D(-2))},
            {"isMirrored": None, "mirrorType": "NO"},
        )
        for mutation in changes:
            with self.subTest(mutation=mutation), self.assertRaises(PlainEDAError):
                text.verify((item,), (BLOCK,), Units("mm", 4), observed_label(item, **mutation))

    def test_named_native_style_resolves_live_owner_and_refuses_unknown_facts(self) -> None:
        item = replace(label(), font_style=STYLE.name)
        facts: tuple[NativeValue, ...] = (
            "name",
            STYLE.name,
            "font",
            STYLE.font,
            "height",
            STYLE.height,
            "lineSpacing",
            STYLE.line_spacing,
            "widthScaleFactor",
            83,
            "bold",
            True,
            "italic",
            None,
            "underline",
            True,
        )
        observation = observed_label(item, textStyle=Foreign("style:live"))
        observation = replace(
            observation,
            inventory=(
                ("text_styles", (STYLE.name,)),
                ("text_style_owners", ((STYLE.name, Foreign("style:live"), facts),)),
            ),
        )
        text.verify((item,), (BLOCK,), Units("mm", 4), observation, styles=(STYLE,))
        fontstyles.verify((STYLE,), Units("mm", 4), observation)
        for inventory in (
            (),
            (("text_style_owners", ((STYLE.name, Foreign("other"), facts),)),),
            (
                (
                    "text_style_owners",
                    ((STYLE.name, Foreign("style:live"), (*facts, "unsupported", True)),),
                ),
            ),
        ):
            with self.subTest(inventory=inventory), self.assertRaises(PlainEDAError):
                text.verify(
                    (item,),
                    (BLOCK,),
                    Units("mm", 4),
                    replace(observation, inventory=inventory),
                    styles=(STYLE,),
                )

    def test_existing_native_fixture_and_rotation_alias_replay(self) -> None:
        observation = read_observation(ROOT / "tests/fixtures/native/text-presentation.sexp")
        items = tuple(
            Text(
                EntityId(f"text:{index}"),
                index,
                value,
                Point(D(x), D(0)),
                D(rotation),
                mirrored,
                "PACKAGE GEOMETRY/ASSEMBLY_TOP",
                BLOCK.id,
                justify,
                block_number=21,
            )
            for index, (value, x, rotation, mirrored, justify) in enumerate(
                (
                    ('Value "A"', -4, 0, False, "LEFT"),
                    ("Path \\ library", 0, 90, True, "CENTER"),
                    ("PlainEDA 2D", 4, 180, False, "RIGHT"),
                )
            )
        )
        text.verify(items, (BLOCK,), Units("mm", 4), observation)
        target = observation.objects[2]
        fields = tuple(
            (key, D(-270) if key == "rotation" else value)
            for key, value in target.attributes.entries
        )
        changed = replace(
            observation,
            objects=(
                *observation.objects[:2],
                replace(target, attributes=Fields(fields)),
                *observation.objects[3:],
            ),
        )
        text.verify(items, (BLOCK,), Units("mm", 4), changed)

    def test_relocated_toml_only_writer_fixed_point_and_pin_text_independence(self) -> None:
        base = Sources.resolved(read(ROOT / "docs/examples/footprint/contacts-basics"))
        before_pins = tuple(pin.source_document() for pin in base.pins)
        authored = replace(
            base,
            texts=(
                replace(label(r"\x52EF*\\", "escaped-bytes"), font_style=STYLE.name),
                replace(label(), id=EntityId("text:second")),
            ),
            text_blocks=(*base.text_blocks, BLOCK),
            font_styles=(STYLE,),
        )
        with temporary_directory() as root:
            first = authored.write(root / "first", root / "state-one")
            relocated = root / "relocated"
            shutil.copytree(first.root, relocated)
            shutil.rmtree(first.root)
            rebuilt = Sources.resolved(read(relocated))
            second = rebuilt.write(root / "second", root / "state-two")
            self.assertEqual(first.semantic_state, second.semantic_state)
            self.assertEqual(tuple(pin.source_document() for pin in rebuilt.pins), before_pins)
            for path in relocated.rglob("*.toml"):
                relative = path.relative_to(relocated)
                self.assertEqual(path.read_bytes(), (second.root / relative).read_bytes())
            rows = tuple(table(row) for row in sequence(second.section("text").require("texts")))
            self.assertTrue(all(row.get("id") is None and row.get("index") is None for row in rows))

    def test_native_profile_refusals_remain_explicit(self) -> None:
        for name in ("mm", "mil", "in", "um"):
            for accuracy in (5, 6):
                with self.subTest(name=name, accuracy=accuracy), self.assertRaises(PlainEDAError):
                    require_certified_accuracy(Units(name, accuracy))
        for value in (" ", "line\nline", "line\rline", "NUL\0"):
            with self.subTest(value=value), self.assertRaises(PlainEDAError):
                text.plan((label(value),), (BLOCK,), Units("mm", 4))
        document = blank("text").with_field(
            "texts", (label().source_document().with_field("font", "Arial"),)
        )
        with self.assertRaises(PlainEDAError):
            Text.read_all(document)

    def test_relocated_named_style_fixed_points_across_core_grids(self) -> None:
        with temporary_directory() as root:
            for name in ("mm", "mil", "in", "um"):
                for accuracy in range(7):
                    with self.subTest(name=name, accuracy=accuracy):
                        units = Units(name, accuracy)
                        dimension = Units("mm", 6).convert(D(127), units)
                        style = replace(STYLE, height=dimension, line_spacing=dimension)
                        empty = Sources.empty(EntityId("footprint:font-grids"), "Font grids", units)
                        authored = replace(
                            empty,
                            font_styles=(style,),
                            texts=(
                                replace(
                                    label(),
                                    block=None,
                                    block_number=None,
                                    font_style=style.name,
                                    rotation=D(-90),
                                ),
                            ),
                        )
                        case = root / f"{name}-{accuracy}"
                        first = authored.write(case / "first", case / "state-one")
                        moved = case / "moved"
                        shutil.copytree(first.root, moved)
                        shutil.rmtree(first.root)
                        restored = Sources.resolved(read(moved))
                        self.assertEqual(restored.font_styles, authored.font_styles)
                        self.assertEqual(
                            restored.texts[0].source_document(), authored.texts[0].source_document()
                        )
                        second = restored.write(case / "second", case / "state-two")
                        self.assertEqual(first.semantic_state, second.semantic_state)
                        for path in moved.rglob("*.toml"):
                            self.assertEqual(
                                path.read_bytes(),
                                (second.root / path.relative_to(moved)).read_bytes(),
                            )
