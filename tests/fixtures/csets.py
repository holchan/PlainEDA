"""CSet values shared by the DRA and BRD native adapter gates."""

from decimal import Decimal as D

from plaineda.core.constraints import ConstraintRule, CSet, CSetLayerGroup


def shared_cset_transport_fixture() -> tuple[CSet, ...]:
    """Return the same typed CSet sources to exercise both native owners."""
    return (
        CSet(
            "POWER",
            "physical",
            (ConstraintRule("width_min", D("0.20")),),
            (CSetLayerGroup(("TOP",), (ConstraintRule("width_min", D("0.25")),)),),
        ),
        CSet("CLEARANCE", "spacing", (ConstraintRule("shape_shape", D("0.30")),)),
        CSet("LOCAL", "same_net", (ConstraintRule("shape_shape", D("0.20")),)),
    )


def cset_conversion_loss_fixture() -> tuple[CSet, ...]:
    """Return one quantized LENGTH owner from each generic CSet family."""
    return (
        CSet("PHYSICAL_UNIT", "physical", (ConstraintRule("width_min", D("0.205")),)),
        CSet("SPACING_UNIT", "spacing", (ConstraintRule("line_line", D("0.205")),)),
        CSet("SAMENET_UNIT", "same_net", (ConstraintRule("shape_shape", D("0.205")),)),
    )
