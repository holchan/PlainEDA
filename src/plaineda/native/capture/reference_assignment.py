"""Reference assignment intent has its own Dbo route, independent of text displays."""

from dataclasses import replace

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.capture.mapping import device_for
from plaineda.native.capture.topology import NativeReference
from plaineda.schematic.model import Instance, Schematic, symbol_for
from plaineda.symbol.model import Unit

type Location = tuple[str, str, str, str]


def instances(value: Schematic) -> dict[Location, Instance]:
    scopes = {page: scene.name for scene in value.memberships for page in scene.pages}
    result: dict[Location, Instance] = {}
    for page in value.pages:
        for instance in page.instances:
            symbol = symbol_for(instance, value.definitions)
            device = device_for(symbol, instance.unit, instance.device)
            key = scopes[page.id], page.name, instance.reference, device
            if key in result:
                raise PlainEDAError(
                    "CAPTURE_REFERENCE_ASSIGNMENT_AMBIGUOUS",
                    "Duplicate scoped reference/device.",
                    instance.key,
                )
            result[key] = instance
    return result


def _apply(value: Schematic, fixed: dict[Location, bool]) -> Schematic:
    scopes = {page: scene.name for scene in value.memberships for page in scene.pages}
    scoped = instances(value)
    replacements = {
        (key[0], key[1], id(instance)): replace(instance, reference_fixed=fixed[key])
        for key, instance in scoped.items()
    }
    # Scope plus transient Python identity avoids repeated mapping lookup; one
    # immutable Instance may legitimately appear on separate Pages.
    return replace(
        value,
        pages=tuple(
            replace(
                page,
                instances=tuple(
                    replacements[scopes[page.id], page.name, id(instance)]
                    for instance in page.instances
                ),
            )
            for page in value.pages
        ),
    )


def plan(source: Schematic, decoded: Schematic) -> Schematic:
    """Account for a direct-API field when no display carries it in vendor XML.

    The final native observer never receives this source/plan. It independently
    reads every instance's Reference flag, including instances without displays.
    """
    declarations, projected = instances(source), instances(decoded)
    if declarations.keys() != projected.keys():
        raise PlainEDAError(
            "BUILD_PLAN_MISMATCH", "Native plan changed scoped instance references."
        )
    for key, value in declarations.items():
        if value.reference_fixed and isinstance(value.definition, Unit):
            raise PlainEDAError(
                "CAPTURE_REFERENCE_FIXED_LOCAL_UNSUPPORTED",
                "Fixed references on local drawing blocks require a characterized route.",
                value.key,
            )
        observed = projected[key]
        if observed.reference_fixed != value.reference_fixed and (
            observed.reference_fixed
            or any(display.property == "Part Reference" for display in value.displays)
        ):
            raise PlainEDAError(
                "BUILD_PLAN_MISMATCH",
                "Native XML changed explicit reference assignment state.",
                value.key,
            )
    return _apply(
        decoded, {key: instance.reference_fixed for key, instance in declarations.items()}
    )


def observed(value: Schematic, facts: tuple[NativeReference, ...]) -> Schematic:
    """Merge independently reopened Dbo facts, requiring complete exact coverage."""
    decoded = instances(value)
    native: dict[Location, bool] = {}
    for fact in facts:
        key = fact.scene, fact.page, fact.reference, fact.device
        if key in native:
            raise PlainEDAError(
                "CAPTURE_REFERENCE_ASSIGNMENT_AMBIGUOUS",
                "Repeated native reference observation.",
                fact.reference,
            )
        native[key] = fact.fixed
    if native.keys() != decoded.keys():
        raise PlainEDAError(
            "CAPTURE_REFERENCE_ASSIGNMENT_INCOMPLETE",
            "Native reference observations do not cover the decoded instances exactly.",
        )
    for key, instance in decoded.items():
        if native[key] and isinstance(instance.definition, Unit):
            raise PlainEDAError(
                "CAPTURE_REFERENCE_FIXED_LOCAL_UNSUPPORTED",
                "Local block reference assignment needs a typed native route.",
                instance.key,
            )
        if (
            instance.reference_fixed
            or any(display.property == "Part Reference" for display in instance.displays)
        ) and instance.reference_fixed != native[key]:
            raise PlainEDAError(
                "CAPTURE_REFERENCE_ASSIGNMENT_MISMATCH",
                "Independent Reference assignment state disagrees with exported display state.",
                instance.key,
            )
    return _apply(value, native)
