"""Authored Board comparison, excluding source labels and native identity noise."""

from dataclasses import replace

from plaineda.board import constraints as board_constraints
from plaineda.board import source as board_source
from plaineda.board._codec import encode
from plaineda.board.model import (
    Board,
    BoardTechnology,
    FootprintDefinition,
    Layer,
    LayerFunction,
)
from plaineda.board.unit_conversion import convert_footprint
from plaineda.core.comparison import Change
from plaineda.core.comparison import compare as differences
from plaineda.core.document import Table, freeze, sequence, table
from plaineda.core.source_graph import Inline
from plaineda.core.values import Units
from plaineda.footprint.contacts import Padstack
from plaineda.footprint.recipe_comparison import comparison_recipes


def technology_state(value: BoardTechnology, defaults: BoardTechnology) -> BoardTechnology:
    """Equal live bootstrap values have no independent authored-presence semantics."""
    baseline = {layer.name: layer for layer in defaults.layers}
    conductor_default = baseline.get("TOP")
    layers: list[Layer] = []
    for layer in value.layers:
        default = baseline.get(layer.name)
        if default is None and conductor_default is not None:
            if layer.function is LayerFunction.SIGNAL:
                default = conductor_default
            elif layer.function is LayerFunction.PLANE:
                default = replace(conductor_default, shield=True)
        if default is not None:
            layer = replace(
                layer,
                **{
                    field: ("" if field == "material" else None)
                    for field in (
                        "material",
                        "thickness",
                        "width",
                        "conductivity",
                        "si_ignore",
                        "embedded",
                        "etch_factor",
                        "coupling",
                        "spacing",
                        "frequency",
                        "shield",
                    )
                    if getattr(default, field) is not None
                    and getattr(layer, field) == getattr(default, field)
                },
            )
        if layer.name not in {"TOP", "BOTTOM"} or layer != Layer(layer.name):
            layers.append(layer)
    default_materials = {mat.name.casefold(): mat for mat in defaults.materials}
    referenced = {layer.material.casefold() for layer in layers if layer.material}
    materials = tuple(
        mat
        for mat in value.materials
        if mat.name.casefold() in referenced or default_materials.get(mat.name.casefold()) != mat
    )
    return replace(value, layers=tuple(layers), materials=materials)


def _constraint_assignment_signature(board: Board) -> tuple[tuple[object, ...], ...]:
    declared = {(item.family.value, item.name) for item in board.constraints.sets} | {
        (item.family.replace("_", "-"), item.name) for item in board.constraints.csets
    }
    selectors = (
        "net",
        "component",
        "pin",
        "diff_pair",
        "net_class",
        "region",
        "layer",
        "match_group",
    )
    result: list[tuple[object, ...]] = []
    for assignment in board.constraints.assignments:
        matches = {
            family
            for family, name in declared
            if name == assignment.set
            and (assignment.family is None or family == assignment.family.value)
        }
        family = (
            next(iter(matches))
            if len(matches) == 1
            else (assignment.family.value if assignment.family is not None else "")
        )
        target = tuple(
            (name, getattr(assignment.target, name))
            for name in selectors
            if getattr(assignment.target, name)
        )
        result.append((family, assignment.set, target))
    return tuple(sorted(result))


def _embedded_footprint_state(definition: FootprintDefinition, board_units: Units) -> Table:
    """Compare the package facts Allegro embeds, in the owning Board's units.

    A Board symdef exposes its package bBox from geometry. It does not own the
    standalone DRA drawing extents, so those are omitted from this projection;
    package geometry, pins, padstacks, properties, units and accuracy remain
    compared. The resolved source is projected in memory and never rewritten.
    """
    resolved = replace(
        definition,
        relationship=Inline(Table()),
        footprint=replace(
            definition.footprint,
            inputs=(),
            snapshot=None,
            manifest_path=None,
        ),
    )
    normalized, _ = convert_footprint(resolved, board_units, source_only=True)
    state = normalized.footprint.definition_state
    state = state.with_field(
        "padstacks",
        tuple(
            recipe.document(compact=False).without("schema")
            for recipe in comparison_recipes(
                tuple(Padstack.read(section.document) for section in normalized.footprint.padstacks)
            )
        ),
    )
    design = table(state.require("design")).without("extents")
    state = state.with_field("design", design)
    for section in ("constraints", "electrical"):
        value = state.get(section)
        if isinstance(value, Table):
            state = state.with_field(section, value.without("schema", "source"))
    return state


