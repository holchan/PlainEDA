"""Immutable authored Board semantics, independent of native object identities.

Names key declarations; structural geometry has no invented identity. Empty sections
mean no authored override. Native default materialization is a profile concern.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from pathlib import Path as SourcePath

from plaineda.core.constraints import AnalysisMode, CSet
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table
from plaineda.core.geometry import Arc, Geometry, Line, Path, Point, area_geometry_data
from plaineda.core.source_graph import File, Inline, Ref
from plaineda.core.values import EntityId, Units, number
from plaineda.footprint.contacts import Padstack
from plaineda.footprint.package import Footprint

SCHEMA = "plaineda/board/1"


def named(value: str) -> None:
    if not value.strip() or any(ord(char) < 32 for char in value):
        raise PlainEDAError("BOARD_INVALID_NAME", "A semantic name must be nonempty text.")


def unique(values: tuple[str, ...], kind: str) -> None:
    for value in values:
        named(value)
    if len(values) != len(set(values)):
        raise PlainEDAError("BOARD_DUPLICATE_KEY", f"Duplicate {kind} name.")


def positive(value: Decimal, name: str, *, zero: bool = False) -> None:
    value = number(value)
    if value < 0 or value == 0 and not zero:
        raise PlainEDAError(
            "BOARD_INVALID_NUMBER", f"{name} must be {'nonnegative' if zero else 'positive'}."
        )


def closed(boundary: Geometry) -> None:
    if isinstance(boundary, Path) and not boundary.closed:
        raise PlainEDAError("BOARD_OPEN_BOUNDARY", "An area requires a closed contour.")
    area_geometry_data(boundary)


class Side(StrEnum):
    TOP = "top"
    BOTTOM = "bottom"


class LayerFunction(StrEnum):
    SIGNAL = "signal"
    PLANE = "plane"
    DIELECTRIC = "dielectric"
    SOLDER_MASK = "solder-mask"
    PASTE_MASK = "paste-mask"
    SILKSCREEN = "silkscreen"
    MECHANICAL = "mechanical"
    COVERLAY = "coverlay"


class ShapeKind(StrEnum):
    STATIC = "static"
    DYNAMIC = "dynamic"


class Fill(StrEnum):
    SOLID = "solid"
    HATCHED = "hatched"


class Connection(StrEnum):
    DIRECT = "direct"
    THERMAL = "thermal"
    NONE = "none"


@dataclass(frozen=True)
class Property:
    """Only deliberately authored generic user properties enter this namespace."""

    name: str
    value: str | Decimal | bool | int

    def __post_init__(self) -> None:
        named(self.name)
        if self.name.upper().startswith(
            ("PLAINEDA_", "__", "DBID", "BACKDRILL_")
        ) or self.name.upper() in {"GRAFT", "CLIP_DRAWING", "SHAPE_ROUTETAB"}:
            raise PlainEDAError(
                "BOARD_SYSTEM_PROPERTY",
                "Generated/system properties are not user properties.",
                self.name,
            )


@dataclass(frozen=True)
class PropertyDefinition:
    """Design-owned native dictionary declaration, separate from assignments."""

    name: str
    data_type: str
    objects: tuple[str, ...]
    hidden: bool = False
    units: str = ""
    minimum: Decimal | None = None
    maximum: Decimal | None = None

    def __post_init__(self) -> None:
        named(self.name)
        if self.name.upper().startswith("PLAINEDA_") or self.name.upper() == "FIXED":
            raise PlainEDAError(
                "BOARD_SYSTEM_PROPERTY",
                "Generated or built-in dictionaries are not user declarations.",
                self.name,
            )
        objects = tuple(sorted(item.casefold() for item in self.objects))
        if not objects or any(not item for item in objects) or len(objects) != len(set(objects)):
            raise PlainEDAError(
                "BOARD_INVALID_PROPERTY_DEFINITION",
                "A property declaration needs unique native target classes.",
                self.name,
            )
        object.__setattr__(self, "objects", objects)
        if not self.data_type or any(ord(char) < 32 for char in self.data_type):
            raise PlainEDAError(
                "BOARD_INVALID_PROPERTY_DEFINITION", "A property declaration needs a data type."
            )
        if self.minimum is not None:
            object.__setattr__(self, "minimum", number(self.minimum))
        if self.maximum is not None:
            object.__setattr__(self, "maximum", number(self.maximum))
        if self.minimum is not None and self.maximum is not None and self.minimum > self.maximum:
            raise PlainEDAError(
                "BOARD_INVALID_PROPERTY_DEFINITION", "Property minimum exceeds maximum."
            )


@dataclass(frozen=True)
class BoardDesign:
    origin: Point | None = None
    reference: Point | None = None
    description: str | None = None


@dataclass(frozen=True)
class Material:
    name: str
    dielectric_constant: Decimal | None = None
    loss_tangent: Decimal | None = None
    conductivity: Decimal | None = None
    thermal_conductivity: Decimal | None = None
    density: Decimal | None = None

    def __post_init__(self) -> None:
        named(self.name)
        for key in (
            "dielectric_constant",
            "loss_tangent",
            "conductivity",
            "thermal_conductivity",
            "density",
        ):
            value = getattr(self, key)
            if value is not None:
                positive(value, key, zero=key == "loss_tangent")


@dataclass(frozen=True)
class Layer:
    name: str
    function: LayerFunction = LayerFunction.SIGNAL
    material: str = ""
    thickness: Decimal | None = None
    width: Decimal | None = None
    conductivity: Decimal | None = None
    si_ignore: bool | None = None
    embedded: bool | str | None = None
    etch_factor: Decimal | None = None
    coupling: Decimal | None = None
    spacing: Decimal | None = None
    frequency: Decimal | None = None
    shield: bool | None = None
    native_code: int | None = None

    def __post_init__(self) -> None:
        named(self.name)
        for key in (
            "thickness",
            "width",
            "conductivity",
            "etch_factor",
            "coupling",
            "spacing",
            "frequency",
        ):
            value = getattr(self, key)
            if value is not None:
                positive(value, key, zero=True)
        if self.native_code is not None and not 0 <= self.native_code <= 65535:
            raise PlainEDAError(
                "BOARD_INVALID_LAYER_CODE", "A layer code must be bounded.", self.name
            )


@dataclass(frozen=True)
class Stackup:
    name: str
    layers: tuple[str, ...]

    def __post_init__(self) -> None:
        named(self.name)
        unique(self.layers, "stackup layer")
        if not self.layers:
            raise PlainEDAError(
                "BOARD_EMPTY_STACKUP", "An authored stackup needs ordered layers.", self.name
            )


@dataclass(frozen=True)
class Zone:
    stackup: str
    boundary: Geometry
    bend_radius: Decimal | None = None
    name: str | None = None

    def __post_init__(self) -> None:
        named(self.stackup)
        if self.name is not None:
            named(self.name)
        closed(self.boundary)
        if self.bend_radius is not None:
            positive(self.bend_radius, "bend radius")


@dataclass(frozen=True)
class ShapePolicy:
    clearance: Decimal | None = None
    connection: Connection | None = None
    thermal_gap: Decimal | None = None
    thermal_width: Decimal | None = None
    thermal_spokes: int | None = None
    fill: Fill | None = None
    hatch_pitch: Decimal | None = None
    minimum_island_area: Decimal | None = None
    remove_islands: bool | None = None

    def __post_init__(self) -> None:
        for key in (
            "clearance",
            "thermal_gap",
            "thermal_width",
            "hatch_pitch",
            "minimum_island_area",
        ):
            value = getattr(self, key)
            if value is not None:
                positive(value, key, zero=True)
        if self.thermal_spokes is not None and not 1 <= self.thermal_spokes <= 64:
            raise PlainEDAError(
                "BOARD_INVALID_THERMAL", "Thermal spokes must be from 1 through 64."
            )


@dataclass(frozen=True)
class DynamicFilletPolicy:
    enabled: bool = True
    radius: Decimal | None = None
    maximum_length: Decimal | None = None
    minimum_angle: Decimal | None = None

    def __post_init__(self) -> None:
        for key in ("radius", "maximum_length", "minimum_angle"):
            value = getattr(self, key)
            if value is not None:
                positive(value, key, zero=True)


@dataclass(frozen=True)
class SmoothSettings:
    radius: Decimal | None = None
    minimum_angle: Decimal | None = None


@dataclass(frozen=True)
class BoardTechnology:
    layers: tuple[Layer, ...] = ()
    materials: tuple[Material, ...] = ()
    stackups: tuple[Stackup, ...] = ()
    zones: tuple[Zone, ...] = ()
    shape_dynamic: ShapePolicy | None = None
    shape_static: ShapePolicy | None = None
    dynamic_fillet: DynamicFilletPolicy | None = None
    custom_smooth: SmoothSettings | None = None

    @property
    def effective_layers(self) -> tuple[Layer, ...]:
        """Canonical conductors plus explicit overrides/additions, without source boilerplate."""
        authored = {layer.name: layer for layer in self.layers}
        return (
            authored.get("TOP", Layer("TOP")),
            authored.get("BOTTOM", Layer("BOTTOM")),
            *(layer for layer in self.layers if layer.name not in {"TOP", "BOTTOM"}),
        )

    @property
    def effective_stackups(self) -> tuple[Stackup, ...]:
        if any(stack.name == "PRIMARY" for stack in self.stackups):
            return self.stackups
        return (Stackup("PRIMARY", ("TOP", "BOTTOM")), *self.stackups)

    def __post_init__(self) -> None:
        for values, kind in (
            (self.layers, "layer"),
            (self.materials, "material"),
            (self.stackups, "stackup"),
        ):
            unique(tuple(value.name for value in values), kind)
        layers = {layer.name for layer in self.effective_layers}
        materials = {material.name for material in self.materials}
        for layer in self.layers:
            if layer.material and layer.material not in materials:
                raise PlainEDAError(
                    "BOARD_DANGLING_MATERIAL_REFERENCE",
                    "Layer material is not declared.",
                    layer.material,
                )
        for stackup in self.stackups:
            if set(stackup.layers) - layers:
                raise PlainEDAError(
                    "BOARD_DANGLING_LAYER_REFERENCE",
                    "Stackup contains an undeclared layer.",
                    stackup.name,
                )
        for zone in self.zones:
            if zone.stackup not in {stackup.name for stackup in self.effective_stackups}:
                raise PlainEDAError(
                    "BOARD_DANGLING_STACKUP_REFERENCE",
                    "Zone stackup is not declared.",
                    zone.stackup,
                )


class ConstraintFamily(StrEnum):
    PHYSICAL = "physical"
    SPACING = "spacing"
    SAME_NET = "same-net"
    ELECTRICAL = "electrical"


class NetClassDomain(StrEnum):
    """Native class domains; SameNet constraints use the Spacing domain."""

    PHYSICAL = "physical"
    SPACING = "spacing"
    ELECTRICAL = "electrical"


@dataclass(frozen=True, kw_only=True)
class ConstraintValues:
    minimum_width: Decimal | None = None
    maximum_width: Decimal | None = None
    minimum_spacing: Decimal | None = None
    minimum_line_to_pad: Decimal | None = None
    maximum_length: Decimal | None = None
    minimum_length: Decimal | None = None
    maximum_delay: Decimal | None = None
    relative_delay: Decimal | None = None
    impedance: Decimal | None = None
    vias: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        for key in (
            "minimum_width",
            "maximum_width",
            "minimum_spacing",
            "minimum_line_to_pad",
            "maximum_length",
            "minimum_length",
            "maximum_delay",
            "impedance",
        ):
            value = getattr(self, key)
            if value is not None:
                positive(value, key, zero=True)
        if self.relative_delay is not None:
            # Relative delay is a signed scalar in the typed model; validate
            # exact finite input without imposing a nonnegative constraint.
            number(self.relative_delay)
        if (
            self.minimum_width is not None
            and self.maximum_width is not None
            and self.minimum_width > self.maximum_width
        ):
            raise PlainEDAError("BOARD_INVALID_CONSTRAINT", "Minimum width exceeds maximum width.")


@dataclass(frozen=True)
class ConstraintSet(ConstraintValues):
    name: str
    family: ConstraintFamily

    def __post_init__(self) -> None:
        named(self.name)
        super().__post_init__()


@dataclass(frozen=True)
class Target:
    net: str = ""
    component: str = ""
    pin: str = ""
    diff_pair: str = ""
    net_class: str = ""
    region: str = ""
    layer: str = ""
    match_group: str = ""

    def __post_init__(self) -> None:
        if sum(bool(getattr(self, key)) for key in self.__dataclass_fields__) != 1:
            raise PlainEDAError("BOARD_INVALID_TARGET", "Choose exactly one typed semantic target.")


@dataclass(frozen=True)
class ConstraintAssignment:
    set: str
    target: Target
    family: ConstraintFamily | None = None


@dataclass(frozen=True)
class ConstraintOverride:
    target: Target
    values: ConstraintValues
    family: ConstraintFamily


@dataclass(frozen=True)
class ConstraintDesignValue:
    family: ConstraintFamily
    values: ConstraintValues


ConstraintMode = AnalysisMode


@dataclass(frozen=True)
class NetClass:
    name: str
    domain: NetClassDomain
    cset: str = ""

    def __post_init__(self) -> None:
        named(self.name)
        if self.cset:
            named(self.cset)
            if self.cset == "DEFAULT":
                object.__setattr__(self, "cset", "")


@dataclass(frozen=True)
class RegionClassRule:
    """A Region-owned relation to one named NetClass and CSet."""

    domain: NetClassDomain
    class_name: str
    cset: str

    def __post_init__(self) -> None:
        named(self.class_name)
        named(self.cset)


@dataclass(frozen=True)
class RegionShape:
    """One independently owned geometric member of a named constraint Region."""

    layer: str
    geometry: Geometry

    def __post_init__(self) -> None:
        named(self.layer)
        closed(self.geometry)


@dataclass(frozen=True, init=False)
class Region:
    name: str
    shapes: tuple[RegionShape, ...]
    class_rules: tuple[RegionClassRule, ...] = ()

    def __init__(
        self,
        name: str,
        boundary: Geometry | None = None,
        layers: tuple[str, ...] = (),
        class_rules: tuple[RegionClassRule, ...] = (),
        *,
        shapes: tuple[RegionShape, ...] | None = None,
    ) -> None:
        named(name)
        if shapes is None:
            if boundary is None or len(layers) != 1:
                raise PlainEDAError(
                    "BOARD_INVALID_REGION_SHAPE",
                    "A Region requires shapes, or one legacy boundary and layer.",
                )
            shapes = (RegionShape(layers[0], boundary),)
        if not shapes:
            raise PlainEDAError(
                "BOARD_INVALID_REGION_SHAPE", "A Region needs typed geometric child shapes."
            )
        if boundary is not None:
            shapes = (RegionShape(shapes[0].layer, boundary), *shapes[1:])
        if layers:
            if len(layers) == 1:
                layer_values = layers * len(shapes)
            elif len(layers) == len(shapes):
                layer_values = layers
            else:
                raise PlainEDAError(
                    "BOARD_INVALID_REGION_SHAPE",
                    "Legacy layers must name one layer or one layer per Region shape.",
                )
            shapes = tuple(
                RegionShape(layer, shape.geometry)
                for layer, shape in zip(layer_values, shapes, strict=True)
            )
        for shape in shapes:
            closed(shape.geometry)
        keys = tuple((rule.domain, rule.class_name.casefold()) for rule in class_rules)
        if len(keys) != len(set(keys)):
            raise PlainEDAError(
                "BOARD_DUPLICATE_REGION_CLASS_RULE",
                "A Region can define only one CSet relation per class domain.",
                f"constraints.regions[{name}].class_rules",
            )
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "shapes", tuple(shapes))
        object.__setattr__(
            self,
            "class_rules",
            tuple(
                sorted(
                    class_rules,
                    key=lambda item: (item.domain.value, item.class_name.casefold()),
                )
            ),
        )

    @property
    def boundary(self) -> Geometry:
        """Compatibility view of the first shape for existing Region consumers."""
        return self.shapes[0].geometry

    @property
    def layers(self) -> tuple[str, ...]:
        """Compatibility view of the distinct layers used by owned shapes."""
        return tuple(dict.fromkeys(shape.layer for shape in self.shapes))


@dataclass(frozen=True)
class ClassTable:
    name: str
    assignments: tuple[ConstraintAssignment, ...]


@dataclass(frozen=True)
class ClassPair:
    """One source-authored, unordered global or Region-scoped Class-Class relation."""

    classes: tuple[str, str]
    cset: str
    region: str | None = None

    def __post_init__(self) -> None:
        if len(self.classes) != 2:
            raise PlainEDAError(
                "BOARD_INVALID_CLASS_PAIR",
                "A Class-Class relation requires exactly two class names.",
                "constraints.class_pairs.classes",
            )
        for name in self.classes:
            named(name)
        named(self.cset)
        if self.region is not None:
            named(self.region)
        object.__setattr__(self, "classes", tuple(sorted(self.classes)))


@dataclass(frozen=True)
class BoardConstraints:
    sets: tuple[ConstraintSet, ...] = ()
    assignments: tuple[ConstraintAssignment, ...] = ()
    overrides: tuple[ConstraintOverride, ...] = ()
    modes: tuple[ConstraintMode, ...] = ()
    net_classes: tuple[NetClass, ...] = ()
    regions: tuple[Region, ...] = ()
    class_tables: tuple[ClassTable, ...] = ()
    class_pairs: tuple[ClassPair, ...] = ()
    design_values: tuple[ConstraintDesignValue, ...] = ()
    csets: tuple[CSet, ...] = ()

    def __post_init__(self) -> None:
        modes = tuple(
            sorted(self.modes, key=lambda item: (item.family.casefold(), item.name.casefold()))
        )
        mode_keys = tuple((item.family.casefold(), item.name.casefold()) for item in modes)
        if len(mode_keys) != len(set(mode_keys)):
            raise PlainEDAError(
                "BOARD_DUPLICATE_CONSTRAINT_MODE",
                "A Board check can have only one authored Analysis Mode.",
                "constraints.modes",
            )
        object.__setattr__(self, "modes", modes)
        region_keys = tuple(region.name.casefold() for region in self.regions)
        if len(region_keys) != len(set(region_keys)):
            raise PlainEDAError("BOARD_DUPLICATE_KEY", "Duplicate Region name.")
        object.__setattr__(
            self, "regions", tuple(sorted(self.regions, key=lambda item: item.name.casefold()))
        )
        object.__setattr__(
            self,
            "class_pairs",
            tuple(
                sorted(
                    self.class_pairs,
                    key=lambda item: (item.region or "", item.classes, item.cset),
                )
            ),
        )


@dataclass(frozen=True)
class NetCSetAssignments:
    """Generic constraint-set associations owned by one named Net."""

    physical: str = ""
    spacing: str = ""
    same_net: str = ""
    electrical: str = ""

    def __post_init__(self) -> None:
        for field_name in ("physical", "spacing", "same_net", "electrical"):
            name = getattr(self, field_name)
            if name:
                named(name)
                if name == "DEFAULT":
                    object.__setattr__(self, field_name, "")


@dataclass(frozen=True)
class NetClassMemberships:
    """Direct Net-owned NetClass membership by native class domain."""

    physical: str = ""
    spacing: str = ""
    electrical: str = ""

    def __post_init__(self) -> None:
        for field_name in ("physical", "spacing", "electrical"):
            name = getattr(self, field_name)
            if name:
                named(name)


@dataclass(frozen=True)
class Net:
    name: str
    pins: tuple[str, ...] = ()
    properties: tuple[Property, ...] = ()
    csets: NetCSetAssignments = NetCSetAssignments()
    classes: NetClassMemberships = NetClassMemberships()


@dataclass(frozen=True)
class DiffPair:
    name: str
    positive: str
    negative: str
    gap: Decimal | None = None


@dataclass(frozen=True)
class NetGroup:
    name: str
    nets: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "nets",
            tuple(sorted(self.nets, key=lambda item: (item.casefold(), item))),
        )


@dataclass(frozen=True)
class PinPair:
    pins: tuple[str, str]

    def __post_init__(self) -> None:
        pins = tuple(sorted(self.pins, key=lambda value: (value.casefold(), value)))
        object.__setattr__(self, "pins", pins)

    @property
    def name(self) -> str:
        """The native natural key for an unordered pair of physical selectors."""
        return ":".join(self.pins)


@dataclass(frozen=True)
class MatchGroup:
    name: str
    pin_pairs: tuple[str, ...] = ()
    nets: tuple[str, ...] = ()
    tolerance: Decimal | None = None
    target_delay: Decimal | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "pin_pairs",
            tuple(sorted(self.pin_pairs, key=lambda item: (item.casefold(), item))),
        )
        object.__setattr__(
            self,
            "nets",
            tuple(sorted(self.nets, key=lambda item: (item.casefold(), item))),
        )


@dataclass(frozen=True)
class Schedule:
    net: str
    pins: tuple[str, ...]


@dataclass(frozen=True)
class Bus:
    name: str
    nets: tuple[str, ...]


@dataclass(frozen=True)
class XNet:
    name: str
    nets: tuple[str, ...]
    bridge_pins: tuple[str, ...] = ()


@dataclass(frozen=True)
class BoardLogical:
    nets: tuple[Net, ...] = ()
    diff_pairs: tuple[DiffPair, ...] = ()
    net_groups: tuple[NetGroup, ...] = ()
    pin_pairs: tuple[PinPair, ...] = ()
    match_groups: tuple[MatchGroup, ...] = ()
    schedules: tuple[Schedule, ...] = ()
    buses: tuple[Bus, ...] = ()
    xnets: tuple[XNet, ...] = ()


@dataclass(frozen=True)
class PinOverride:
    pin: str
    properties: tuple[Property, ...] = ()
    no_connect: bool | None = None
    padstack: str | None = None

    def __post_init__(self) -> None:
        named(self.pin)
        if self.padstack is not None:
            named(self.padstack)
        object.__setattr__(
            self,
            "properties",
            tuple(sorted(self.properties, key=lambda item: (item.name.casefold(), item.name))),
        )


@dataclass(frozen=True)
class Component:
    refdes: str
    footprint: str
    at: Point
    rotation: Decimal = Decimal(0)
    side: Side = Side.TOP
    fixed: bool = False
    properties: tuple[Property, ...] = ()
    pin_overrides: tuple[PinOverride, ...] = ()

    def __post_init__(self) -> None:
        named(self.refdes)
        named(self.footprint)
        if type(self.fixed) is not bool:
            raise PlainEDAError(
                "BOARD_EXPECTED_BOOLEAN",
                "A boolean is required.",
                "placement.components.fixed",
            )
        from decimal import Inexact, Rounded, localcontext

        with localcontext() as ctx:
            ctx.prec = max(ctx.prec, 200)
            ctx.traps[Inexact] = False
            ctx.traps[Rounded] = False
            rot = number(self.rotation) % Decimal(360)
            if rot < 0:
                rot = (rot + Decimal(360)) % Decimal(360)
            object.__setattr__(self, "rotation", rot)
        override_pins = tuple(item.pin for item in self.pin_overrides)
        if len(override_pins) != len(set(override_pins)):
            raise PlainEDAError(
                "BOARD_DUPLICATE_PIN_OVERRIDE",
                "A component cannot declare duplicate pin overrides.",
                self.refdes,
            )
        object.__setattr__(
            self,
            "properties",
            tuple(sorted(self.properties, key=lambda item: (item.name.casefold(), item.name))),
        )


@dataclass(frozen=True)
class ModuleOccurrence:
    name: str
    definition: str
    at: Point
    rotation: Decimal = Decimal(0)
    side: Side = Side.TOP
    net_bindings: tuple[NetGroup, ...] = ()


@dataclass(frozen=True)
class ViaStructureOccurrence:
    definition: str
    at: Point
    net: str
    rotation: Decimal = Decimal(0)
    mirror: bool = False
    net_bindings: tuple[NetGroup, ...] = ()


@dataclass(frozen=True)
class BoardPlacement:
    components: tuple[Component, ...] = ()
    modules: tuple[ModuleOccurrence, ...] = ()
    via_structures: tuple[ViaStructureOccurrence, ...] = ()


@dataclass(frozen=True)
class Taper:
    end_width: Decimal
    length: Decimal | None = None

    def __post_init__(self) -> None:
        positive(self.end_width, "taper end width")
        if self.length is not None:
            positive(self.length, "taper length")


@dataclass(frozen=True)
class StaticFillet:
    radius: Decimal

    def __post_init__(self) -> None:
        positive(self.radius, "static fillet radius")


@dataclass(frozen=True)
class RouteTab:
    """Exact authored GRAFT grammar retained until every payload field is classified."""

    graft: str
    clip_drawing: str = ""

    def __post_init__(self) -> None:
        named(self.graft)


@dataclass(frozen=True)
class RouteSegment:
    geometry: Line | Arc
    width: Decimal | None = None
    taper: Taper | None = None
    static_fillet: StaticFillet | None = None
    route_tab: RouteTab | None = None
    fixed: bool = False

    def __post_init__(self) -> None:
        if self.width is not None:
            positive(self.width, "segment width")


@dataclass(frozen=True)
class ViaLocator:
    at: Point
    padstack: str
    from_layer: str = ""
    to_layer: str = ""


@dataclass(frozen=True)
class Route:
    net: str
    layer: str
    width: Decimal
    segments: tuple[RouteSegment, ...]
    start_pin: str = ""
    end_pin: str = ""
    start_via: ViaLocator | None = None
    end_via: ViaLocator | None = None
    fixed: bool = False
    dynamic_fillet: DynamicFilletPolicy | None = None

    def __post_init__(self) -> None:
        named(self.net)
        named(self.layer)
        positive(self.width, "route width")
        Path(tuple(segment.geometry for segment in self.segments))
        if self.start_pin and self.start_via or self.end_pin and self.end_via:
            raise PlainEDAError(
                "BOARD_INVALID_ROUTE_ENDPOINT", "A route endpoint selects a pin or a via."
            )


@dataclass(frozen=True)
class Via:
    net: str
    at: Point
    padstack: str
    from_layer: str = ""
    to_layer: str = ""
    fixed: bool = False
    properties: tuple[Property, ...] = ()

    def __post_init__(self) -> None:
        named(self.net)
        named(self.padstack)
        if bool(self.from_layer) != bool(self.to_layer):
            raise PlainEDAError("BOARD_INVALID_VIA_SPAN", "Declare both ends of a via span.")


@dataclass(frozen=True)
class ViaArray:
    name: str
    net: str
    members: tuple[ViaLocator, ...]
    pitch: Point | None = None
    rows: int | None = None
    columns: int | None = None

    def __post_init__(self) -> None:
        named(self.name)
        if not self.members or len(self.members) != len(set(self.members)):
            raise PlainEDAError(
                "BOARD_INVALID_VIA_ARRAY", "A via array needs unique explicit members."
            )
        for count in (self.rows, self.columns):
            if count is not None and count < 1:
                raise PlainEDAError("BOARD_INVALID_VIA_ARRAY", "Array dimensions must be positive.")


@dataclass(frozen=True)
class BoardRouting:
    routes: tuple[Route, ...] = ()
    vias: tuple[Via, ...] = ()
    via_arrays: tuple[ViaArray, ...] = ()


@dataclass(frozen=True)
class CopperShape:
    net: str
    layer: str
    boundary: Geometry
    kind: ShapeKind = ShapeKind.STATIC
    voids: tuple[Geometry, ...] = ()
    priority: int | None = None
    parameters: ShapePolicy | None = None
    properties: tuple[Property, ...] = ()

    def __post_init__(self) -> None:
        named(self.net)
        named(self.layer)
        closed(self.boundary)
        for void in self.voids:
            closed(void)


@dataclass(frozen=True)
class BoardCopper:
    shapes: tuple[CopperShape, ...] = ()


class MechanicalRole(StrEnum):
    DESIGN_OUTLINE = "design-outline"
    ROUTE_KEEPIN = "route-keepin"
    ROUTE_KEEPOUT = "route-keepout"
    PACKAGE_KEEPIN = "package-keepin"
    PACKAGE_KEEPOUT = "package-keepout"
    VIA_KEEPOUT = "via-keepout"
    COPPER_KEEPOUT = "copper-keepout"
    DRAWING = "drawing"


@dataclass(frozen=True)
class Drawing:
    role: MechanicalRole
    geometry: Geometry
    layer: str = ""
    width: Decimal = Decimal(0)
    fixed: bool = False

    def __post_init__(self) -> None:
        positive(self.width, "drawing width", zero=True)
        if self.role != MechanicalRole.DRAWING:
            closed(self.geometry)


@dataclass(frozen=True)
class Text:
    text: str
    at: Point
    layer: str
    height: Decimal
    rotation: Decimal = Decimal(0)
    width: Decimal = Decimal(0)
    mirrored: bool = False
    fixed: bool = False

    def __post_init__(self) -> None:
        named(self.layer)
        positive(self.height, "text height")
        positive(self.width, "text width", zero=True)


@dataclass(frozen=True)
class BoardDrawing:
    geometry: tuple[Drawing, ...] = ()
    texts: tuple[Text, ...] = ()


@dataclass(frozen=True)
class FilmLayer:
    class_name: str
    subclass: str


@dataclass(frozen=True)
class Film:
    name: str
    layers: tuple[FilmLayer, ...]
    mirrored: bool = False
    negative: bool = False
    rotation: Decimal = Decimal(0)
    scale: Decimal = Decimal(1)
    offset: Point = Point(Decimal(0), Decimal(0))
    undefined_line_width: Decimal | None = None

    def __post_init__(self) -> None:
        named(self.name)
        positive(self.scale, "film scale")
        if not self.layers:
            raise PlainEDAError(
                "BOARD_EMPTY_FILM", "A film requires explicit class/subclass selection."
            )


@dataclass(frozen=True)
class BackdrillLayerPair:
    start: str
    to: str
    must_not_cut: str = ""


@dataclass(frozen=True)
class BackdrillOverride:
    pin: str = ""
    via: ViaLocator | None = None
    excluded: bool | None = None
    connector: bool | None = None
    maximum_stub: Decimal | None = None

    def __post_init__(self) -> None:
        if bool(self.pin) == (self.via is not None):
            raise PlainEDAError(
                "BOARD_INVALID_BACKDRILL_TARGET", "Select one component pin or structural via."
            )


@dataclass(frozen=True)
class Backdrill:
    layer_pairs: tuple[BackdrillLayerPair, ...] = ()
    overrides: tuple[BackdrillOverride, ...] = ()
    maximum_stub: Decimal | None = None
    oversize: Decimal | None = None


@dataclass(frozen=True)
class TestPreparation:
    top: bool | None = None
    bottom: bool | None = None
    minimum_pad: Decimal | None = None
    grid: Decimal | None = None
    clearance: Decimal | None = None


@dataclass(frozen=True)
class Waiver:
    rule: str
    participants: tuple[Target, ...]
    reason: str
    at: Point | None = None

    def __post_init__(self) -> None:
        named(self.rule)
        named(self.reason)
        if not self.participants:
            raise PlainEDAError("BOARD_INVALID_WAIVER", "A waiver needs semantic participants.")


@dataclass(frozen=True)
class BoardManufacturing:
    films: tuple[Film, ...] = ()
    backdrill: Backdrill | None = None
    test_preparation: TestPreparation | None = None
    waivers: tuple[Waiver, ...] = ()


@dataclass(frozen=True)
class ShapeLocator:
    net: str
    layer: str
    boundary: Geometry

    def __post_init__(self) -> None:
        closed(self.boundary)


@dataclass(frozen=True)
class GenericGroup:
    name: str
    members: tuple[Target, ...]
    vias: tuple[ViaLocator, ...] = ()
    shapes: tuple[ShapeLocator, ...] = ()


@dataclass(frozen=True)
class PropertyAssignment:
    target: Target
    properties: tuple[Property, ...]


@dataclass(frozen=True)
class BoardProperties:
    definitions: tuple[PropertyDefinition, ...] = ()
    values: tuple[Property, ...] = ()
    assignments: tuple[PropertyAssignment, ...] = ()
    groups: tuple[GenericGroup, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "definitions",
            tuple(sorted(self.definitions, key=lambda item: item.name.casefold())),
        )


@dataclass(frozen=True)
class FootprintDefinition:
    id: EntityId
    footprint: Footprint
    relationship: File | Ref | Inline = field(default=Inline(Table()), compare=False, repr=False)


@dataclass(frozen=True)
class ModuleDefinition:
    id: EntityId
    components: tuple[Component, ...] = ()
    logical: BoardLogical = BoardLogical()
    routing: BoardRouting = BoardRouting()
    copper: BoardCopper = BoardCopper()
    drawing: BoardDrawing = BoardDrawing()


@dataclass(frozen=True)
class ViaStructureDefinition:
    id: EntityId
    logical: BoardLogical = BoardLogical()
    routing: BoardRouting = BoardRouting()
    copper: BoardCopper = BoardCopper()
    drawing: BoardDrawing = BoardDrawing()


@dataclass(frozen=True)
class Attachment:
    name: str
    media_type: str
    payload: bytes
    filename: str
    reference: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        from plaineda.core.values import CanonicalPath

        named(self.name)
        named(self.media_type)
        CanonicalPath(self.filename)
        if "/" in self.filename:
            raise PlainEDAError(
                "BOARD_INVALID_ATTACHMENT", "An attachment filename is one portable component."
            )


@dataclass(frozen=True)
class SourceBinding:
    """Resolved declaration metadata; excluded from authored semantic equality.

    A writer must preserve a deliberate Ref, or refuse if a caller modified its
    resolved value without explicitly changing the source relationship.
    """

    scope: str
    key: str
    relationship: Ref
    target: SourcePath
    digest: str


@dataclass(frozen=True)
class Board:
    id: EntityId
    name: str
    units: Units
    design: BoardDesign = BoardDesign()
    technology: BoardTechnology = BoardTechnology()
    constraints: BoardConstraints = BoardConstraints()
    logical: BoardLogical = BoardLogical()
    placement: BoardPlacement = BoardPlacement()
    routing: BoardRouting = BoardRouting()
    copper: BoardCopper = BoardCopper()
    drawing: BoardDrawing = BoardDrawing()
    manufacturing: BoardManufacturing = BoardManufacturing()
    properties: BoardProperties = BoardProperties()
    footprints: tuple[FootprintDefinition, ...] = ()
    padstacks: tuple[Padstack, ...] = ()
    module_definitions: tuple[ModuleDefinition, ...] = ()
    via_structure_definitions: tuple[ViaStructureDefinition, ...] = ()
    attachments: tuple[Attachment, ...] = ()
    source_bindings: tuple[SourceBinding, ...] = field(default=(), compare=False, repr=False)

    def __post_init__(self) -> None:
        named(self.name)
        # Validation is shared by direct native observations and source decoding.
        from plaineda.board.validation import validate

        validate(self)


SECTIONS = {
    "design": BoardDesign,
    "technology": BoardTechnology,
    "constraints": BoardConstraints,
    "logical": BoardLogical,
    "placement": BoardPlacement,
    "routing": BoardRouting,
    "copper": BoardCopper,
    "drawing": BoardDrawing,
    "manufacturing": BoardManufacturing,
    "properties": BoardProperties,
}
