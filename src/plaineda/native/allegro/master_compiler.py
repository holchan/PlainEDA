"""Compile editable pad artwork into disposable SSM/FSM inputs, never native seeds."""

from dataclasses import replace
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import table
from plaineda.core.values import number
from plaineda.footprint.artwork import Cubic, Point
from plaineda.footprint.artwork import Path as Curve
from plaineda.footprint.masters import PadMaster
from plaineda.footprint.package import Footprint
from plaineda.footprint.properties import Definition
from plaineda.native.allegro import artwork_plan, properties
from plaineda.native.allegro.artwork_plan import point
from plaineda.native.allegro.artwork_runtime import handle as artwork_handle
from plaineda.native.allegro.assets import Resource
from plaineda.native.allegro.property_owners import assignments
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.skill import string

NATIVE_UNITS = {"mm": "millimeters", "mil": "mils", "in": "inches", "um": "microns"}


def plan(footprint: Footprint, master: PadMaster) -> str:
    units = footprint.units
    if any(
        isinstance(segment, Cubic)
        for entity in master.artwork.entities
        if isinstance(entity.geometry, Curve)
        for segment in entity.geometry.segments
    ):
        raise PlainEDAError(
            "NATIVE_CAPABILITY_UNAVAILABLE",
            "Exact freeform pad masters need their verified curve carrier.",
            master.source_key,
        )
    extents = table(footprint.section("design").require("extents"))
    low = Point(number(extents.require("min_x")), number(extents.require("min_y")))
    high = Point(number(extents.require("max_x")), number(extents.require("max_y")))
    definitions = Definition.read_all(footprint.section("properties"))
    property_rows = assignments(footprint)
    artwork_program = artwork_plan.plan(
        ((Path("master.toml"), master.artwork),),
        units,
    )
    lines = [
        '(setq pedaEntities (makeTable "plaineda_master_entities" nil))',
        f"(axlDBChangeDesignUnits {string(NATIVE_UNITS[units.name])} {units.accuracy} nil)",
        f'(unless (axlSetSymbolType {string(master.kind.title())}) (error "MASTER_TYPE_FAILED"))',
        f"(unless (axlDBChangeDesignExtents (list {point(low, units)} {point(high, units)})) "
        '(error "MASTER_EXTENTS_FAILED"))',
        *properties.definitions_plan(definitions),
        *artwork_program,
    ]
    owned = {artwork_handle(entity) for entity in master.artwork.entities}
    lines.extend(
        properties.assignments_plan(
            tuple(item for item in property_rows if item.target in owned), definitions
        )
    )
    lines.extend(
        properties.assignments_plan(
            tuple(
                replace(item, target="design")
                for item in property_rows
                if item.target == master.source_key
            ),
            definitions,
        )
    )
    lines.append(
        f"(unless (axlCompileSymbol ?symbol {string(master.name)} "
        f'?type {string(master.kind.title())}) (error "MASTER_COMPILE_FAILED"))'
    )
    return "\n".join(lines) + "\n"


def materialize(
    footprint: Footprint, directory: Path, runtime: Runtime, jobs: int = 1
) -> tuple[Resource, ...]:
    def operation(runtime: Runtime, pair: tuple[int, PadMaster]) -> Resource:
        index, master = pair
        native = directory / f"master-{index + 1:03d}"
        output = master.name + (".ssm" if master.kind == "SHAPE" else ".fsm")
        runtime.run(
            native,
            plan(footprint, master),
            new_name="plaineda_pad_master",
            required=(
                "axlDBChangeDesignUnits",
                "axlDBChangeDesignExtents",
                "axlSetSymbolType",
                "axlCompileSymbol",
                "axlDBCreatePropDictEntry",
                "axlDBGetPropDictEntry",
                "axlDBAddProp",
                "axlPathStart",
                "axlPathLine",
                "axlPathArcCenter",
                "axlPathStartCircle",
                "axlDBCreateOpenShape",
                "axlDBCreateCloseShape",
                "axlDBCreateRectangle",
                "axlDBOpenShape",
                "axlDBCreateVoid",
                "axlDBCreateVoidCircle",
                "axlOK2Void",
            ),
            outputs=(output,),
        )
        return Resource.read(
            native / output
        )

    if not footprint.masters:
        return ()
    if jobs == 1 or runtime.lease is not None:
        return tuple(operation(runtime, pair) for pair in enumerate(footprint.masters))
    with runtime.workers(jobs) as workers:
        return workers.map(operation, enumerate(footprint.masters))
