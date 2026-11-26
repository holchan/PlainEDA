"""Only an observed exploded pin recipe explains native SYMBOL_EDITED state."""

from dataclasses import replace

import pytest

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.board import components
from tests.unit.test_component_package_workflows import changed, native_graph


def observed_marker(value, *, exploded=True):
    observed = native_graph()
    observed = replace(
        observed,
        objects=tuple(
            replace(item, properties=(("SYMBOL_EDITED", value),)) if item.locator == "s1" else item
            for item in observed.objects
        ),
    )
    return changed(observed, "p12", isExploded=True if exploded else None)


def test_edit_marker_is_represented_by_explicit_occurrence_recipe_override():
    value = components.read_placement(observed_marker(True))
    first, sibling = value.components
    assert first.properties == ()
    assert first.pin_overrides[0].pin == "2"
    assert first.pin_overrides[0].padstack == "R0402_PAD"
    assert sibling.properties == () and sibling.pin_overrides == ()


@pytest.mark.parametrize("value", [False, 1, "TRUE", None])
def test_nonboolean_or_false_marker_refuses(value):
    with pytest.raises(PlainEDAError) as caught:
        components.read_placement(observed_marker(value))
    assert caught.value.diagnostic.code == "BOARD_UNSUPPORTED_NATIVE_COMPONENT"


def test_unexplained_marker_and_wrong_owner_refuse():
    with pytest.raises(PlainEDAError):
        components.read_placement(observed_marker(True, exploded=False))
    with pytest.raises(PlainEDAError):
        components.read_symbol_properties(
            (("SYMBOL_EDITED", True),),
            {},
            components.read_units(native_graph()),
            target_scope="pins",
            local_padstack_override=True,
        )


def test_declared_property_is_not_suppressed_as_a_generated_marker():
    from plaineda.board import model as m

    declaration = m.PropertyDefinition("SYMBOL_EDITED", "STRING", ("symbols",))
    values = {"symbol_edited": declaration}
    units = components.read_units(native_graph())
    with pytest.raises(PlainEDAError):
        components.read_symbol_properties(
            (("SYMBOL_EDITED", True),), values, units, local_padstack_override=True
        )
    assert components.read_symbol_properties(
        (("SYMBOL_EDITED", "literal"),), values, units, local_padstack_override=True
    ) == (m.Property("SYMBOL_EDITED", "literal"),)
