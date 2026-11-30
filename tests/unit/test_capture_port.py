"""Exercise guarded engine workflows through a fake Capture port, without Cadence."""

import shutil
import sys
import tomllib
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.application import capture_bindings
from plaineda.capture.ports import CapturePort as PortableCapturePort
from plaineda.capture.ports import SchematicObservation as PortableSchematicObservation
from plaineda.capture.report import record_runtime_failure
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, dumps, loads, sequence, table
from plaineda.core.geometry import Point
from plaineda.core.transactions import content_digest
from plaineda.native.capture.flat import Observation as FlatObservation
from plaineda.native.capture.port import (
    CapturePort as NativeCapturePort,
)
from plaineda.native.capture.port import (
    NativeCapture,
    SchematicObservation,
    connect,
)
from plaineda.schematic import engine as schematic
from plaineda.schematic.model import Instance
from plaineda.symbol import engine as symbol
from plaineda.symbol.comparison import collection as collection_state
from plaineda.symbol.images import Bitmap, Image
from tests.fixtures.capture_images import bitmap
from tests.support import temporary_directory

BINDINGS = capture_bindings()


class FakeCapture:
    def __init__(
        self, value, *, failure="", changed=False, changed_number=False, after_observe=None
    ):
        self.value = value
        self.events = []
        self.failure = failure
        self.changed = changed
        self.changed_number = changed_number
        self.after_observe = after_observe

    def record(self, operation):
        self.events.append(operation)
        if operation == self.failure:
            raise PlainEDAError("FAKE_CAPTURE_REFUSAL", "Independent gate refused the result.")

    def plan_symbols(self, value, path):
        self.record("plan-symbols")
        path.write_bytes(b"constructed plan")
        self.value = value
        return value

    def materialize_symbols(self, value, plan, native, directory):
        self.record("write-symbols")
        native.write_bytes(b"materialized OLB")

    def observe_symbols(self, native, directory):
        self.record("observe-symbols")
        if not native.is_file():
            raise AssertionError("Observation must receive an actual materialized file")
        if self.after_observe:
            self.after_observe()
        if self.changed_number:
            first, *others = self.value.symbols
            mapping, *remaining = first.mappings
            position, _ = mapping.numbers[0]
            changed_mapping = replace(mapping, numbers=((position, "999"), *mapping.numbers[1:]))
            return replace(
                self.value,
                symbols=(replace(first, mappings=(changed_mapping, *remaining)), *others),
            )
        if self.changed:
            first, *others = self.value.symbols
            return replace(self.value, symbols=(replace(first, name="Changed"), *others))
        return self.value

    def plan_schematic(self, value, path):
        self.record("plan-schematic")
        path.write_bytes(b"constructed plan")
        self.value = value
        return value

    def materialize_schematic(self, value, plan, native, directory):
        self.record("write-schematic")
        native.write_bytes(b"materialized DSN")

    def observe_schematic(self, native, directory):
        self.record("observe-schematic")
        if not native.is_file():
            raise AssertionError("Observation must reopen an actual file")
        value = (
            replace(self.value, pages=(replace(self.value.pages[0], name="Changed"),))
            if self.changed
            else self.value
        )
        return SchematicObservation(value, Mock())

    def verify_topology(self, expected, observed):
        self.record("verify-topology")

    def verify_flat(self, expected, native, directory):
        self.record("verify-flat")


