"""Creation preserves omitted dimensions and refuses unsupported explicit selections."""

import io
import json
import shutil
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from plaineda.application import Context, CreateRequest, registry
from plaineda.board.source import load as load_board
from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.resolution import Resolver
from plaineda.core.values import Units
from plaineda.core.workspace import initialize_workspace
from plaineda.footprint.package import read as read_footprint
from tests.support import temporary_directory


def invoke(arguments):
    with redirect_stdout(io.StringIO()) as output:
        code = main([*map(str, arguments), "--json"])
    return code, json.loads(output.getvalue())


def manifest(domain: str, destination: Path) -> Path:
    return destination / "footprint.toml" if domain == "footprint" else destination


def read_units(domain: str, path: Path) -> Units:
    return read_footprint(path).units if domain == "footprint" else load_board(path).value.units


class CreationDimensionsTests(unittest.TestCase):
    def test_blanks_resolve_each_explicit_dimension_independently(self):
        with temporary_directory() as root:
            for domain in ("board", "footprint"):
                for legacy in (False, True):
                    for index, (flags, units) in enumerate(
                        (
                            ([], Units("mm", 4)),
                            (["--unit", "mm", "--accuracy", "4"], Units("mm", 4)),
                            (["--unit", "mil"], Units("mil", 4)),
                            (["--accuracy", "0"], Units("mm", 0)),
                            (["--unit", "um", "--accuracy", "2"], Units("um", 2)),
                        )
                    ):
                        with self.subTest(domain=domain, legacy=legacy, flags=flags):
                            dest = root / f"{domain}-{legacy}-{index}" / "source.toml"
                            command = [domain, "new"] if legacy else ["new", domain]
                            code, payload = invoke([*command, "Blank", "--output", dest, *flags])
                            self.assertEqual(code, 0, payload)
                            self.assertEqual(read_units(domain, manifest(domain, dest)), units)

    def test_fixed_grids_refuse_explicit_flags_including_defaults_without_publication(self):
        with temporary_directory() as root:
            for domain in ("symbol", "schematic"):
                for legacy in (False, True):
                    for index, flags in enumerate(
                        (
                            [],
                            ["--unit", "mm"],
                            ["--accuracy", "4"],
                            ["--unit", "mil", "--accuracy", "2"],
                        )
                    ):
                        with self.subTest(domain=domain, legacy=legacy, flags=flags):
                            dest = root / f"{domain}-{legacy}-{index}" / "source.toml"
                            command = [domain, "new"] if legacy else ["new", domain]
                            code, payload = invoke([*command, "Fixed", "--output", dest, *flags])
                            self.assertEqual(code, int(bool(flags)), payload)
                            if flags:
                                self.assertEqual(
                                    payload["error"], "CREATION_DIMENSIONS_UNSUPPORTED"
                                )
                                self.assertFalse(dest.exists())
                                self.assertFalse(dest.parent.exists())
                            else:
                                self.assertTrue(dest.is_file())

    def test_dimensional_templates_inherit_or_refuse_changes_before_publication(self):
        with temporary_directory() as root:
            for domain in ("board", "footprint"):
                seed = root / domain / "original" / "source.toml"
                code, payload = invoke(
                    ["new", domain, "Seed", "--output", seed, "--unit", "mil", "--accuracy", "2"]
                )
                self.assertEqual(code, 0, payload)
                relocated = root / domain / "relocated"
                shutil.copytree(seed.parent, relocated)
                shutil.rmtree(seed.parent)
                template = manifest(domain, relocated / seed.name)
                original = {p: p.read_bytes() for p in relocated.rglob("*") if p.is_file()}
                for legacy in (False, True):
                    for index, (flags, refused) in enumerate(
                        (
                            ([], False),
                            (["--unit", "mil"], False),
                            (["--accuracy", "2"], False),
                            (["--unit", "mil", "--accuracy", "2"], False),
                            (["--unit", "mm"], True),
                            (["--accuracy", "4"], True),
                            (["--unit", "mm", "--accuracy", "4"], True),
                        )
                    ):
                        with self.subTest(domain=domain, legacy=legacy, flags=flags):
                            dest = root / domain / f"clone-{legacy}-{index}" / "source.toml"
                            command = [domain, "new"] if legacy else ["new", domain]
                            code, payload = invoke(
                                [
                                    *command,
                                    "Clone",
                                    "--template",
                                    template,
                                    "--output",
                                    dest,
                                    *flags,
                                ]
                            )
                            self.assertEqual(code, int(refused), payload)
                            if refused:
                                self.assertEqual(
                                    payload["error"], "CREATION_TEMPLATE_DIMENSIONS_UNSUPPORTED"
                                )
                                self.assertFalse(dest.parent.exists())
                            else:
                                self.assertEqual(
                                    read_units(domain, manifest(domain, dest)), Units("mil", 2)
                                )
                self.assertEqual(
                    original, {p: p.read_bytes() for p in relocated.rglob("*") if p.is_file()}
                )

    def test_workspace_refusals_leave_library_and_design_unchanged(self):
        with temporary_directory() as root:
            workspace, _ = initialize_workspace(root / "workspace")
            context = Context(Resolver.workspace(workspace), workspace)
            for domain in ("board", "footprint", "symbol", "schematic"):
                seed = registry().create(
                    domain,
                    CreateRequest("Seed", unit="mil", accuracy=2)
                    if domain in {"board", "footprint"}
                    else CreateRequest("Seed"),
                    context,
                )
                before = {p: p.read_bytes() for p in workspace.root.rglob("*") if p.is_file()}
                request = CreateRequest("Refused", template=manifest(domain, seed.path), unit="mm")
                with self.subTest(domain=domain), self.assertRaises(PlainEDAError) as error:
                    registry().create(domain, request, context)
                self.assertIn(
                    error.exception.diagnostic.code,
                    {"CREATION_DIMENSIONS_UNSUPPORTED", "CREATION_TEMPLATE_DIMENSIONS_UNSUPPORTED"},
                )
                self.assertTrue(error.exception.diagnostic.location.startswith(domain + "."))
                self.assertEqual(
                    before, {p: p.read_bytes() for p in workspace.root.rglob("*") if p.is_file()}
                )
