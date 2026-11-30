"""Footprint provenance follows native keys through normalized recipe views."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from plaineda.application import Context, registry
from plaineda.cli import main
from plaineda.core.composition import field_path, lookup
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import canonical_json, dumps, freeze, load, sequence, table
from plaineda.core.resolution import EMPTY_RESOLVER
from tests.support import temporary_directory

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "docs/examples/footprint/contacts-basics"


def query(manifest: Path, field: str) -> dict:
    output = io.StringIO()
    with redirect_stdout(output):
        status = main(["why", str(manifest), field, "--json"])
    result = json.loads(output.getvalue())
    if status:
        raise AssertionError(result)
    return result


def padstack(name: str, *, top: int, bottom: int) -> str:
    return (
        'schema = "plaineda/footprint-padstack/1"\n'
        f'name = "{name}"\nusage = "SMD"\n\n[drill]\nkind = "NONE"\n\n'
        '[[pads]]\ncategory = "REGULAR"\ndiameter = 2\n'
        f'offset_x = {top}\noffset_y = 0\nselector = "TOP"\nshape = "CIRCLE"\n\n'
        '[[pads]]\ncategory = "REGULAR"\ndiameter = 3\n'
        f'offset_x = {bottom}\noffset_y = 0\nselector = "BOTTOM"\nshape = "CIRCLE"\n'
    )


def recipe_package(root: Path, *, relation: str, selected_profile: bool) -> Path:
    package = root / "package"
    shutil.copytree(EXAMPLE, package)
    sources = package / "footprint.sources"
    (sources / "padstacks").mkdir(exist_ok=True)
    base = sources / "padstacks" / "a-base.toml"
    base.write_text(padstack("A.DOT", top=10, bottom=20), encoding="utf-8")
    (sources / "padstacks" / "a.toml").write_text(
        'schema = "plaineda/composition/1"\ndomain = "padstack"\n'
        '[[compose]]\nsource = "a-base.toml"\nschema = "plaineda/footprint-padstack/1"\n'
        '[[compose]]\nset = { "pads[selector=TOP].offset_x" = 10 }\n',
        encoding="utf-8",
    )
    if selected_profile:
        b = (
            "[profiles.normal]\n"
            'schema = "plaineda/footprint-padstack/1"\nname = "B.DOT"\nusage = "SMD"\n'
            '[profiles.normal.drill]\nkind = "NONE"\n'
            '[[profiles.normal.pads]]\ncategory = "REGULAR"\ndiameter = 4\n'
            'offset_x = 30\noffset_y = 0\nselector = "BOTTOM"\nshape = "CIRCLE"\n'
            "[profiles.other]\n"
            'schema = "plaineda/footprint-padstack/1"\nname = "B.DOT"\nusage = "SMD"\n'
            '[profiles.other.drill]\nkind = "NONE"\n'
            '[[profiles.other.pads]]\ncategory = "REGULAR"\ndiameter = 5\n'
            'offset_x = 40\noffset_y = 0\nselector = "BOTTOM"\nshape = "CIRCLE"\n'
        )
        (sources / "padstacks" / "b-profiles.toml").write_text(b, encoding="utf-8")
        b_relation = {
            relation: "footprint.sources/padstacks/b-profiles.toml",
            "section": "profiles.normal",
        }
    else:
        (sources / "padstacks" / "b.toml").write_text(
            padstack("B.DOT", top=30, bottom=40), encoding="utf-8"
        )
        b_relation = {relation: "footprint.sources/padstacks/b.toml"}
    manifest = load(package / "footprint.toml")
    domains = table(manifest.require("domains"))
    domains = domains.with_field(
        "padstacks",
        (
            table(freeze({relation: "footprint.sources/padstacks/a.toml"})),
            table(freeze(b_relation)),
        ),
    )
    pins = sources / "pins.toml"
    pins.write_text(
        pins.read_text(encoding="utf-8")
        .replace("SMD_CIRCLE", "A.DOT")
        .replace("SMD_1_0x1_2", "B.DOT"),
        encoding="utf-8",
    )
    (package / "footprint.toml").write_text(
        dumps(manifest.with_field("domains", domains)), encoding="utf-8"
    )
    return package / "footprint.toml"


class FootprintRecipeProvenanceTests(unittest.TestCase):
    def test_sorted_rows_facts_equal_edit_dotted_names_profiles_and_relocation(self):
        with temporary_directory() as root:
            manifest = recipe_package(root, relation="file", selected_profile=True)
            before = {p: p.read_bytes() for p in manifest.parent.rglob("*.toml")}
            indexed = query(manifest, 'padstacks[name="A.DOT"].pads[index=0].offset_x')
            self.assertEqual(indexed["value"], 20)
            self.assertEqual(indexed["origins"][-1]["category"], "compose-source")
            edited = query(manifest, 'padstacks[name="A.DOT"].pads[index=1].offset_x')
            self.assertEqual(edited["value"], 10)
            self.assertEqual(edited["origins"][-1]["category"], "compose-edit")
            facts = canonical_json(
                freeze(
                    {
                        "category": "REGULAR",
                        "diameter": 2,
                        "offset_x": 10,
                        "offset_y": 0,
                        "selector": "TOP",
                        "shape": "CIRCLE",
                    }
                )
            )
            selected = query(
                manifest,
                f'padstacks[name="A.DOT"].pads[facts={json.dumps(facts)}].offset_x',
            )
            self.assertEqual(selected["value"], 10)
            self.assertEqual(selected["origins"][-1]["category"], "compose-edit")
            sibling = query(manifest, 'padstacks[name="B.DOT"].pads[index=0].offset_x')
            self.assertEqual(sibling["value"], 30)
            self.assertEqual(sibling["origins"][-1]["category"], "owned-file")
            self.assertEqual(
                sibling["origins"][-1]["field"], "profiles.normal.pads[index=0].offset_x"
            )
            self.assertTrue(all(p.read_bytes() == data for p, data in before.items()))
            selected_path = manifest.parent / "footprint.sources/padstacks/a.toml"
            selected_path.write_text(
                selected_path.read_text().replace(" = 10 }", " = 12 }"), encoding="utf-8"
            )
            forced = query(manifest, 'padstacks[name="A.DOT"].pads[index=1].offset_x')
            self.assertEqual(forced["value"], 12)
            self.assertEqual(forced["origins"][-1]["category"], "compose-edit")
            self.assertEqual(
                query(manifest, 'padstacks[name="A.DOT"].pads[index=0].offset_x')["value"], 20
            )
            selected_path.write_bytes(before[selected_path])

            relocated = root / "relocated"
            shutil.copytree(manifest.parent, relocated)
            shutil.rmtree(manifest.parent)
            replay = query(
                relocated / "footprint.toml", 'padstacks[name="A.DOT"].pads[index=1].offset_x'
            )
            self.assertEqual(replay["value"], 10)
            self.assertEqual(replay["origins"][-1]["category"], "compose-edit")
            self.assertTrue(replay["origins"][-1]["source"].startswith(str(relocated)))

    def test_ref_relationship_keeps_sibling_owners(self):
        with temporary_directory() as root:
            manifest = recipe_package(root, relation="ref", selected_profile=False)
            selected = query(manifest, 'padstacks[name="A.DOT"].pads[index=1].offset_x')
            self.assertEqual(selected["value"], 10)
            self.assertEqual(selected["origins"][-1]["category"], "compose-edit")
            sibling = query(manifest, 'padstacks[name="B.DOT"].pads[index=0].offset_x')
            self.assertEqual(sibling["value"], 40)
            self.assertEqual(sibling["origins"][-1]["category"], "shared-ref")
            self.assertNotEqual(selected["origins"][-1]["source"], sibling["origins"][-1]["source"])


SMC0402 = ROOT / "tests/fixtures/board-real-footprints/smc0402"
RECIPE = "SM_LLB_PAD4"
RECIPE_PATH = "footprint.sources/padstacks/SM_LLB_PAD4.toml"


def slot_package(root, *, reverse=False, equal=False, bottom=False, masks=False, relation="file"):
    """Use only scratch copies of the real package and its declared recipe."""
    package = root / "package"
    shutil.copytree(SMC0402, package)
    leaf = package / RECIPE_PATH
    document = load(leaf)
    rows = [table(row) for row in sequence(document.require("pads"))]
    rows[2] = rows[2].with_field("width", 22 if equal else 34)
    if masks:
        rows[0] = rows[0].with_field("category", "MASK").with_field("width", 25)
        rows[1] = rows[1].with_field("category", "MASK").with_field("width", 31)
    if reverse:
        if masks:
            rows.reverse()
        else:
            rows[2], rows[3] = rows[3], rows[2]
    if bottom:
        rows.extend(
            row.with_field("selector", "BOTTOM")
            for row in tuple(rows)
            if row.require("selector") == "TOP"
        )
    document = document.with_field("pads", tuple(rows))
    leaf.write_text(dumps(document), encoding="utf-8")
    manifest = package / "footprint.toml"
    if relation == "ref":
        catalog = root / "catalog.toml"
        catalog.write_text(
            dumps(table(freeze({"profiles": {"normal": document}}))), encoding="utf-8"
        )
        raw = load(manifest)
        domains = table(raw.require("domains")).with_field(
            "padstacks", (table(freeze({"ref": "../catalog.toml", "section": "profiles.normal"})),)
        )
        manifest.write_text(dumps(raw.with_field("domains", domains)), encoding="utf-8")
        return manifest, catalog, document
    return manifest, leaf, document


def compose_slot(manifest, *, selector, width, catalog=False):
    leaf = manifest.parent / RECIPE_PATH
    if not catalog:
        leaf.rename(leaf.with_name("base.toml"))
    leaf.write_text(
        'schema = "plaineda/composition/1"\ndomain = "padstack"\n'
        "[[compose]]\n"
        + (
            'source = "../../../catalog.toml"\nsection = "profiles.normal"\n'
            if catalog
            else 'source = "base.toml"\n'
        )
        + ("" if catalog else 'schema = "plaineda/footprint-padstack/1"\n')
        + f'[[compose]]\nset = {{ "pads[{selector}].width" = {width} }}\n',
        encoding="utf-8",
    )
    if catalog:
        raw = load(manifest)
        domains = table(raw.require("domains")).with_field(
            "padstacks", (table(freeze({"file": RECIPE_PATH})),)
        )
        manifest.write_text(dumps(raw.with_field("domains", domains)), encoding="utf-8")


class PadSlotProvenanceAcceptanceTests(unittest.TestCase):
    def public_reading(self, manifest, field, *, service=None, loaded=None):
        service = service or registry()
        loaded = loaded or service.load(manifest, Context(EMPTY_RESOLVER))
        public = query(manifest, field)
        reading = service.read(loaded, field_path(field))
        self.assertEqual(public["value"], reading.value)
        self.assertEqual(
            public["origins"], [dict(origin.document().entries) for origin in reading.origins]
        )
        return public

    def readings(self, manifest, selector, *, name=RECIPE):
        service = registry()
        loaded = service.load(manifest, Context(EMPTY_RESOLVER))
        recipe = table(lookup(loaded.display, (f"padstacks[name={name}]",)))
        rows = sequence(recipe.require("pads"))
        index, row = next(
            (i, table(row))
            for i, row in enumerate(rows)
            if all(table(row).get(key) == value for key, value in selector.items())
        )
        facts = json.dumps(canonical_json(row.without("id", "index")))
        results = []
        for selected in (f"index={index}", f"facts={facts}"):
            field = f"padstacks[name={name}].pads[{selected}].width"
            results.append(self.public_reading(manifest, field, service=service, loaded=loaded))
        return results

    def assert_slot(self, result, leaf, document, selector, *, section="", edit=False):
        base = [origin for origin in result["origins"] if origin["category"] != "compose-edit"]
        self.assertTrue(base)
        for origin in base:
            self.assertEqual(Path(origin["source"]), leaf)
            if section:
                self.assertTrue(origin["field"].startswith(section + ".pads["))
            row_path = field_path(origin["field"])[:-1]
            row = table(lookup(load(leaf), row_path))
            self.assertEqual(row.require("selector"), selector["selector"])
            self.assertEqual(row.require("category"), selector["category"])
            self.assertIn(row, sequence(document.require("pads")))
        edits = [origin for origin in result["origins"] if origin["category"] == "compose-edit"]
        self.assertEqual(len(edits), int(edit))
        if edit:
            self.assertEqual(edits[0]["operation"], 1)

    def test_top_land_antipad_reordered_and_equal_dimensions(self):
        for reverse in (True, False):
            for equal in (False, True):
                with self.subTest(reverse=reverse, equal=equal), temporary_directory() as root:
                    manifest, leaf, document = slot_package(root, reverse=reverse, equal=equal)
                    for category, width in (("REGULAR", 22), ("ANTIPAD", 22 if equal else 34)):
                        selector = {"selector": "TOP", "category": category}
                        for result in self.readings(manifest, selector):
                            self.assertEqual(result["value"], width)
                            self.assert_slot(result, leaf, document, selector)

    def test_shared_catalog_repeated_selector_and_category_and_text_rename(self):
        with temporary_directory() as root:
            manifest, leaf, document = slot_package(root, reverse=True, bottom=True, relation="ref")
            selector = {"selector": "TOP", "category": "ANTIPAD"}
            for result in self.readings(manifest, selector):
                self.assertEqual(result["value"], 34)
                self.assert_slot(result, leaf, document, selector, section="profiles.normal")
                self.assertEqual(result["origins"][-1]["category"], "shared-ref")
            service = registry()
            with self.assertRaises(PlainEDAError) as error:
                service.read(
                    service.load(manifest, Context(EMPTY_RESOLVER)),
                    field_path(f"padstacks[name={RECIPE}].pads[selector=TOP].width"),
                )
            self.assertEqual(error.exception.diagnostic.code, "DUPLICATE_ID")
            output = io.StringIO()
            with redirect_stdout(output):
                status = main(
                    [
                        "why",
                        str(manifest),
                        f"padstacks[name={RECIPE}].pads[selector=TOP].width",
                        "--json",
                    ]
                )
            self.assertEqual(status, 1)
            self.assertEqual(json.loads(output.getvalue())["error"], "DUPLICATE_ID")
            renamed = leaf.with_name("renamed.toml")
            leaf.rename(renamed)
            with self.assertRaises(PlainEDAError):
                service.load(manifest, Context(EMPTY_RESOLVER))
            manifest.write_text(
                manifest.read_text().replace("catalog.toml", "renamed.toml"), encoding="utf-8"
            )
            renamed.write_text(
                renamed.read_text().replace("profiles.normal", "profiles.changed"), encoding="utf-8"
            )
            with self.assertRaises(PlainEDAError):
                service.load(manifest, Context(EMPTY_RESOLVER))
            manifest.write_text(
                manifest.read_text().replace("profiles.normal", "profiles.changed"),
                encoding="utf-8",
            )
            for result in self.readings(manifest, selector):
                self.assert_slot(result, renamed, document, selector, section="profiles.changed")
            renamed.write_text(renamed.read_text().replace(RECIPE, "RENAMED"), encoding="utf-8")
            with self.assertRaises(PlainEDAError):
                service.load(manifest, Context(EMPTY_RESOLVER))
            pins = manifest.parent / "footprint.sources/pins.toml"
            pins.write_text(pins.read_text().replace(RECIPE, "RENAMED"), encoding="utf-8")
            for result in self.readings(manifest, selector, name="RENAMED"):
                self.assertEqual(result["value"], 34)
                self.assert_slot(result, renamed, document, selector, section="profiles.changed")
            with self.assertRaises(PlainEDAError):
                service.read(
                    service.load(manifest, Context(EMPTY_RESOLVER)),
                    field_path(f"padstacks[name={RECIPE}].pads[index=4].width"),
                )

    def test_compose_category_control_including_equal_set(self):
        with temporary_directory() as root:
            manifest, leaf, document = slot_package(root, reverse=True)
            compose_slot(manifest, selector="category=REGULAR", width=26)
            base = leaf.with_name("base.toml")
            for width in (26, 22):
                with self.subTest(width=width):
                    if width == 22:
                        leaf.write_text(
                            leaf.read_text().replace(" = 26", " = 22"), encoding="utf-8"
                        )
                    selector = {"selector": "TOP", "category": "REGULAR"}
                    results = self.readings(manifest, selector)
                    results.append(
                        self.public_reading(
                            manifest, f"padstacks[name={RECIPE}].pads[category=REGULAR].width"
                        )
                    )
                    for result in results:
                        self.assertEqual(result["value"], width)
                        self.assert_slot(result, base, document, selector, edit=True)
                    selector = {"selector": "TOP", "category": "ANTIPAD"}
                    for result in self.readings(manifest, selector):
                        self.assertEqual(result["value"], 34)
                        self.assert_slot(result, base, document, selector)

    def test_standard_mask_catalog_and_unique_selector_compose_both_orders(self):
        for reverse in (False, True):
            with self.subTest(reverse=reverse), temporary_directory() as root:
                manifest, leaf, document = slot_package(
                    root, reverse=reverse, masks=True, relation="ref"
                )
                for composed in (False, True):
                    if composed:
                        compose_slot(
                            manifest, selector="selector=SOLDERMASK_TOP", width=31, catalog=True
                        )
                    for layer, width in (("SOLDERMASK_TOP", 31), ("PASTEMASK_TOP", 25)):
                        selector = {"selector": layer, "category": "MASK"}
                        for result in self.readings(manifest, selector):
                            self.assertEqual(result["value"], width)
                            self.assert_slot(
                                result,
                                leaf,
                                document,
                                selector,
                                section="profiles.normal",
                                edit=composed and layer == "SOLDERMASK_TOP",
                            )
                    service = registry()
                    with self.assertRaises(PlainEDAError) as error:
                        service.read(
                            service.load(manifest, Context(EMPTY_RESOLVER)),
                            field_path(f"padstacks[name={RECIPE}].pads[category=MASK].width"),
                        )
                    self.assertEqual(error.exception.diagnostic.code, "DUPLICATE_ID")
