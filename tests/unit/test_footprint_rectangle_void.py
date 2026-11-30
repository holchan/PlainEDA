"""Rectangle/void preflight preserves authored ownership and previous native work."""

import contextlib
import io
import json
import unittest
from dataclasses import replace
from decimal import Decimal as D
from unittest.mock import Mock, patch

from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, table
from plaineda.core.transactions import content_digest
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Artwork, Circle, Entity, Kind, Line, Point
from plaineda.footprint.artwork import Path as Boundary
from plaineda.footprint.package import read
from plaineda.footprint.sources import Sources
from plaineda.native.allegro import artwork_plan, voids
from plaineda.native.allegro.build import build, plan
from tests.support import temporary_directory


def artwork(kind=Kind.RECTANGLE, *, hole=True):
    points = tuple(Point(D(x), D(y)) for x, y in ((0, 0), (2, 0), (2, 2), (0, 2)))
    owner = Entity(
        None,
        kind,
        "ETCH/TOP",
        Boundary(tuple(Line(points[i], points[(i + 1) % 4]) for i in range(4)), True),
        filled=True,
    )
    children = (
        (Entity(None, Kind.VOID, owner.layer, Circle(Point(D(1), D(1)), D("0.25")), owner=owner),)
        if hole
        else ()
    )
    return Artwork(owner.layer, Units("mm", 4), (owner, *children), owner.layer)


class RectangleVoidTests(unittest.TestCase):
    def package(self, root, *, shared=False):
        sources = replace(
            Sources.empty(EntityId("rectangle-void"), "Rectangle void", Units("mm", 4)),
            artworks=(artwork(),),
        )
        package = sources.write(root / "source", root / "write-state")
        supplier = package.artworks[0][0]
        # Keep the retained opening declaration on line 8.
        text = supplier.read_text(encoding="utf-8")
        lines = text.splitlines()
        kind_row = lines.index('kind = "RECTANGLE"')
        lines[kind_row:kind_row] = [""] * (7 - kind_row)
        supplier.write_text("\n".join(lines) + "\n", encoding="utf-8")
        if shared:
            external = root / "shared.toml"
            supplier.rename(external)
            index = root / "source/footprint.sources/artwork.toml"
            index.write_text(
                dumps(
                    table(
                        freeze(
                            {
                                "schema": "plaineda/footprint-artwork/1",
                                "documents": [{"layer": "ETCH/TOP", "ref": "../../shared.toml"}],
                            }
                        )
                    )
                ),
                encoding="utf-8",
            )
            supplier = external
        return read(package.manifest_path), supplier

    def test_public_source_operations_and_fresh_replacement_refusals(self):
        for shared in (False, True):
            with self.subTest(shared=shared), temporary_directory() as root:
                package, supplier = self.package(root, shared=shared)
                before = content_digest(root / "source"), supplier.read_bytes()
                self.assertEqual(supplier.read_text().splitlines()[7], 'kind = "RECTANGLE"')
                for operation in ("validate", "inspect"):
                    output = io.StringIO()
                    with contextlib.redirect_stdout(output):
                        status = main([operation, str(package.manifest_path), "--json"])
                    self.assertEqual(status, 0, output.getvalue())
                    self.assertIsInstance(json.loads(output.getvalue()), dict)
                    if operation == "inspect":
                        self.assertIn('"RECTANGLE"', output.getvalue())
                        self.assertIn('"VOID"', output.getvalue())
                owner, hole = package.artworks[0][1].entities
                self.assertIs(owner.kind, Kind.RECTANGLE)
                self.assertIs(hole.owner, owner)
                self.assertEqual(hole.geometry, Circle(Point(D(1), D(1)), D("0.25")))
                for replacement in (False, True):
                    destination = root / "result.dra"
                    if replacement:
                        destination.write_bytes(b"usable previous drawing")
                    previous = content_digest(destination) if replacement else None
                    runtime = Mock()
                    with self.assertRaises(PlainEDAError) as caught:
                        build(
                            package, destination, root / "build-state", runtime, replace=replacement
                        )
                    diagnostic = caught.exception.diagnostic
                    self.assertEqual(diagnostic.code, "NATIVE_CAPABILITY_UNAVAILABLE")
                    self.assertEqual(diagnostic.location, f"{supplier}:entities[0].kind")
                    self.assertIn('kind = "SHAPE"', diagnostic.remedy)
                    self.assertEqual(runtime.mock_calls, [])
                    output = io.StringIO()
                    with (
                        patch(
                            "plaineda.native.allegro.runtime.Runtime.discover", return_value=runtime
                        ),
                        contextlib.redirect_stdout(output),
                        contextlib.redirect_stderr(output),
                    ):
                        status = main(
                            [
                                "build",
                                str(package.manifest_path),
                                "--output",
                                str(destination),
                                "--json",
                                *(("--replace",) if replacement else ()),
                            ]
                        )
                    response = json.loads(output.getvalue())
                    self.assertEqual(status, 1, response)
                    self.assertEqual(response["error"], diagnostic.code)
                    self.assertEqual(response["location"], diagnostic.location)
                    self.assertEqual(runtime.mock_calls, [])
                    self.assertFalse((root / "build-state").exists())
                    if replacement:
                        self.assertEqual(content_digest(destination), previous)
                    else:
                        self.assertFalse(destination.exists())
                    self.assertEqual(
                        before, (content_digest(root / "source"), supplier.read_bytes())
                    )
                    self.assertEqual(
                        read(package.manifest_path).semantic_digest, package.semantic_digest
                    )

    def test_paired_plans_and_baseline_characterization_without_host(self):
        with temporary_directory() as root:
            package, _ = self.package(root)
            # The former route planned a rectangle and a non-forced void close.
            with patch.object(voids, "requires_shape_kind", return_value=False):
                baseline = plan(package)
            self.assertIn("axlDBCreateRectangle", baseline)
            self.assertIn("axlDBCreateCloseShape pedaShape nil", baseline)
            for kind, hole in ((Kind.RECTANGLE, False), (Kind.SHAPE, True)):
                art = artwork(kind, hole=hole)
                control = replace(package, artworks=((root / "control.toml", art),))
                program = plan(control)
                if kind is Kind.RECTANGLE:
                    self.assertIn("axlDBCreateRectangle", program)
                    self.assertNotIn("axlDBCreateVoid", program)
                else:
                    self.assertIn("axlDBCreateCloseShape pedaShape t", program)
                    self.assertIn("axlDBCreateVoid", program)

    def test_direct_owner_binding_and_authored_row_after_nested_void(self):
        with temporary_directory() as root:
            first = artwork(Kind.SHAPE)
            second = artwork()
            combined = replace(first, entities=(*first.entities, *second.entities))
            with self.assertRaises(PlainEDAError) as caught:
                artwork_plan.plan(((root / "supplier.toml", combined),), first.units)
            self.assertEqual(
                caught.exception.diagnostic.location, f"{root / 'supplier.toml'}:entities[1].kind"
            )
            # A geometrically equal unvoided rectangle does not inherit another owner's hole.
            other = replace(second.entities[0])
            self.assertFalse(voids.requires_shape_kind(other, combined.entities))
            for owner in (
                replace(other, filled=False),
                replace(other, layer="ETCH/BOTTOM"),
            ):
                child = replace(second.entities[1], owner=owner, layer=owner.layer)
                self.assertFalse(voids.requires_shape_kind(owner, (owner, child)))
