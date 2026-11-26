"""Opt-in TOP270 production proof; shared observer/exporter is an explicit limitation."""

from decimal import Decimal as D

from tests.native import test_board_shape_top180 as top180


class NativeBoardTop270Tests(top180.NativeBoardTop180Tests):
    """Run the inherited G1/G2 proof with literal TOP270 pose and physical pins."""

    rotation = D(270)
    pin_coordinates = (("20", "20.5"), ("20", "19.5"))
    evidence_name = "shape-top270"
