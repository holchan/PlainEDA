"""Unit tests for Schematic and Symbol application boundary checks."""

import unittest
from pathlib import Path
from unittest.mock import patch

from plaineda.application import BuildRequest, Context, ExtractRequest
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.resolution import Resolver
from plaineda.core.source_graph import SourceGraph
from plaineda.schematic import application as sch_app
from plaineda.symbol import application as sym_app
from tests.support import temporary_directory


class CaptureApplicationsTests(unittest.TestCase):
    def test_build_refuses_missing_output_or_missing_source_context(self):
        with temporary_directory() as root:
            ctx = Context(Resolver(()), None)
            loaded = sch_app.load(
                Path("docs/examples/schematic/blank/schematic.toml").resolve(),
                ctx,
                SourceGraph(),
            )
            self.assertEqual(loaded.domain, "schematic")
            loaded_sym = sym_app.load(
                Path("docs/examples/symbol/blank/symbol.toml").resolve(),
                ctx,
                SourceGraph(),
            )
            self.assertEqual(loaded_sym.domain, "symbol")

            for app, item in ((sch_app, loaded), (sym_app, loaded_sym)):
                with self.assertRaises(PlainEDAError) as err1:
                    app.build(BuildRequest(source=root / "src.toml", output=None), ctx, item)
                self.assertEqual(err1.exception.diagnostic.code, "DESTINATION_REQUIRED")

                bare = type(item)(item.domain, item.document, item.semantic, Table(), Table())
                with self.assertRaises(PlainEDAError) as err2:
                    app.build(
                        BuildRequest(source=root / "src.toml", output=root / "out.olb"), ctx, bare
                    )
                self.assertEqual(err2.exception.diagnostic.code, "MISSING_SOURCE_CONTEXT")

    def test_extract_records_runtime_failure_report_when_capture_connect_fails(self):
        with temporary_directory() as root:
            ctx = Context(Resolver(()), None)
            for app, ext in ((sch_app, "dsn"), (sym_app, "olb")):
                req = ExtractRequest(
                    native=root / f"in.{ext}",
                    output=root / f"out-{ext}",
                )
                with (
                    patch(
                        "plaineda.native.capture.port.connect",
                        side_effect=PlainEDAError("CAPTURE_UNAVAILABLE", "No Capture runtime."),
                    ),
                    self.assertRaises(PlainEDAError) as err,
                ):
                    app.extract(req, ctx)
                self.assertEqual(err.exception.diagnostic.code, "CAPTURE_UNAVAILABLE")
                self.assertTrue(Path(err.exception.diagnostic.report_path).is_file())