class CapturePortTests(unittest.TestCase):
    def _assert_source_write_refused(self, expected, mutate, *, write_number=1, field=""):
        writer = symbol.write_collection
        writes = 0

        def write(value, path):
            nonlocal writes
            result = writer(value, path)
            writes += 1
            if writes == write_number:
                mutate(path)
                symbol.load_collection(path)
            return result

        with temporary_directory() as root:
            native = root / "source.olb"
            native.write_bytes(b"original OLB")
            destination = root / "sources"
            symbol.write_collection(expected, destination / "collection.toml")
            before = content_digest(destination)
            with (
                patch.object(symbol, "write_collection", side_effect=write),
                self.assertRaises(PlainEDAError) as caught,
            ):
                symbol.extract(
                    native,
                    destination,
                    root / "state",
                    FakeCapture(expected),
                    BINDINGS.symbol_projection,
                    replace=True,
                    mode="normal" if write_number == 1 else "debug",
                )
            diagnostic = caught.exception.diagnostic
            self.assertEqual(diagnostic.code, "CANONICAL_ROUNDTRIP_MISMATCH")
            if field:
                self.assertIn(field, diagnostic.location)
            self.assertEqual(writes, write_number)
            self.assertEqual(native.read_bytes(), b"original OLB")
            self.assertEqual(content_digest(destination), before)
            report = tomllib.loads(Path(diagnostic.report_path).read_text(encoding="utf-8"))
            failed = [row["name"] for row in report["stages"] if row["status"] == "FAIL"]
            stage = (
                "canonical_source_validation"
                if write_number == 1
                else f"generation_{write_number - 1}_independent_extract"
            )
            self.assertEqual(failed, [stage])
            self.assertFalse(report["canonical_source_published"])
            return diagnostic

    def _assert_schematic_write_refused(self, expected, mutate, *, write_number=1, field=""):
        writer = schematic.write_sources
        writes = 0

        def write(value, path):
            nonlocal writes
            result = writer(value, path)
            writes += 1
            if writes == write_number:
                mutate(result)
                schematic.load(result)
            return result

        with temporary_directory() as root:
            native = root / "source.dsn"
            native.write_bytes(b"original DSN")
            destination = root / "sources"
            schematic.write_sources(expected, destination)
            before = content_digest(destination)
            with (
                patch.object(schematic, "write_sources", side_effect=write),
                self.assertRaises(PlainEDAError) as caught,
            ):
                schematic.extract(
                    native,
                    destination,
                    root / "state",
                    FakeCapture(expected),
                    BINDINGS.schematic_projection,
                    replace=True,
                    mode="normal" if write_number == 1 else "debug",
                )
            diagnostic = caught.exception.diagnostic
            self.assertEqual(diagnostic.code, "CANONICAL_ROUNDTRIP_MISMATCH")
            self.assertIn(field, diagnostic.location)
            self.assertEqual(writes, write_number)
            self.assertEqual(native.read_bytes(), b"original DSN")
            self.assertEqual(content_digest(destination), before)
            report = tomllib.loads(Path(diagnostic.report_path).read_text(encoding="utf-8"))
            stage = (
                "canonical_source_validation"
                if write_number == 1
                else f"generation_{write_number - 1}_independent_extract"
            )
            self.assertEqual(
                [row["name"] for row in report["stages"] if row["status"] == "FAIL"], [stage]
            )
            self.assertFalse(report["canonical_source_published"])

    def test_each_schematic_write_preserves_its_observed_identity(self):
        expected = schematic.load(
            ROOT / "docs/examples/schematic/two-channels/schematic.toml"
        ).value
        self.assertEqual((expected.id, expected.name), ("two-channels", "TwoChannels"))
        for field in ("id", "name"):
            for write_number in (1, 2, 3):
                with self.subTest(field=field, write_number=write_number):

                    def mutate(path, field=field):
                        document = loads(path.read_text(encoding="utf-8"))
                        path.write_text(
                            dumps(document.with_field(field, "Changed")), encoding="utf-8"
                        )

                    self._assert_schematic_write_refused(
                        expected, mutate, write_number=write_number, field=field
                    )

    def test_schematic_writer_checks_each_new_native_name_against_its_own_observation(self):
        expected = schematic.load(ROOT / "docs/examples/schematic/blank/schematic.toml").value
        port = FakeCapture(expected)
        observe = port.observe_schematic
        names = []

        def renamed(native, directory):
            observed = observe(native, directory)
            name = f"Native{len(names)}"
            names.append(name)
            return replace(observed, value=replace(observed.value, id=name.lower(), name=name))

        port.observe_schematic = renamed
        with temporary_directory() as root:
            native = root / "source.dsn"
            native.write_bytes(b"original DSN")
            source = schematic.extract(
                native,
                root / "sources",
                root / "state",
                port,
                BINDINGS.schematic_projection,
                mode="debug",
            )
            loaded = schematic.load(source).value
            self.assertEqual((loaded.id, loaded.name), ("native0", "Native0"))
            self.assertEqual(len(names), 5)

    def test_inferred_scene_cannot_be_serialized_as_an_explicit_page_list(self):
        expected = schematic.load(ROOT / "docs/examples/schematic/blank/schematic.toml").value
        self.assertEqual(expected.scenes, ())

        def mutate(path):
            document = loads(path.read_text(encoding="utf-8"))
            scenes = tuple(
                Table((("name", scene.name), ("pages", scene.pages)))
                for scene in expected.memberships
            )
            path.write_text(dumps(document.with_field("scenes", scenes)), encoding="utf-8")

        self._assert_schematic_write_refused(expected, mutate, field="scenes")

    def test_schematic_images_relocate_without_losing_definition_ownership(self):
        expected = schematic.load(
            ROOT / "docs/examples/schematic/two-channels/schematic.toml"
        ).value
        definition = expected.symbols[0]
        unit = definition.units[0]
        image = Image(
            Point(3, 5), (Point(-2, 1), Point(13, 17)), Bitmap.decode(bitmap(), "native.bmp")
        )
        unit = replace(unit, views=(replace(unit.views[0], images=(image,)), *unit.views[1:]))
        definition = replace(definition, units=(unit, *definition.units[1:]))
        first = replace(
            expected.pages[0],
            symbols=(definition,),
            images=(image,),
            instances=(
                *expected.pages[0].instances,
                Instance("BITMAP1", unit, unit.id, Point(700, 900)),
            ),
        )
        # Keep other Pages resolvable while making the first Page's definition private.
        other_pages = tuple(replace(page, symbols=(definition,)) for page in expected.pages[1:])
        expected = replace(expected, symbols=expected.symbols[1:], pages=(first, *other_pages))
        with temporary_directory() as root:
            native = root / "source.dsn"
            native.write_bytes(b"original DSN")
            source = schematic.extract(
                native,
                root / "sources",
                root / "state",
                FakeCapture(expected),
                BINDINGS.schematic_projection,
            )
            moved = root / "relocated"
            shutil.move(source.parent, moved)
            loaded = schematic.load(moved / source.name)
            self.assertNotIn(definition.id, {item.id for item in loaded.value.symbols})
            page = loaded.value.pages[0]
            local = page.instances[-1].definition
            self.assertEqual(local.id, unit.id)
            for actual in (
                page.images[0],
                page.symbols[0].units[0].views[0].images[0],
                local.views[0].images[0],
            ):
                self.assertEqual(
                    (actual.asset.content, actual.at, actual.bounds),
                    (image.asset.content, image.at, image.bounds),
                )
            self.assertTrue(all(item.path.is_relative_to(moved) for item in loaded.snapshot.inputs))

        def mutate(path):
            loaded = schematic.load(path).value
            private = loaded.pages[0].symbols[0]
            changed = replace(
                loaded,
                symbols=(*loaded.symbols, private),
                pages=tuple(replace(page, symbols=()) for page in loaded.pages),
            )
            from plaineda.schematic.source import write_sources

            rewritten = path.parent.parent / "rewritten"
            write_sources(changed, rewritten)
            shutil.copytree(rewritten, path.parent, dirs_exist_ok=True)

        self._assert_schematic_write_refused(expected, mutate, field="symbols")

    def test_schematic_image_owners_preserve_content_and_refuse_nearby_changes(self):
        blank = schematic.load(ROOT / "docs/examples/schematic/blank/schematic.toml").value
        definition = symbol.load_collection(
            ROOT / "docs/examples/symbol/blank/symbol.toml"
        ).value.symbols[0]
        image = Image(
            Point(3, 5), (Point(-2, 1), Point(13, 17)), Bitmap.decode(bitmap(), "native.bmp")
        )
        unit = definition.units[0]
        unit = replace(unit, views=(replace(unit.views[0], images=(image,)),))
        definition = replace(definition, units=(unit,))
        for owner in ("page", "private", "root", "inline"):
            page = blank.pages[0]
            if owner == "page":
                page = replace(page, images=(image,))
            elif owner == "private":
                page = replace(page, symbols=(definition,))
            elif owner == "inline":
                page = replace(page, instances=(Instance("U1", unit, unit.id, Point(7, 9)),))
            expected = replace(
                blank, pages=(page,), symbols=(definition,) if owner == "root" else ()
            )
            with self.subTest(owner=owner), temporary_directory() as root:
                native = root / "source.dsn"
                native.write_bytes(b"original DSN")
                source = schematic.extract(
                    native,
                    root / "sources",
                    root / "state",
                    FakeCapture(expected),
                    BINDINGS.schematic_projection,
                )
                from plaineda.schematic.comparison import state

                moved = root / "relocated"
                shutil.move(source.parent, moved)
                resolved = schematic.load(moved / source.name)
                resolved.snapshot.verify()
                self.assertTrue(
                    all(item.path.is_relative_to(moved) for item in resolved.snapshot.inputs)
                )
                loaded = resolved.value
                self.assertEqual(state(expected, published=True), state(loaded, published=True))
                self.assertNotEqual(state(expected), state(loaded))
                if owner == "inline":
                    local = loaded.pages[0].instances[0].definition
                    self.assertEqual(local.id, unit.id)
                    actual = local.views[0].images[0]
                    self.assertEqual(
                        (actual.asset.content, actual.at, actual.bounds),
                        (image.asset.content, image.at, image.bounds),
                    )
            for change, field in (
                ("content", "sha256"),
                ("anchor", "at"),
                ("bounds", "bounds"),
                ("external", "external.bmp"),
            ):
                with self.subTest(owner=owner, change=change):

                    def mutate(path, change=change):
                        source = next(
                            p
                            for p in path.parent.rglob("*.toml")
                            if 'media_type = "image/bmp"' in p.read_text(encoding="utf-8")
                        )
                        text = source.read_text(encoding="utf-8")
                        if change == "content":
                            asset = next(path.parent.rglob("*.bmp"))
                            content = bitmap(0, 255)
                            asset.write_bytes(content)
                            text = text.replace(
                                f'sha256 = "{image.asset.digest}"',
                                f'sha256 = "{Bitmap.decode(content).digest}"',
                            )
                        elif change == "anchor":
                            text = text.replace("at = [3, 5]", "at = [4, 5]")
                        elif change == "bounds":
                            text = text.replace("[13, 17]", "[14, 17]")
                        else:
                            external = path.parent.parent / "external.bmp"
                            external.write_bytes(image.asset.content)
                            import re

                            text = re.sub(
                                r'ref = "[^"\n]*\.bmp"', f'ref = "{external.as_posix()}"', text
                            )
                        source.write_text(text, encoding="utf-8")

                    self._assert_schematic_write_refused(expected, mutate, field=field)

    def test_inline_unit_image_comparison_ignores_only_published_locators(self):
        from plaineda.schematic.comparison import state

        expected = schematic.load(ROOT / "docs/examples/schematic/blank/schematic.toml").value
        unit = (
            symbol.load_collection(ROOT / "docs/examples/symbol/blank/symbol.toml")
            .value.symbols[0]
            .units[0]
        )
        image = Image(
            Point(3, 5), (Point(-2, 1), Point(13, 17)), Bitmap.decode(bitmap(), "native.bmp")
        )

        def design(selected):
            local = replace(unit, views=(replace(unit.views[0], images=(selected,)),))
            instance = Instance("U1", local, local.id, Point(7, 9))
            return replace(expected, pages=(replace(expected.pages[0], instances=(instance,)),))

        before = design(image)
        moved = design(replace(image, asset=replace(image.asset, locator="assets/moved.bmp")))
        self.assertEqual(state(before, published=True), state(moved, published=True))
        self.assertNotEqual(state(before), state(moved))
        for changed in (
            replace(image, at=Point(4, 5)),
            replace(image, bounds=(Point(-2, 1), Point(14, 17))),
            replace(image, asset=Bitmap.decode(bitmap(0, 255), "native.bmp")),
        ):
            self.assertNotEqual(
                state(before, published=True), state(design(changed), published=True)
            )

    def test_each_symbol_source_write_preserves_the_observed_pin_selector(self):
        expected = symbol.load_collection(
            ROOT / "docs/examples/symbol/dual-amplifier/symbol.toml"
        ).value

        def mutate(path):
            unit = next(path.parent.rglob("A.toml"))
            text = unit.read_text(encoding="utf-8")
            self.assertIn('id = "plus"', text)
            unit.write_text(text.replace('id = "plus"', 'id = "renamed-plus"'), encoding="utf-8")
            loaded = symbol.load_collection(path).value.symbols[0]
            self.assertEqual(loaded.units[0].views[0].pins[0].id, "renamed-plus")
            self.assertEqual(loaded.mappings[0].numbers[0], (0, "3"))

        for write_number in (1, 2, 3):
            with self.subTest(write_number=write_number):
                diagnostic = self._assert_source_write_refused(
                    expected, mutate, write_number=write_number, field="pins["
                )
                self.assertTrue(diagnostic.location.endswith(".id"))
                self.assertIn("'plus' -> 'renamed-plus'", diagnostic.message)

    def test_source_validation_preserves_explicit_collection_defaults(self):
        expected = symbol.load_collection(ROOT / "docs/examples/symbol/blank/symbol.toml").value
        expected = replace(expected, defaults=Table((("drawn_primitive", False),)))

        def mutate(path):
            document = loads(path.read_text(encoding="utf-8"))
            path.write_text(dumps(document.without("defaults")), encoding="utf-8")

        self._assert_source_write_refused(expected, mutate, field="defaults.drawn_primitive")

    def test_source_write_rejects_valid_symbol_unit_and_physical_mapping_changes(self):
        expected = symbol.load_collection(
            ROOT / "docs/examples/symbol/dual-amplifier/symbol.toml"
        ).value
        first = expected.symbols[0]
        unit, *units = first.units
        mapping, *mappings = first.mappings
        variants = (
            (replace(first, id="renamed-symbol"), "symbols[0].id"),
            (
                replace(
                    first,
                    units=(replace(unit, id="renamed-A"), *units),
                    mappings=(replace(mapping, unit="renamed-A"), *mappings),
                ),
                "mappings[0].unit",
            ),
            (
                replace(
                    first,
                    mappings=(
                        replace(mapping, numbers=((0, "33"), *mapping.numbers[1:])),
                        *mappings,
                    ),
                ),
                "numbers[0].number",
            ),
            (replace(first, units=tuple(reversed(first.units))), "units[0].id"),
        )
        writer = symbol.write_collection
        for changed, field in variants:
            with self.subTest(field=field):

                def mutate(path, changed=changed):
                    writer(replace(expected, symbols=(changed,)), path)

                self._assert_source_write_refused(expected, mutate, field=field)

    def test_native_regenerated_pin_ids_are_checked_against_their_own_source_write(self):
        expected = symbol.load_collection(
            ROOT / "docs/examples/symbol/dual-amplifier/symbol.toml"
        ).value

        class RegeneratingCapture(FakeCapture):
            def observe_symbols(self, native, directory):
                value = super().observe_symbols(native, directory)
                first, *others = value.symbols
                unit, *units = first.units
                view, *views = unit.views
                pin, *pins = view.pins
                changed = replace(pin, id=f"native-pin-{len(self.events)}")
                return replace(
                    value,
                    symbols=(
                        replace(
                            first,
                            units=(
                                replace(unit, views=(replace(view, pins=(changed, *pins)), *views)),
                                *units,
                            ),
                        ),
                        *others,
                    ),
                )

        writer = symbol.write_collection
        written_ids = []

        def write(value, path):
            result = writer(value, path)
            loaded = symbol.load_collection(result).value
            pin_id = value.symbols[0].units[0].views[0].pins[0].id
            self.assertEqual(loaded.symbols[0].units[0].views[0].pins[0].id, pin_id)
            self.assertEqual(loaded.symbols[0].mappings[0].numbers[0], (0, "3"))
            written_ids.append(pin_id)
            return result

        with (
            temporary_directory() as root,
            patch.object(symbol, "write_collection", side_effect=write),
        ):
            native = root / "source.olb"
            native.write_bytes(b"original OLB")
            result = symbol.extract(
                native,
                root / "sources",
                root / "state",
                RegeneratingCapture(expected),
                BINDINGS.symbol_projection,
                mode="debug",
            )
            self.assertEqual(
                symbol.load_collection(result).value.symbols[0].units[0].views[0].pins[0].id,
                written_ids[0],
            )
            self.assertEqual(len(written_ids), 3)
            self.assertEqual(len(set(written_ids)), 3)
            self.assertEqual(native.read_bytes(), b"original OLB")

    def test_published_images_preserve_bytes_placement_and_bounds_after_relocation(self):
        expected = symbol.load_collection(ROOT / "docs/examples/symbol/blank/symbol.toml").value
        first = expected.symbols[0]
        unit = first.units[0]
        images = tuple(
            Image(Point(3, 5), (Point(-2, 1), Point(13, 17)), Bitmap.decode(content, locator))
            for content, locator in ((bitmap(), "native-z.bmp"), (bitmap(0, 255), "native-a.bmp"))
        )
        view = replace(unit.views[0], images=images)
        expected = replace(
            expected, symbols=(replace(first, units=(replace(unit, views=(view,)),)),)
        )
        with temporary_directory() as root:
            native = root / "source.olb"
            native.write_bytes(b"original OLB")
            source = symbol.extract(
                native,
                root / "sources",
                root / "state",
                FakeCapture(expected),
                BINDINGS.symbol_projection,
                mode="debug",
            )
            moved = root / "relocated"
            shutil.move(source.parent, moved)
            loaded = symbol.load_collection(moved / source.name)
            actual = loaded.value.symbols[0].units[0].views[0].images
            self.assertEqual(len(actual), 2)
            for observed, published in zip(images, actual, strict=True):
                self.assertEqual(published.asset.content, observed.asset.content)
                self.assertEqual(published.at, observed.at)
                self.assertEqual(published.bounds, observed.bounds)
                self.assertNotEqual(published.asset.locator, observed.asset.locator)
            self.assertTrue(all(item.path.is_relative_to(moved) for item in loaded.snapshot.inputs))
            self.assertEqual(
                collection_state(expected.symbols, expected.defaults, published=True),
                collection_state(loaded.value.symbols, loaded.value.defaults, published=True),
            )
            self.assertNotEqual(
                collection_state(expected.symbols, expected.defaults),
                collection_state(loaded.value.symbols, loaded.value.defaults),
            )

    def test_changed_image_content_placement_bounds_and_external_assets_refuse_publication(self):
        expected = symbol.load_collection(
            ROOT / "docs/examples/symbol/dual-amplifier/symbol.toml"
        ).value
        first = expected.symbols[0]
        unit, *units = first.units
        view, *views = unit.views
        image = Image(
            Point(3, 5), (Point(-2, 1), Point(13, 17)), Bitmap.decode(bitmap(), "native.bmp")
        )
        expected = replace(
            expected,
            symbols=(
                replace(
                    first,
                    units=(replace(unit, views=(replace(view, images=(image,)), *views)), *units),
                ),
            ),
        )
        for change, field in (
            ("content", "sha256"),
            ("anchor", ".at["),
            ("bounds", ".bounds["),
            ("external", ""),
        ):
            with self.subTest(change=change):

                def mutate(path, change=change):
                    owner = next(path.parent.rglob("A.toml"))
                    document = loads(owner.read_text(encoding="utf-8"))
                    row = table(sequence(document.require("images"))[0])
                    asset = table(row.require("asset"))
                    target = owner.parent / str(asset.require("ref"))
                    if change == "content":
                        content = bitmap(0, 255)
                        target.write_bytes(content)
                        row = row.with_field(
                            "asset", asset.with_field("sha256", Bitmap.decode(content).digest)
                        )
                    elif change == "anchor":
                        row = row.with_field("at", (4, 5))
                    elif change == "bounds":
                        row = row.with_field("bounds", ((-2, 1), (14, 17)))
                    else:
                        external = path.parent.parent / "external.bmp"
                        external.write_bytes(image.asset.content)
                        row = row.with_field("asset", asset.with_field("ref", external.as_posix()))
                    owner.write_text(dumps(document.with_field("images", (row,))), encoding="utf-8")

                self._assert_source_write_refused(expected, mutate, field=field)

    def test_symbol_engine_can_build_and_extract_through_a_fake_port(self):
        source = ROOT / "docs/examples/symbol/dual-amplifier/symbol.toml"
        expected = symbol.load_collection(source).value
        port = FakeCapture(expected)
        with temporary_directory() as root:
            native = root / "library.olb"
            symbol.build(source, native, root / "build-state", port, BINDINGS.symbol_projection)
            rebuilt = symbol.extract(
                native,
                root / "sources",
                root / "extract-state",
                port,
                BINDINGS.symbol_projection,
            )
            loaded = symbol.load_collection(rebuilt).value.symbols[0]
            self.assertEqual(loaded.units[0].id, "A")
            self.assertEqual(loaded.units[0].views[0].name, "normal")
            self.assertEqual(loaded.units[0].views[0].pins[0].id, "plus")
            self.assertEqual(loaded.units[0].views[0].pins[0].position, 0)
            self.assertEqual(loaded.mappings[0].numbers[0], (0, "3"))
            self.assertEqual(
                symbol.semantic_state(
                    symbol.load_collection(rebuilt).value,
                    projection=BINDINGS.symbol_projection,
                ),
                symbol.semantic_state(expected, projection=BINDINGS.symbol_projection),
            )
        self.assertEqual(
            port.events, ["plan-symbols", "write-symbols", "observe-symbols", "observe-symbols"]
        )

    def test_schematic_engine_keeps_both_independent_gates_after_materialization(self):
        source = ROOT / "docs/examples/schematic/two-channels/schematic.toml"
        port = FakeCapture(schematic.load(source).value)
        with temporary_directory() as root:
            native = root / "design.dsn"
            schematic.build(source, native, root / "state", port, BINDINGS.schematic_projection)
            self.assertEqual(native.read_bytes(), b"materialized DSN")
        self.assertEqual(
            port.events,
            [
                "plan-schematic",
                "write-schematic",
                "observe-schematic",
                "verify-topology",
                "verify-flat",
            ],
        )

    def test_schematic_extraction_checks_topology_and_flat_before_publishing(self):
        source = ROOT / "docs/examples/schematic/two-channels/schematic.toml"
        port = FakeCapture(schematic.load(source).value)
        with temporary_directory() as root:
            native = root / "source.dsn"
            native.write_bytes(b"original native work")
            extracted = schematic.extract(
                native,
                root / "sources",
                root / "state",
                port,
                BINDINGS.schematic_projection,
            )
            self.assertTrue(extracted.is_file())
            self.assertEqual(native.read_bytes(), b"original native work")
        self.assertEqual(port.events, ["observe-schematic", "verify-topology", "verify-flat"])

    def test_symbol_debug_runs_two_source_only_generations_before_publication(self):
        source = ROOT / "docs/examples/symbol/dual-amplifier/symbol.toml"
        expected = symbol.load_collection(source).value
        port = FakeCapture(expected)
        with temporary_directory() as root:
            native = root / "source.olb"
            native.write_bytes(b"original OLB")
            original = native.read_bytes()
            result = symbol.extract(
                native,
                root / "sources",
                root / "state",
                port,
                BINDINGS.symbol_projection,
                mode="debug",
            )
            self.assertTrue(result.is_file())
            self.assertEqual(native.read_bytes(), original)
            reports = tuple((root / "state" / "extraction-reports").glob("*.toml"))
            self.assertEqual(len(reports), 1)
            report = tomllib.loads(reports[0].read_text(encoding="utf-8"))
            self.assertEqual(report["mode"], "debug")
            self.assertEqual(report["operation_status"], "COMPLETED")
            self.assertTrue(report["canonical_source_published"])
            self.assertTrue(report["input_unchanged"])
            stages = {row["name"]: row["status"] for row in report["stages"]}
            for name in (
                "generation_1_source_only_build_reopen",
                "generation_1_independent_extract",
                "generation_1_source_comparison",
                "generation_2_source_only_build_reopen",
                "generation_2_independent_extract",
                "generation_2_source_comparison",
            ):
                self.assertEqual(stages[name], "PASS")

    def test_schematic_debug_runs_topology_checked_generations_before_publication(self):
        source = ROOT / "docs/examples/schematic/two-channels/schematic.toml"
        expected = schematic.load(source).value
        port = FakeCapture(expected)
        with temporary_directory() as root:
            native = root / "source.dsn"
            native.write_bytes(b"original DSN")
            original = native.read_bytes()
            result = schematic.extract(
                native,
                root / "sources",
                root / "state",
                port,
                BINDINGS.schematic_projection,
                mode="debug",
            )
            self.assertTrue(result.is_file())
            self.assertEqual(native.read_bytes(), original)
            report = tomllib.loads(
                next((root / "state" / "extraction-reports").glob("*.toml")).read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(report["operation_status"], "COMPLETED")
            stages = {row["name"]: row["status"] for row in report["stages"]}
            for name in (
                "native_topology_verification",
                "native_flat_verification",
                "generation_1_source_comparison",
                "generation_2_source_comparison",
            ):
                self.assertEqual(stages[name], "PASS")

    def test_capture_debug_failure_keeps_source_unpublished_and_reports_stage(self):
        source = ROOT / "docs/examples/symbol/blank/symbol.toml"
        expected = symbol.load_collection(source).value
        port = FakeCapture(expected, failure="plan-symbols")
        with temporary_directory() as root:
            native = root / "source.olb"
            native.write_bytes(b"original OLB")
            with self.assertRaises(PlainEDAError) as caught:
                symbol.extract(
                    native,
                    root / "sources",
                    root / "state",
                    port,
                    BINDINGS.symbol_projection,
                    mode="debug",
                )
            self.assertFalse((root / "sources").exists())
            self.assertEqual(native.read_bytes(), b"original OLB")
            report_path = Path(caught.exception.diagnostic.report_path)
            report = tomllib.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["operation_status"], "FAILED")
            failed = [row for row in report["stages"] if row["status"] == "FAIL"]
            self.assertEqual(
                [row["name"] for row in failed], ["generation_1_source_only_build_reopen"]
            )

    def test_capture_runtime_timeout_report_measures_and_preserves_existing_output(self):
        with temporary_directory() as root:
            native = root / "source.olb"
            native.write_bytes(b"original OLB")
            destination = root / "sources"
            destination.mkdir()
            (destination / "collection.toml").write_text("previous", encoding="utf-8")
            report_path = root / "state" / "extraction-reports" / "timeout.toml"
            error = PlainEDAError("NATIVE_TIMEOUT", "Capture exceeded the selected timeout.")
            record_runtime_failure(
                report_path,
                native,
                destination,
                "symbol",
                "debug",
                error,
                replace=True,
                keep_previous=True,
            )
            report = tomllib.loads(report_path.read_text(encoding="utf-8"))
            stages = {row["name"]: row for row in report["stages"]}
            self.assertEqual(report["operation_status"], "BLOCKED")
            self.assertEqual(report["publication_status"], "PREVIOUS_GENERATION_PRESERVED")
            self.assertTrue(report["input_unchanged"])
            self.assertEqual(report["flags"], {"keep_previous": True, "replace": True})
            self.assertEqual(stages["capture_runtime_resolution"]["status"], "BLOCKED")
            self.assertEqual(stages["native_input_validation"]["status"], "NOT_RUN")
            self.assertEqual(
                (destination / "collection.toml").read_text(encoding="utf-8"), "previous"
            )

    def test_a_native_semantic_mismatch_preserves_the_previous_symbol_output(self):
        source = ROOT / "docs/examples/symbol/blank/symbol.toml"
        port = FakeCapture(symbol.load_collection(source).value, changed=True)
        with temporary_directory() as root:
            native = root / "library.olb"
            native.write_bytes(b"previous library")
            with self.assertRaises(PlainEDAError) as caught:
                symbol.build(
                    source,
                    native,
                    root / "state",
                    port,
                    BINDINGS.symbol_projection,
                    replace=True,
                )
            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_SEMANTIC_MISMATCH")
            self.assertEqual(native.read_bytes(), b"previous library")

    def test_a_changed_physical_pin_number_preserves_the_previous_symbol_output(self):
        source = ROOT / "docs/examples/symbol/dual-amplifier/symbol.toml"
        expected = symbol.load_collection(source).value
        port = FakeCapture(expected, changed_number=True)
        with temporary_directory() as root:
            native = root / "library.olb"
            native.write_bytes(b"previous library")
            with self.assertRaises(PlainEDAError) as caught:
                symbol.build(
                    source,
                    native,
                    root / "state",
                    port,
                    BINDINGS.symbol_projection,
                    replace=True,
                )
            self.assertEqual(caught.exception.diagnostic.code, "NATIVE_SEMANTIC_MISMATCH")
            self.assertEqual(native.read_bytes(), b"previous library")

    def test_topology_and_flat_refusals_report_the_stage_and_preserve_previous_sources(self):
        source = ROOT / "docs/examples/schematic/blank/schematic.toml"
        for failure, stage in (
            ("verify-topology", "native_topology_verification"),
            ("verify-flat", "native_flat_verification"),
        ):
            port = FakeCapture(schematic.load(source).value, failure=failure)
            with self.subTest(failure=failure), temporary_directory() as root:
                native = root / "source.dsn"
                native.write_bytes(b"native work")
                destination = root / "sources"
                destination.mkdir()
                previous = destination / "schematic.toml"
                previous.write_text("previous source", encoding="utf-8")
                with self.assertRaises(PlainEDAError) as caught:
                    schematic.extract(
                        native,
                        destination,
                        root / "state",
                        port,
                        BINDINGS.schematic_projection,
                        replace=True,
                    )
                self.assertEqual(caught.exception.diagnostic.code, "FAKE_CAPTURE_REFUSAL")
                report = tomllib.loads(
                    Path(caught.exception.diagnostic.report_path).read_text(encoding="utf-8")
                )
                stages = {row["name"]: row["status"] for row in report["stages"]}
                self.assertEqual(stages[stage], "FAIL")
                self.assertEqual(report["publication_status"], "PREVIOUS_GENERATION_PRESERVED")
                self.assertEqual(previous.read_text(encoding="utf-8"), "previous source")
                self.assertEqual(native.read_bytes(), b"native work")

    def test_each_schematic_gate_can_refuse_publication_without_losing_previous_work(self):
        source = ROOT / "docs/examples/schematic/blank/schematic.toml"
        for failure in ("observe-schematic", "verify-topology", "verify-flat", "semantics"):
            port = FakeCapture(
                schematic.load(source).value, failure=failure, changed=failure == "semantics"
            )
            with self.subTest(failure=failure), temporary_directory() as root:
                native = root / "design.dsn"
                native.write_bytes(b"previous design")
                with self.assertRaises(PlainEDAError):
                    schematic.build(
                        source,
                        native,
                        root / "state",
                        port,
                        BINDINGS.schematic_projection,
                        replace=True,
                    )
                self.assertEqual(native.read_bytes(), b"previous design")
                if failure == "verify-topology":
                    self.assertNotIn("verify-flat", port.events)

    def test_source_change_during_observation_cannot_publish_a_stale_build(self):
        with temporary_directory() as root:
            source = root / "symbol.toml"
            source.write_bytes((ROOT / "docs/examples/symbol/blank/symbol.toml").read_bytes())
            native = root / "library.olb"
            native.write_bytes(b"previous library")
            port = FakeCapture(
                symbol.load_collection(source).value,
                after_observe=lambda: source.write_bytes(b"# concurrent edit\n"),
            )
            with self.assertRaises(PlainEDAError) as caught:
                symbol.build(
                    source,
                    native,
                    root / "state",
                    port,
                    BINDINGS.symbol_projection,
                    replace=True,
                )
            self.assertEqual(caught.exception.diagnostic.code, "INPUT_CHANGED")
            self.assertEqual(native.read_bytes(), b"previous library")
            self.assertEqual(source.read_bytes(), b"# concurrent edit\n")

    def test_factory_discovers_one_runtime_and_passes_it_to_the_adapter(self):
        runtime = Mock()
        with patch(
            "plaineda.native.capture.port.Runtime.discover", return_value=runtime
        ) as discover:
            capture = connect(Path("selected-runtime"), 45)
        discover.assert_called_once_with(Path("selected-runtime"), 45)
        self.assertIsInstance(capture, NativeCapture)
        self.assertIs(capture.runtime, runtime)

    def test_native_import_path_reexports_the_portable_contract_and_observation(self):
        self.assertIs(PortableCapturePort, NativeCapturePort)
        self.assertIs(PortableSchematicObservation, SchematicObservation)

    def test_real_port_keeps_topology_and_flat_observation_failures_visible(self):
        value = schematic.load(ROOT / "docs/examples/schematic/blank/schematic.toml").value
        capture = NativeCapture(Mock())
        refusal = PlainEDAError("INDEPENDENT_MISMATCH", "Changed native connectivity.")
        with patch("plaineda.native.capture.port.topology.verify", side_effect=refusal):
            with self.assertRaises(PlainEDAError) as caught:
                capture.verify_topology(value, SchematicObservation(value, Mock()))
            self.assertIs(caught.exception, refusal)
        with (
            patch(
                "plaineda.native.capture.port.flat.observe",
                return_value=FlatObservation((), (), ()),
            ) as observe,
            patch("plaineda.native.capture.port.flat.verify", side_effect=refusal),
        ):
            with self.assertRaises(PlainEDAError) as caught:
                capture.verify_flat(value, Path("native.dsn"), Path("observation"))
            self.assertIs(caught.exception, refusal)
            observe.assert_called_once_with(
                Path("native.dsn"), capture.runtime, Path("observation")
            )
