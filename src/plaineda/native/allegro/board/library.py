"""Coexistence of authored package resources in Allegro's shared namespace."""

from pathlib import Path

from plaineda.board import model as m
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, canonical_json
from plaineda.core.values import Units
from plaineda.footprint.artwork import convert_artwork_units, semantic_data
from plaineda.footprint.masters import PadMaster
from plaineda.footprint.parameters import Settings, TextBlock, convert_parameter_units
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.assets import Resource
from plaineda.native.allegro.build import build as build_footprint
from plaineda.native.allegro.runtime import Runtime

_MASTER_SUFFIX = {"SHAPE": ".ssm", "FLASH": ".fsm"}


def text_blocks(board: m.Board) -> tuple[TextBlock, ...]:
    """Resolve the shared receiving table by native number and complete value."""
    blocks: dict[int, TextBlock] = {}
    names: dict[str, int] = {}
    for definition in board.footprints:
        source = Sources.resolved(definition.footprint)
        _, converted, _ = convert_parameter_units(
            Settings(), source.text_blocks, source.units, board.units
        )
        for ordinal, block in enumerate(converted):
            location = f"footprints[{definition.id.value}].parameters.text_blocks[{ordinal}]"
            previous = blocks.get(block.index)
            if previous is not None and previous.document() != block.document():
                raise PlainEDAError(
                    "BOARD_UNSUPPORTED_NATIVE_COMPONENT",
                    f"Embedded packages require equal complete values for native TextBlock "
                    f"{block.index + 1} (including its name).",
                    location,
                )
            if block.name:
                other = names.get(block.name.casefold())
                if other is not None and other != block.index:
                    raise PlainEDAError(
                        "BOARD_UNSUPPORTED_NATIVE_COMPONENT",
                        f"Native TextBlocks {other + 1} and {block.index + 1} cannot share "
                        f"the name {block.name!r}.",
                        location + ".name",
                    )
                names[block.name.casefold()] = block.index
            blocks[block.index] = block
    return tuple(blocks[index] for index in sorted(blocks))


def _master_key(master: PadMaster) -> tuple[str, str]:
    return master.kind, master.name.casefold()


def _normalized_master(master: PadMaster, units: Units) -> PadMaster:
    """Refuse conversion loss before comparing shared geometry."""
    if master.artwork.units == units:
        return master
    artwork, _ = convert_artwork_units(master.artwork, units)
    return PadMaster(master.name, master.kind, artwork)


def _master_properties(master: PadMaster, source: Sources) -> Table:
    assignments = tuple(
        item.document().without("target")
        for item in source.assignments
        if item.target in {master.source_key, master.id.value}
    )
    names = {
        name.casefold()
        for entity in master.artwork.entities
        for name, _ in entity.properties.entries
    } | {
        item.property.casefold()
        for item in source.assignments
        if item.target in {master.source_key, master.id.value}
    }
    definitions = tuple(
        sorted(
            (item.document() for item in source.definitions if item.name.casefold() in names),
            key=canonical_json,
        )
    )
    return Table(
        (
            ("assignments", tuple(sorted(assignments, key=canonical_json))),
            ("definitions", definitions),
        )
    )


def _master_error(master: PadMaster, message: str) -> PlainEDAError:
    return PlainEDAError(
        "BOARD_UNSUPPORTED_NATIVE_COMPONENT",
        message,
        "footprints.pad_masters." + master.source_key,
    )


def validate(board: m.Board) -> None:
    """Compare resolved source values before creating any native resource."""
    pads: dict[str, tuple[Units, Table]] = {}
    text_blocks(board)
    masters: dict[tuple[str, str], tuple[PadMaster, Table]] = {}
    for definition in board.footprints:
        footprint = definition.footprint
        source = Sources.resolved(footprint)
        for recipe in source.padstacks:
            key = recipe.name.casefold()
            value = footprint.units, recipe.document(compact=False)
            if key in pads and pads[key] != value:
                raise PlainEDAError(
                    "BOARD_UNSUPPORTED_NATIVE_COMPONENT",
                    "A shared native padstack name has conflicting source recipes.",
                    "footprints.padstacks." + recipe.name,
                )
            pads[key] = value
        if len(source.masters) != len({_master_key(item) for item in source.masters}):
            raise _master_error(
                source.masters[0], "A Footprint declares duplicate native pad master names."
            )
        for master in source.masters:
            key = _master_key(master)
            previous = masters.get(key)
            if previous is None:
                masters[key] = master, _master_properties(master, source)
                continue
            before, properties = previous
            if master.name != before.name:
                raise _master_error(
                    master, "A shared native pad master name differs only by spelling."
                )
            try:
                normalized = _normalized_master(master, before.artwork.units)
            except PlainEDAError as error:
                raise _master_error(
                    master,
                    "A shared native pad master has conflicting typed source semantics.",
                ) from error
            if semantic_data(before.artwork).without("id", "layer") != semantic_data(
                normalized.artwork
            ).without("id", "layer") or properties != _master_properties(master, source):
                raise _master_error(master, "Shared pad master source values differ.")


def resources(board: m.Board, staging: Path, runtime: Runtime) -> tuple[Resource, ...]:
    validate(board)
    result: dict[str, Resource] = {}
    for definition in sorted(board.footprints, key=lambda item: item.id.value):
        library = staging / definition.id.value / "library"
        build_footprint(
            definition.footprint,
            library,
            staging / "state",
            runtime,
            library=True,
            native_name=definition.id.value,
        )
        source = Sources.resolved(definition.footprint)
        paths = tuple(
            path
            for path in library.iterdir()
            if path.suffix.lower() in {".psm", ".pad", ".ssm", ".fsm"}
        )
        expected = (
            {definition.id.value.casefold() + ".psm"}
            | {recipe.name.casefold() + ".pad" for recipe in source.padstacks}
            | {master.name.casefold() + _MASTER_SUFFIX[master.kind] for master in source.masters}
        )
        if len(paths) != len(expected) or {path.name.casefold() for path in paths} != expected:
            raise PlainEDAError(
                "NATIVE_RESOURCE_COLLISION", "Compiled library resources differ from declarations."
            )
        for path in sorted(paths, key=lambda item: item.name.casefold()):
            key = path.name.casefold()
            if key in result:
                if path.suffix.lower() == ".psm":
                    raise PlainEDAError(
                        "NATIVE_RESOURCE_COLLISION", "Embedded packages share a native file name."
                    )
            else:
                result[key] = Resource.read(path)
    return tuple(result[key] for key in sorted(result))