def state(board: Board, technology_defaults: BoardTechnology | None = None) -> Table:
    # Root id/name identify a source artifact, not the native design filename.
    # Relocated builds must not differ solely because their output was renamed.
    # They remain in source.data and therefore in source digests/public source diff.
    if technology_defaults is not None:
        board = replace(board, technology=technology_state(board.technology, technology_defaults))
    if board.constraints.regions:
        board = replace(
            board,
            constraints=replace(
                board.constraints,
                regions=tuple(
                    replace(
                        region,
                        shapes=tuple(
                            replace(
                                shape,
                                geometry=board_constraints.normalize_region_arc_sector(
                                    shape.geometry
                                ),
                            )
                            for shape in region.shapes
                        ),
                    )
                    for region in board.constraints.regions
                ),
            ),
        )
    # Net pin membership is unordered natively. Canonicalize only its sequence
    # representation; retain duplicate entries so cardinality errors stay visible.
    if board.routing.routes:
        from plaineda.board.routing import normalize as normalize_routes

        vias_barriers = frozenset(v.at for v in board.routing.vias)
        board = replace(
            board,
            routing=replace(
                board.routing,
                routes=normalize_routes(board.routing.routes, barriers=vias_barriers),
            ),
        )
    board = replace(
        board,
        logical=replace(
            board.logical,
            nets=tuple(replace(net, pins=tuple(sorted(net.pins))) for net in board.logical.nets),
        ),
    )
    from plaineda.native.allegro.board.constraints import signature as cset_signature_for

    cset_signature = freeze(cset_signature_for(board))
    value = board_source.data(board).without("id", "name")
    constraints = value.get("constraints")
    if isinstance(constraints, Table):
        remaining = constraints.without("csets", "assignments")
        if not remaining.without("schema").entries:
            value = value.without("constraints")
        else:
            value = value.with_field("constraints", remaining)
    value = value.with_field("constraint_cset_signature", cset_signature)
    value = value.with_field(
        "constraint_assignment_signature", freeze(_constraint_assignment_signature(board))
    )
    if board.footprints:
        value = value.with_field(
            "footprints",
            tuple(
                Table(
                    (
                        ("id", definition.id.value),
                        ("state", _embedded_footprint_state(definition, board.units)),
                    )
                )
                for definition in sorted(board.footprints, key=lambda item: item.id.value)
            ),
        )
    return value


def compare(
    expected: Board, actual: Board, *, technology_defaults: BoardTechnology | None = None
) -> tuple[Change, ...]:
    return differences(state(expected, technology_defaults), state(actual, technology_defaults))


def compare_source(expected: Board, actual: Board) -> tuple[Change, ...]:
    """Compare resolved Board source semantics, retaining authored route widths."""

    def projection(board: Board) -> Table:
        value = board_source.data(board, semantic_routing=False)
        routing = value.get("routing")
        routes = tuple(encode(route) for route in board.routing.routes)
        if isinstance(routing, Table) and routes:
            value = value.with_field("routing", routing.with_field("routes", routes))
        value = table(board_source.canonical_value(value))
        definitions = tuple(table(row) for row in sequence(value.get("footprints", ())))
        if not definitions:
            return value
        normalized: list[Table] = []
        for definition in definitions:
            state = table(definition.require("state"))
            # Typed Footprint projections can restore blank metadata on empty sections.
            for section in ("constraints", "electrical"):
                selected = state.get(section)
                if isinstance(selected, Table) and selected.get("source") == "":
                    selected = selected.without("source")
                    state = (
                        state.with_field(section, selected)
                        if selected.entries
                        else state.without(section)
                    )
            normalized.append(definition.with_field("state", state))
        return value.with_field("footprints", tuple(normalized))

    return differences(
        projection(expected),
        projection(actual),
    )
