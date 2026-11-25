"""Unit tests for the NativeCapture port adapter."""

import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import Point
from plaineda.native.capture.flat import Observation as FlatObservation
from plaineda.native.capture.port import NativeCapture, SchematicObservation
from plaineda.native.capture.topology import Observation as TopologyObservation
from plaineda.schematic.model import Instance, Page, Schematic
from plaineda.symbol.model import Library, Symbol, Unit, View
from tests.support import temporary_directory


class NativeCapturePortTests(unittest.TestCase):
    def test_plan_schematic_refuses_empty_placed_value(self):
        runtime = MagicMock()
        port = NativeCapture(runtime)
        resistor = Symbol("resistor", "Resistor", (Unit("A", (View("normal"),)),))
        sch = Schematic(
            "s1",
            "S1",
            pages=(
                Page(
                    "p1",
                    "Top",
                    instances=(
                        Instance(
                            "U1",
                            "resistor",
                            "A",
                            Point(0, 0),
                            properties=Table((("Value", ""),)),
                        ),
                    ),
                ),
            ),
            symbols=(resistor,),
        )
        with temporary_directory() as root:
            with self.assertRaises(PlainEDAError) as ctx:
                port.plan_schematic(sch, root / "plan.xml")
            self.assertEqual(
                ctx.exception.diagnostic.code, "CAPTURE_EMPTY_INSTANCE_VALUE_UNSUPPORTED"
            )

    def test_symbol_and_schematic_port_methods_delegate_cleanly(self):
        runtime = MagicMock()
        port = NativeCapture(runtime)
        lib = Library(())
        sch = Schematic("s1", "S1", pages=())
        with temporary_directory() as root:
            plan_xml = root / "plan.xml"
            native = root / "out.olb"
            with (
                patch("plaineda.native.capture.port.symbols.write_library") as w_lib,
                patch("plaineda.native.capture.port.symbols.read_library", return_value=lib),
            ):
                self.assertEqual(port.plan_symbols(lib, plan_xml), lib)
                w_lib.assert_called_once_with(lib, plan_xml)

            with (
                patch("plaineda.native.capture.port.materialize.symbol_projection"),
                patch("plaineda.native.capture.port.materialize.finish_library"),
            ):
                port.materialize_symbols(lib, plan_xml, native, root / "sym-work")
                runtime.materialize.assert_called_once()

            with patch("plaineda.native.capture.port.symbols.read_library", return_value=lib):
                self.assertEqual(port.observe_symbols(native, root / "sym-obs"), lib)
                runtime.export.assert_called_once()

            with (
                patch("plaineda.native.capture.port.schematics.write_design"),
                patch("plaineda.native.capture.port.schematics.read_design", return_value=sch),
                patch(
                    "plaineda.native.capture.port.reference_assignment.plan",
                    return_value=sch,
                ),
            ):
                self.assertEqual(port.plan_schematic(sch, plan_xml), sch)

            with (
                patch("plaineda.native.capture.port.materialize.symbol_projection"),
                patch("plaineda.native.capture.port.materialize.finish_library"),
            ):
                port.materialize_schematic(sch, plan_xml, root / "out.dsn", root / "sch-work")

            topo = TopologyObservation((), ())
            with (
                patch("plaineda.native.capture.port.topology.observe", return_value=topo),
                patch("plaineda.native.capture.port.schematics.read_design", return_value=sch),
                patch(
                    "plaineda.native.capture.port.reference_assignment.observed",
                    return_value=sch,
                ),
            ):
                observed = port.observe_schematic(root / "out.dsn", root / "sch-obs")
                self.assertEqual(observed, SchematicObservation(sch, topo))

            with patch("plaineda.native.capture.port.topology.verify") as v_topo:
                port.verify_topology(sch, SchematicObservation(sch, topo))
                v_topo.assert_called_once_with(sch, topo)

            flat = FlatObservation((), (), ())
            with (
                patch("plaineda.native.capture.port.flat.observe", return_value=flat),
                patch("plaineda.native.capture.port.flat.verify") as v_flat,
            ):
                port.verify_flat(sch, Path(root / "out.dsn"), root / "flat")
                v_flat.assert_called_once_with(sch, flat)
