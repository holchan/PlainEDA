import io
import json
import shutil
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from plaineda.cli import main
from tests.support import temporary_directory

ROOT = Path(__file__).resolve().parents[2]


def query(manifest, field):
    with redirect_stdout(io.StringIO()) as output:
        status = main(["why", str(manifest), field, "--json"])
    result = json.loads(output.getvalue())
    if status:
        raise AssertionError(result)
    return result


class NumberedPinProvenanceTests(unittest.TestCase):
    def test_sorted_index_follows_number_through_sources_and_equal_edits(self):
        for compose, nested, number, relationship in (
            (False, False, "1", "shorthand"),
            (True, False, "1", "file"),
            (True, False, "P.1", "ref"),
            (True, True, "P.1", "shorthand"),
        ):
            with (
                self.subTest(
                    compose=compose, nested=nested, number=number, relationship=relationship
                ),
                temporary_directory() as root,
            ):
                package = root / "package"
                shutil.copytree(ROOT / "docs/examples/footprint/contacts-basics", package)
                sources = package / "footprint.sources"
                base = sources / "pins-base.toml"
                base.write_text(
                    'schema = "plaineda/footprint-pins/1"\n'
                    '[[pins]]\nkind = "NUMBERED"\nnumber = "Z.2"\n'
                    'padstack = "SMD_CIRCLE"\nx = 22\ny = 0\n'
                    '[[pins]]\nkind = "NUMBERED"\nnumber = '
                    + json.dumps(number)
                    + '\npadstack = "SMD_CIRCLE"\nx = 11\ny = 0\n',
                    encoding="utf-8",
                )
                pins = sources / "pins.toml"
                if compose:
                    field = f"pins[number={json.dumps(number)}].x"
                    pins.write_text(
                        'schema = "plaineda/composition/1"\ndomain = "pins"\n'
                        '[[compose]]\nsource = "pins-base.toml"\n'
                        'schema = "plaineda/footprint-pins/1"\n'
                        "[[compose]]\nset = { " + json.dumps(field) + " = 11 }\n",
                        encoding="utf-8",
                    )
                    if nested:
                        wrapper = sources / "pins-wrapper.toml"
                        shutil.copyfile(pins, wrapper)
                        pins.write_text(
                            'schema = "plaineda/composition/1"\ndomain = "pins"\n'
                            '[[compose]]\nsource = "pins-wrapper.toml"\n'
                            'schema = "plaineda/footprint-pins/1"\n',
                            encoding="utf-8",
                        )
                else:
                    shutil.copyfile(base, pins)
                manifest = package / "footprint.toml"
                if relationship != "shorthand":
                    manifest.write_text(
                        manifest.read_text(encoding="utf-8").replace(
                            'pins = "footprint.sources/pins.toml"',
                            "pins = { " + relationship + ' = "footprint.sources/pins.toml" }',
                        ),
                        encoding="utf-8",
                    )
                before = {p.relative_to(package): p.read_bytes() for p in package.rglob("*.toml")}
                indexed = query(manifest, "pins.pins[index=0].x")
                keyed = query(manifest, f"pins.pins[number={json.dumps(number)}].x")
                self.assertEqual(indexed["value"], 11)
                self.assertEqual(indexed["origins"], keyed["origins"])
                if compose and not nested:
                    self.assertTrue(
                        any(origin["category"] == "compose-edit" for origin in indexed["origins"]),
                        indexed,
                    )
                inherited = query(manifest, 'pins.pins[number="Z.2"].x')
                self.assertEqual(inherited["value"], 22)
                self.assertFalse(
                    any(origin["category"] == "compose-edit" for origin in inherited["origins"]),
                    inherited,
                )
                self.assertEqual(
                    {p.relative_to(package): p.read_bytes() for p in package.rglob("*.toml")},
                    before,
                )
                relocated = root / "relocated"
                shutil.copytree(package, relocated)
                package.rename(root / "unavailable-original")
                replay = query(relocated / "footprint.toml", "pins.pins[index=0].x")
                self.assertEqual(replay["value"], 11)
                self.assertEqual(
                    [origin["category"] for origin in replay["origins"]],
                    [origin["category"] for origin in indexed["origins"]],
                )
