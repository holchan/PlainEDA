"""Footprint provenance follows native keys through normalized recipe views."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from plaineda.cli import main
from plaineda.core.document import canonical_json, dumps, freeze, load, table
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
