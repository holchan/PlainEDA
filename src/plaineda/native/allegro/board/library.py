"""Coexistence of authored package resources in Allegro's shared namespace."""

from pathlib import Path

from plaineda.board import model as m
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.values import Units
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.assets import Resource
from plaineda.native.allegro.build import build as build_footprint
from plaineda.native.allegro.runtime import Runtime


def validate(board: m.Board) -> None:
    """Compare resolved source values before creating any native resource."""
    pads: dict[str, tuple[Units, Table]] = {}
    blocks: dict[int, tuple[Units, Table]] = {}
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
        for block in source.text_blocks:
            value = footprint.units, block.document().without("id")
            if block.index in blocks and blocks[block.index] != value:
                raise PlainEDAError(
                    "BOARD_UNSUPPORTED_NATIVE_COMPONENT",
                    "Embedded packages require equal native values for a shared TextBlock index.",
                    f"footprints.parameters.text_blocks[{block.index}]",
                )
            blocks[block.index] = value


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
        paths = tuple(path for path in library.iterdir() if path.suffix.lower() in {".psm", ".pad"})
        expected = {definition.id.value.casefold() + ".psm"} | {
            recipe.name.casefold() + ".pad"
            for recipe in Sources.resolved(definition.footprint).padstacks
        }
        if {path.name.casefold() for path in paths} != expected:
            raise PlainEDAError(
                "NATIVE_RESOURCE_COLLISION", "Compiled library resources differ from declarations."
            )
        for path in sorted(paths, key=lambda item: item.name.casefold()):
            key = path.name.casefold()
            if key in result:
                if path.suffix.lower() != ".pad":
                    raise PlainEDAError(
                        "NATIVE_RESOURCE_COLLISION", "Embedded packages share a native file name."
                    )
                # Source recipes were compared above. Binary timestamps or
                # serialization differences do not define recipe equivalence.
                continue
            result[key] = Resource.read(path)
    return tuple(result[key] for key in sorted(result))
