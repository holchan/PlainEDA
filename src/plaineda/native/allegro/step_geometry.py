"""Compare bounded analytic STEP boundaries and complete native reference graphs.

Supported models have one shell, planar faces with one LINE boundary, an
identity model frame and resolved intrinsic styles. Planar LINE PCURVEs are
checked against their exact 3D support. Unknown geometry and invalid authored
solid incidence refuse. No CAD import, mesh, fitting, sewing or healing is used.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from fractions import Fraction as Q

from plaineda.native.allegro import step_part21 as p21

type Vector = tuple[Q, Q, Q]
type Color = tuple[Q, Q, Q]
type EdgeUse = tuple[int, int]
type VertexUse = tuple[int, int, int]


@dataclass(frozen=True)
class Normalization:
    scope: str
    source: str
    persisted: str
    method: str


@dataclass(frozen=True)
class Comparison:
    equal: bool
    method: str
    source_sha256: str
    persisted_sha256: str
    normalizations: tuple[Normalization, ...]
    reason: str = ""


@dataclass(frozen=True, order=True)
class _Line:
    direction: Vector
    moment: Vector


@dataclass(frozen=True, order=True)
class _Edge:
    start: Vector
    support: _Line


@dataclass(frozen=True, order=True)
class _Geometry:
    loop: tuple[_Edge, ...]
    normal: Vector
    distance: Q


@dataclass(frozen=True)
class _CurveStyle:
    font: str
    width: Q
    color: Color


@dataclass(frozen=True)
class _Style:
    surface: Color
    curve: _CurveStyle | None


@dataclass(frozen=True)
class _Face:
    geometry: _Geometry
    style: _Style
    vertices: tuple[tuple[int, int], ...]
    edges: tuple[int, ...]


@dataclass(frozen=True)
class _Model:
    geometry: tuple[_Geometry, ...]
    styles: tuple[_Style, ...]
    edge_partition: tuple[tuple[EdgeUse, ...], ...]
    vertex_partition: tuple[tuple[VertexUse, ...], ...]
    wrapper: str
    units: tuple[tuple[str, Q], ...]
    uncertainty: tuple[Q, ...]


def _add(a: Vector, b: Vector) -> Vector:
    return a[0] + b[0], a[1] + b[1], a[2] + b[2]


def _sub(a: Vector, b: Vector) -> Vector:
    return a[0] - b[0], a[1] - b[1], a[2] - b[2]


def _mul(a: Vector, scalar: Q) -> Vector:
    return a[0] * scalar, a[1] * scalar, a[2] * scalar


def _dot(a: Vector, b: Vector) -> Q:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vector, b: Vector) -> Vector:
    return a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]


def _axis(value: Vector, *, oriented: bool = False) -> Vector:
    first = next((number for number in value if number), None)
    if first is None:
        raise p21.unsupported("A STEP direction is zero.")
    return _mul(value, 1 / (abs(first) if oriented else first))


def _arguments(node: p21.Typed, count: int) -> tuple[p21.Value, ...]:
    if len(node.arguments) != count:
        raise p21.unsupported(f"Unsupported {node.kind} argument count.")
    return node.arguments


def _aggregate(value: p21.Value) -> tuple[p21.Value, ...]:
    if not isinstance(value, tuple):
        raise p21.unsupported("STEP requires a complete aggregate.")
    return value


def _number(value: p21.Value) -> Q:
    if not isinstance(value, Q):
        raise p21.unsupported("STEP requires an exact scalar.")
    return value


def _text(value: p21.Value) -> str:
    if not isinstance(value, str):
        raise p21.unsupported("STEP requires a string.")
    return value


def _reference(value: p21.Value) -> p21.Reference:
    if not isinstance(value, p21.Reference):
        raise p21.unsupported("STEP requires an entity reference.")
    return value


def _flag(value: p21.Value) -> bool:
    if value == p21.Enumeration(".T."):
        return True
    if value == p21.Enumeration(".F."):
        return False
    raise p21.unsupported("STEP requires an explicit logical orientation.")


def _vector(value: p21.Value) -> Vector:
    items = _aggregate(value)
    if len(items) != 3:
        raise p21.unsupported("STEP requires a three-dimensional vector.")
    return _number(items[0]), _number(items[1]), _number(items[2])


class _Boundary:
    def __init__(self, document: p21.Document) -> None:
        self.document = document
        self.scale = Q(1)
        self.units: tuple[tuple[str, Q], ...] = ()
        self.uncertainty: tuple[Q, ...] = ()
        self.edge_usage: Counter[int] = Counter()
        self.wrapper = ""
        self.consumed: set[int] = set()
        self.context_reference: p21.Reference | None = None

    def node(self, value: p21.Value, *kinds: str) -> p21.Typed:
        if isinstance(value, p21.Reference):
            self.consumed.add(value.identifier)
        return self.document.node(value, *kinds)

    def components(self, value: p21.Value) -> dict[str, p21.Typed]:
        reference = _reference(value)
        self.consumed.add(reference.identifier)
        return dict(self.document.components(reference))

    def dimension(self, parts: dict[str, p21.Typed], *, length: bool) -> None:
        basis = _arguments(parts["NAMED_UNIT"], 1)[0]
        if basis == p21.Special("*"):
            return
        values = _arguments(self.node(basis, "DIMENSIONAL_EXPONENTS"), 7)
        expected = (Q(1) if length else Q(0),) + (Q(0),) * 6
        if tuple(_number(value) for value in values) != expected:
            raise p21.unsupported("STEP named unit dimensional exponents are inconsistent.")

    def metadata(self) -> None:
        schemas: dict[str, tuple[str, ...]] = {
            "APPLICATION_CONTEXT": ("text",),
            "APPLICATION_PROTOCOL_DEFINITION": (
                "text",
                "text",
                "number",
                "ref:APPLICATION_CONTEXT",
            ),
            "PRODUCT_CATEGORY": ("text", "optional"),
            "PRODUCT_CATEGORY_RELATIONSHIP": (
                "text",
                "optional",
                "ref:PRODUCT_CATEGORY|PRODUCT_RELATED_PRODUCT_CATEGORY",
                "ref:PRODUCT_CATEGORY|PRODUCT_RELATED_PRODUCT_CATEGORY",
            ),
            "PRODUCT_RELATED_PRODUCT_CATEGORY": ("text", "optional", "refs:PRODUCT"),
            "PRODUCT_CONTEXT": ("text", "ref:APPLICATION_CONTEXT", "text"),
            "PRODUCT": ("text", "text", "text", "refs:PRODUCT_CONTEXT"),
            "PRODUCT_DEFINITION_FORMATION": ("text", "optional", "ref:PRODUCT"),
            "PRODUCT_DEFINITION_FORMATION_WITH_SPECIFIED_SOURCE": (
                "text",
                "optional",
                "ref:PRODUCT",
                "source",
            ),
            "PRODUCT_DEFINITION_CONTEXT": ("text", "ref:APPLICATION_CONTEXT", "text"),
            "PRODUCT_DEFINITION": (
                "text",
                "optional",
                "ref:PRODUCT_DEFINITION_FORMATION|PRODUCT_DEFINITION_FORMATION_WITH_SPECIFIED_SOURCE",
                "ref:PRODUCT_DEFINITION_CONTEXT",
            ),
            "PRODUCT_DEFINITION_SHAPE": ("text", "optional", "ref:PRODUCT_DEFINITION"),
            "SHAPE_DEFINITION_REPRESENTATION": (
                "ref:PRODUCT_DEFINITION_SHAPE",
                "ref:SHAPE_REPRESENTATION|ADVANCED_BREP_SHAPE_REPRESENTATION|MANIFOLD_SURFACE_SHAPE_REPRESENTATION",
            ),
            "REPRESENTATION_CONTEXT": ("text", "text"),
            "PARAMETRIC_REPRESENTATION_CONTEXT": (),
            "DIMENSIONAL_EXPONENTS": ("number",) * 7,
        }
        named = {
            "SHAPE_REPRESENTATION",
            "ADVANCED_BREP_SHAPE_REPRESENTATION",
            "MANIFOLD_SURFACE_SHAPE_REPRESENTATION",
            "MANIFOLD_SOLID_BREP",
            "SHELL_BASED_SURFACE_MODEL",
            "CLOSED_SHELL",
            "ADVANCED_FACE",
            "FACE_SURFACE",
            "FACE_BOUND",
            "FACE_OUTER_BOUND",
            "EDGE_LOOP",
            "ORIENTED_EDGE",
            "EDGE_CURVE",
            "VERTEX_POINT",
            "PLANE",
            "SURFACE_CURVE",
            "PCURVE",
            "DEFINITIONAL_REPRESENTATION",
        }
        for record in self.document.records:
            nodes = record.value if isinstance(record.value, tuple) else (record.value,)
            for node in nodes:
                if node.kind in named:
                    if not node.arguments:
                        raise p21.unsupported("A named STEP entity has no declared name.")
                    _text(node.arguments[0])
                roles = schemas.get(node.kind)
                if roles is None:
                    continue
                values = _arguments(node, len(roles))
                for role, value in zip(roles, values, strict=True):
                    if role == "text":
                        _text(value)
                    elif role == "optional":
                        if value != p21.Special("$"):
                            _text(value)
                    elif role == "number":
                        _number(value)
                    elif role == "source":
                        if value not in {
                            p21.Enumeration(".NOT_KNOWN."),
                            p21.Enumeration(".MADE."),
                            p21.Enumeration(".BOUGHT."),
                        }:
                            raise p21.unsupported("STEP product source classification is unknown.")
                    elif role.startswith("ref:"):
                        self.node(_reference(value), *role[4:].split("|"))
                    elif role.startswith("refs:"):
                        items = _aggregate(value)
                        if not items:
                            raise p21.unsupported("STEP metadata membership is empty.")
                        for item in items:
                            self.node(_reference(item), *role[5:].split("|"))

    def unit(self, value: p21.Value, depth: int = 0) -> tuple[str, Q]:
        if depth > 8:
            raise p21.unsupported("STEP unit conversion is too deep.")
        parts = self.components(value)
        if "SI_UNIT" in parts:
            prefix, name = _arguments(parts["SI_UNIT"], 2)
            factor = {p21.Special("$"): Q(1), p21.Enumeration(".MILLI."): Q(1, 1000)}
            if prefix not in factor or name not in {
                p21.Enumeration(".METRE."),
                p21.Enumeration(".RADIAN."),
                p21.Enumeration(".STERADIAN."),
            }:
                raise p21.unsupported("STEP unit is outside the characterized SI profile.")
            expected = {
                ".METRE.": "LENGTH_UNIT",
                ".RADIAN.": "PLANE_ANGLE_UNIT",
                ".STERADIAN.": "SOLID_ANGLE_UNIT",
            }[name.value]
            if set(parts) != {expected, "NAMED_UNIT", "SI_UNIT"}:
                raise p21.unsupported("STEP SI dimension membership differs.")
            _arguments(parts[expected], 0)
            self.dimension(parts, length=name.value == ".METRE.")
            return name.value, factor[prefix]
        if set(parts) != {"CONVERSION_BASED_UNIT", "LENGTH_UNIT", "NAMED_UNIT"} and set(parts) != {
            "CONVERSION_BASED_UNIT",
            "PLANE_ANGLE_UNIT",
            "NAMED_UNIT",
        }:
            raise p21.unsupported("Unsupported STEP conversion unit.")
        _, measure = _arguments(parts["CONVERSION_BASED_UNIT"], 2)
        quantity = self.node(measure, "MEASURE_WITH_UNIT", "LENGTH_MEASURE_WITH_UNIT")
        amount, base = _arguments(quantity, 2)
        scalar = self.node(amount, "LENGTH_MEASURE", "PLANE_ANGLE_MEASURE")
        value = _number(_arguments(scalar, 1)[0])
        if value <= 0:
            raise p21.unsupported("STEP unit conversion must be positive.")
        name, factor = self.unit(base, depth + 1)
        if name not in {".METRE.", ".RADIAN."}:
            raise p21.unsupported("STEP conversion has an unsupported base dimension.")
        expected = "LENGTH_UNIT" if name == ".METRE." else "PLANE_ANGLE_UNIT"
        if expected not in parts:
            raise p21.unsupported("STEP conversion dimension differs from its base.")
        _arguments(parts[expected], 0)
        self.dimension(parts, length=name == ".METRE.")
        expected_measure = "LENGTH_MEASURE" if name == ".METRE." else "PLANE_ANGLE_MEASURE"
        if scalar.kind != expected_measure:
            raise p21.unsupported("STEP conversion measure has the wrong physical dimension.")
        return name, factor * value

    def point(self, value: p21.Value) -> Vector:
        name, coordinates = _arguments(self.node(value, "CARTESIAN_POINT"), 2)
        _text(name)
        return _mul(_vector(coordinates), self.scale)

    def direction(self, value: p21.Value) -> Vector:
        name, coordinates = _arguments(self.node(value, "DIRECTION"), 2)
        _text(name)
        result = _vector(coordinates)
        _axis(result)
        return result

    def placement(self, value: p21.Value) -> tuple[Vector, Vector, Vector]:
        name, origin, z, x = _arguments(self.node(value, "AXIS2_PLACEMENT_3D"), 4)
        _text(name)
        point, normal, axis = self.point(origin), self.direction(z), self.direction(x)
        if _dot(normal, axis):
            raise p21.unsupported("Nonorthogonal STEP placement axes are unsupported.")
        return point, normal, axis

    def context(self) -> p21.Reference:
        shapes = [
            record
            for record in self.document.records
            if isinstance(record.value, p21.Typed)
            and record.value.kind
            in {
                "SHAPE_REPRESENTATION",
                "ADVANCED_BREP_SHAPE_REPRESENTATION",
                "MANIFOLD_SURFACE_SHAPE_REPRESENTATION",
            }
        ]
        if len(shapes) != 1:
            raise p21.unsupported("STEP supports one model representation.")
        representation = self.node(p21.Reference(shapes[0].identifier))
        _, members, context_ref = _arguments(representation, 3)
        self.context_reference = _reference(context_ref)
        items = _aggregate(members)
        context = self.components(context_ref)
        if set(context) != {
            "GEOMETRIC_REPRESENTATION_CONTEXT",
            "GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT",
            "GLOBAL_UNIT_ASSIGNED_CONTEXT",
            "REPRESENTATION_CONTEXT",
        } or _arguments(context["GEOMETRIC_REPRESENTATION_CONTEXT"], 1) != (Q(3),):
            raise p21.unsupported("STEP model context is outside the three-dimensional profile.")
        units = _aggregate(_arguments(context["GLOBAL_UNIT_ASSIGNED_CONTEXT"], 1)[0])
        self.units = tuple(self.unit(unit) for unit in units)
        if tuple(name for name, _ in self.units) != (".METRE.", ".RADIAN.", ".STERADIAN."):
            raise p21.unsupported("STEP requires explicit length, angle and solid-angle units.")
        self.scale = self.units[0][1]
        measures = _aggregate(_arguments(context["GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT"], 1)[0])
        uncertainty: list[Q] = []
        for value in measures:
            measure, unit, name, description = _arguments(
                self.node(value, "UNCERTAINTY_MEASURE_WITH_UNIT"), 4
            )
            _text(name)
            _text(description)
            scalar = self.node(measure, "LENGTH_MEASURE")
            dimension, factor = self.unit(unit)
            number = _number(_arguments(scalar, 1)[0])
            if dimension != ".METRE." or number <= 0:
                raise p21.unsupported("Invalid STEP distance uncertainty.")
            uncertainty.append(number * factor)
        if len(uncertainty) != 1:
            raise p21.unsupported("STEP requires one explicit distance uncertainty.")
        self.uncertainty = tuple(uncertainty)
        placements = [item for item in items if self.node(item).kind == "AXIS2_PLACEMENT_3D"]
        models = [item for item in items if self.node(item).kind != "AXIS2_PLACEMENT_3D"]
        if len(placements) != 1 or len(models) != 1:
            raise p21.unsupported("STEP requires one shell model and one placement.")
        zero, z, x = self.placement(placements[0])
        if (zero, _axis(z, oriented=True), _axis(x, oriented=True)) != (
            (Q(0), Q(0), Q(0)),
            (Q(0), Q(0), Q(1)),
            (Q(1), Q(0), Q(0)),
        ):
            raise p21.unsupported("Nonidentity STEP model placements are unsupported.")
        definitions = [
            record.value
            for record in self.document.records
            if isinstance(record.value, p21.Typed)
            and record.value.kind == "SHAPE_DEFINITION_REPRESENTATION"
        ]
        if len(definitions) != 1 or _arguments(definitions[0], 2)[1] != p21.Reference(
            shapes[0].identifier
        ):
            raise p21.unsupported("STEP representation membership is incomplete.")
        model = self.node(models[0], "MANIFOLD_SOLID_BREP", "SHELL_BASED_SURFACE_MODEL")
        self.wrapper = model.kind
        _, shells = _arguments(model, 2)
        if model.kind == "MANIFOLD_SOLID_BREP":
            return _reference(shells)
        shell_items = _aggregate(shells)
        if len(shell_items) != 1:
            raise p21.unsupported("STEP supports one shell.")
        return _reference(shell_items[0])

    def color(self, value: p21.Value) -> Color:
        name, r, g, b = _arguments(self.node(value, "COLOUR_RGB"), 4)
        _text(name)
        result = _number(r), _number(g), _number(b)
        if any(number < 0 or number > 1 for number in result):
            raise p21.unsupported("STEP intrinsic color is outside zero to one.")
        return result

    def styles(self) -> dict[int, _Style]:
        result: dict[int, _Style] = {}
        styled = {
            record.identifier
            for record in self.document.records
            if isinstance(record.value, p21.Typed) and record.value.kind == "STYLED_ITEM"
        }
        presentations = [
            record.value
            for record in self.document.records
            if isinstance(record.value, p21.Typed)
            and record.value.kind == "MECHANICAL_DESIGN_GEOMETRIC_PRESENTATION_REPRESENTATION"
        ]
        if len(presentations) != 1:
            raise p21.unsupported("STEP needs one complete styled presentation.")
        name, members, context = _arguments(presentations[0], 3)
        _text(name)
        member_ids = tuple(_reference(value).identifier for value in _aggregate(members))
        if (
            _reference(context) != self.context_reference
            or set(member_ids) != styled
            or len(set(member_ids)) != len(member_ids)
        ):
            raise p21.unsupported("STEP presentation membership or unit context differs.")
        for record in self.document.records:
            if not isinstance(record.value, p21.Typed) or record.value.kind != "STYLED_ITEM":
                continue
            name, assignments, item = _arguments(record.value, 3)
            _text(name)
            surfaces: list[Color] = []
            curves: list[_CurveStyle] = []
            for assignment in _aggregate(assignments):
                styles = _aggregate(
                    _arguments(self.node(assignment, "PRESENTATION_STYLE_ASSIGNMENT"), 1)[0]
                )
                for value in styles:
                    style = self.node(value, "SURFACE_STYLE_USAGE", "CURVE_STYLE")
                    if style.kind == "CURVE_STYLE":
                        name, font, width, color = _arguments(style, 4)
                        _text(name)
                        font_name = _text(
                            _arguments(self.node(font, "DRAUGHTING_PRE_DEFINED_CURVE_FONT"), 1)[0]
                        )
                        if font_name != "continuous":
                            raise p21.unsupported("Unsupported STEP curve font.")
                        measure = self.node(width, "POSITIVE_LENGTH_MEASURE")
                        scalar = _number(_arguments(measure, 1)[0]) * self.scale
                        if scalar <= 0:
                            raise p21.unsupported("STEP intrinsic curve width must be positive.")
                        curves.append(_CurveStyle(font_name, scalar, self.color(color)))
                        continue
                    side, side_style = _arguments(style, 2)
                    if side != p21.Enumeration(".BOTH."):
                        raise p21.unsupported("STEP surface side style is unsupported.")
                    name, elements = _arguments(self.node(side_style, "SURFACE_SIDE_STYLE"), 2)
                    _text(name)
                    element_items = _aggregate(elements)
                    if len(element_items) != 1:
                        raise p21.unsupported("STEP surface style must contain one fill.")
                    area = _arguments(self.node(element_items[0], "SURFACE_STYLE_FILL_AREA"), 1)[0]
                    name, colors = _arguments(self.node(area, "FILL_AREA_STYLE"), 2)
                    _text(name)
                    color_items = _aggregate(colors)
                    if len(color_items) != 1:
                        raise p21.unsupported("STEP fill must contain one color.")
                    name, color = _arguments(self.node(color_items[0], "FILL_AREA_STYLE_COLOUR"), 2)
                    _text(name)
                    surfaces.append(self.color(color))
            identifier = _reference(item).identifier
            if len(surfaces) != 1 or len(curves) > 1 or identifier in result:
                raise p21.unsupported("STEP face intrinsic styling is ambiguous.")
            result[identifier] = _Style(surfaces[0], curves[0] if curves else None)
        return result

    def pcurves(self, curve: p21.Typed, support: _Line) -> None:
        _, _, associations, master = _arguments(curve, 4)
        if master not in {
            p21.Enumeration(".PCURVE_S1."),
            p21.Enumeration(".PCURVE_S2."),
            p21.Enumeration(".CURVE_3D."),
        }:
            raise p21.unsupported("Unsupported STEP surface-curve master.")
        values = _aggregate(associations)
        if not 1 <= len(values) <= 2:
            raise p21.unsupported("STEP surface curve needs one or two planar PCURVEs.")
        for value in values:
            _, plane, definition = _arguments(self.node(value, "PCURVE"), 3)
            _, placement = _arguments(self.node(plane, "PLANE"), 2)
            origin, z, x = self.placement(placement)
            if _dot(x, x) != 1 or _dot(z, z) != 1:
                raise p21.unsupported("Nonorthonormal planar PCURVEs are unsupported.")
            y = _cross(z, x)
            _, curves, context_ref = _arguments(
                self.node(definition, "DEFINITIONAL_REPRESENTATION"), 3
            )
            items = _aggregate(curves)
            context = self.components(context_ref)
            if set(context) != {
                "GEOMETRIC_REPRESENTATION_CONTEXT",
                "PARAMETRIC_REPRESENTATION_CONTEXT",
                "REPRESENTATION_CONTEXT",
            } or _arguments(context["GEOMETRIC_REPRESENTATION_CONTEXT"], 1) != (Q(2),):
                raise p21.unsupported("Unsupported STEP PCURVE context.")
            if len(items) != 1:
                raise p21.unsupported("STEP PCURVE needs one exact LINE.")
            _, point, vector = _arguments(self.node(items[0], "LINE"), 3)
            coordinates = _aggregate(_arguments(self.node(point, "CARTESIAN_POINT"), 2)[1])
            _, direction, magnitude = _arguments(self.node(vector, "VECTOR"), 3)
            axis = _aggregate(_arguments(self.node(direction, "DIRECTION"), 2)[1])
            if len(coordinates) != 2 or len(axis) != 2 or _number(magnitude) <= 0:
                raise p21.unsupported("STEP PCURVE needs a nonzero two-dimensional LINE.")
            mapped = _add(
                origin,
                _add(
                    _mul(x, _number(coordinates[0]) * self.scale),
                    _mul(y, _number(coordinates[1]) * self.scale),
                ),
            )
            normal = _axis(_add(_mul(x, _number(axis[0])), _mul(y, _number(axis[1]))))
            if _Line(normal, _cross(mapped, normal)) != support:
                raise p21.unsupported("STEP PCURVE disagrees with its exact analytic 3D LINE.")

    def line(self, value: p21.Value) -> tuple[_Line, Vector, Vector]:
        curve = self.node(value, "LINE", "SURFACE_CURVE")
        line = (
            self.node(_arguments(curve, 4)[1], "LINE") if curve.kind == "SURFACE_CURVE" else curve
        )
        name, point, vector = _arguments(line, 3)
        _text(name)
        origin = self.point(point)
        name, axis, magnitude = _arguments(self.node(vector, "VECTOR"), 3)
        _text(name)
        scalar = _number(magnitude)
        if scalar <= 0:
            raise p21.unsupported("STEP LINE magnitude must be positive.")
        direction = _mul(self.direction(axis), scalar * self.scale)
        normal = _axis(direction)
        support = _Line(normal, _cross(origin, normal))
        if curve.kind == "SURFACE_CURVE":
            self.pcurves(curve, support)
        return support, origin, direction

    def face(self, value: p21.Value, styles: dict[int, _Style]) -> _Face:
        identifier = _reference(value).identifier
        face_node = self.node(value, "ADVANCED_FACE", "FACE_SURFACE")
        if self.wrapper == "MANIFOLD_SOLID_BREP" and face_node.kind != "ADVANCED_FACE":
            raise p21.unsupported(
                "A STEP solid requires its complete advanced-face representation."
            )
        _, bounds, plane, same = _arguments(face_node, 4)
        bound_items = _aggregate(bounds)
        if len(bound_items) != 1:
            raise p21.unsupported("STEP holes or multiple face bounds are unsupported.")
        _, loop, forward = _arguments(
            self.node(bound_items[0], "FACE_BOUND", "FACE_OUTER_BOUND"), 3
        )
        _, edge_values = _arguments(self.node(loop, "EDGE_LOOP"), 2)
        edge_items = _aggregate(edge_values)
        if not 3 <= len(edge_items) <= 1024:
            raise p21.unsupported("STEP planar face boundary size is unsupported.")
        segments: list[tuple[Vector, Vector, _Line]] = []
        vertices: list[tuple[int, int]] = []
        edges: list[int] = []
        for item in edge_items:
            _, start, end, base, orientation = _arguments(self.node(item, "ORIENTED_EDGE"), 5)
            if (start, end) != (p21.Special("*"), p21.Special("*")):
                raise p21.unsupported("Explicit ORIENTED_EDGE endpoints are unsupported.")
            _, start, end, curve, sense = _arguments(self.node(base, "EDGE_CURVE"), 5)
            start_ref, end_ref = _reference(start), _reference(end)
            a = self.point(_arguments(self.node(start_ref, "VERTEX_POINT"), 2)[1])
            b = self.point(_arguments(self.node(end_ref, "VERTEX_POINT"), 2)[1])
            support, origin, direction = self.line(curve)
            if a == b or _dot(_sub(b, a), direction) * (1 if _flag(sense) else -1) <= 0:
                raise p21.unsupported("STEP EDGE_CURVE endpoints or sense disagree.")
            # A recovered surface can carry an existing defective trim. Exact
            # support/endpoints remain comparison authority; solids require
            # exact support and connected identities before any equality claim.
            if self.wrapper == "MANIFOLD_SOLID_BREP" and (
                any(_cross(_sub(a, origin), direction)) or any(_cross(_sub(b, origin), direction))
            ):
                raise p21.unsupported("Authored STEP solid has off-support edge endpoints.")
            if not _flag(orientation):
                a, b, start_ref, end_ref = b, a, end_ref, start_ref
            segments.append((a, b, support))
            vertices.append((start_ref.identifier, end_ref.identifier))
            edge_id = _reference(base).identifier
            edges.append(edge_id)
            self.edge_usage[edge_id] += 1
        if any(
            end != segments[(index + 1) % len(segments)][0]
            for index, (_, end, _) in enumerate(segments)
        ):
            raise p21.unsupported("STEP face boundary has a geometric gap.")
        loop_edges = tuple(_Edge(start, support) for start, _, support in segments)
        if not _flag(forward):
            count = len(loop_edges)
            indexes = (0,) + tuple(range(count - 1, 0, -1))
            loop_edges = tuple(
                _Edge(loop_edges[index].start, loop_edges[(index - 1) % count].support)
                for index in indexes
            )
            vertices = [(end, start) for start, end in reversed(vertices)]
            edges.reverse()
        _, placement = _arguments(self.node(plane, "PLANE"), 2)
        origin, normal, _ = self.placement(placement)
        if not _flag(same):
            normal = _mul(normal, Q(-1))
        normal = _axis(normal, oriented=True)
        if any(_dot(_sub(edge.start, origin), normal) for edge in loop_edges):
            raise p21.unsupported("STEP face vertices do not lie on its exact plane.")
        area = (Q(0), Q(0), Q(0))
        for index, edge in enumerate(loop_edges):
            area = _add(area, _cross(edge.start, loop_edges[(index + 1) % len(loop_edges)].start))
        if _dot(area, normal) <= 0:
            raise p21.unsupported("STEP face winding contradicts its analytic normal.")
        try:
            style = styles.pop(identifier)
        except KeyError as error:
            raise p21.unsupported("STEP face has no resolved intrinsic style.") from error
        offset = min(
            range(len(loop_edges)), key=lambda index: loop_edges[index:] + loop_edges[:index]
        )
        loop_edges = loop_edges[offset:] + loop_edges[:offset]
        vertices = vertices[offset:] + vertices[:offset]
        edges = edges[offset:] + edges[:offset]
        return _Face(
            _Geometry(loop_edges, normal, _dot(normal, origin)),
            style,
            tuple(vertices),
            tuple(edges),
        )

    def read(self) -> _Model:
        self.metadata()
        shell = self.context()
        _, members = _arguments(self.node(shell, "CLOSED_SHELL"), 2)
        items = _aggregate(members)
        if not items or len(set(_reference(item) for item in items)) != len(items):
            raise p21.unsupported("STEP shell has empty or duplicated face membership.")
        styles = self.styles()
        faces = sorted((self.face(item, styles) for item in items), key=lambda face: face.geometry)
        if styles or len({face.geometry for face in faces}) != len(faces):
            raise p21.unsupported("STEP has unused styled geometry or coincident duplicate faces.")
        edge_groups: defaultdict[int, list[EdgeUse]] = defaultdict(list)
        vertex_groups: defaultdict[int, list[VertexUse]] = defaultdict(list)
        geometric_edges: defaultdict[tuple[Vector, Vector], list[tuple[int, bool]]] = defaultdict(
            list
        )
        adjacent: defaultdict[int, set[int]] = defaultdict(set)
        for face_index, face in enumerate(faces):
            for edge_index, edge in enumerate(face.geometry.loop):
                edge_groups[face.edges[edge_index]].append((face_index, edge_index))
                a, b = edge.start, face.geometry.loop[(edge_index + 1) % len(face.edges)].start
                key = (min(a, b), max(a, b))
                geometric_edges[key].append((face_index, a == key[0]))
                for endpoint, vertex in enumerate(face.vertices[edge_index]):
                    vertex_groups[vertex].append((face_index, edge_index, endpoint))
        if self.wrapper == "MANIFOLD_SOLID_BREP":
            if any(count != 2 for count in self.edge_usage.values()):
                raise p21.unsupported(
                    "Authored STEP solid does not share every boundary edge twice."
                )
            for uses in geometric_edges.values():
                if len(uses) != 2 or uses[0][1] == uses[1][1]:
                    raise p21.unsupported(
                        "Authored STEP solid is not an oppositely oriented shell."
                    )
                a, b = uses[0][0], uses[1][0]
                adjacent[a].add(b)
                adjacent[b].add(a)
            visited: set[int] = set()
            pending = [0]
            while pending:
                item = pending.pop()
                if item not in visited:
                    visited.add(item)
                    pending.extend(adjacent[item] - visited)
            if len(visited) != len(faces):
                raise p21.unsupported("Disconnected authored STEP solids are unsupported.")
            for face in faces:
                if any(
                    end != face.vertices[(index + 1) % len(face.vertices)][0]
                    for index, (_, end) in enumerate(face.vertices)
                ):
                    raise p21.unsupported("Authored STEP solid has unjoined boundary vertices.")
        physical = {
            "ADVANCED_BREP_SHAPE_REPRESENTATION",
            "SHAPE_REPRESENTATION",
            "MANIFOLD_SURFACE_SHAPE_REPRESENTATION",
            "MANIFOLD_SOLID_BREP",
            "SHELL_BASED_SURFACE_MODEL",
            "CLOSED_SHELL",
            "ADVANCED_FACE",
            "FACE_SURFACE",
            "FACE_BOUND",
            "FACE_OUTER_BOUND",
            "EDGE_LOOP",
            "ORIENTED_EDGE",
            "EDGE_CURVE",
            "VERTEX_POINT",
            "CARTESIAN_POINT",
            "DIRECTION",
            "VECTOR",
            "LINE",
            "PLANE",
            "AXIS2_PLACEMENT_3D",
            "SURFACE_CURVE",
            "PCURVE",
            "DEFINITIONAL_REPRESENTATION",
        }
        if any(
            record.identifier not in self.consumed and set(p21.kinds(record.value)) & physical
            for record in self.document.records
        ):
            raise p21.unsupported(
                "STEP contains geometry outside the complete observed model boundary."
            )
        return _Model(
            tuple(face.geometry for face in faces),
            tuple(face.style for face in faces),
            tuple(sorted(tuple(sorted(group)) for group in edge_groups.values())),
            tuple(sorted(tuple(sorted(group)) for group in vertex_groups.values())),
            self.wrapper,
            self.units,
            self.uncertainty,
        )


def _binary32_decimal15(value: Q) -> Q:
    if not 0 <= value <= 1:
        raise p21.unsupported("Intrinsic STEP RGB is outside zero to one.")
    if not value:
        return Q(0)

    def power(exponent: int) -> Q:
        return Q(2**exponent) if exponent >= 0 else Q(1, 2 ** (-exponent))

    exponent = value.numerator.bit_length() - value.denominator.bit_length()
    if value < power(exponent):
        exponent -= 1
    exponent = max(-126, exponent)
    scaled = value / power(exponent - 23)
    significand, remainder = divmod(scaled.numerator, scaled.denominator)
    twice = 2 * remainder
    if twice > scaled.denominator or (twice == scaled.denominator and significand % 2):
        significand += 1
    exact = significand * power(exponent - 23)
    with localcontext() as context:
        context.prec = 200
        context.rounding = ROUND_HALF_EVEN
        decimal = Decimal(exact.numerator) / Decimal(exact.denominator)
        return Q(format(decimal, ".15g"))


def _native_style(style: _Style) -> _Style:
    surface = tuple(_binary32_decimal15(value) for value in style.surface)
    curve = style.curve
    if curve is not None:
        color = tuple(_binary32_decimal15(value) for value in curve.color)
        curve = _CurveStyle(curve.font, curve.width, (color[0], color[1], color[2]))
    return _Style((surface[0], surface[1], surface[2]), curve)


def _style_text(styles: tuple[_Style, ...]) -> str:
    entries: list[str] = []
    for style, count in Counter(styles).items():
        surface = ",".join(str(value) for value in style.surface)
        curve = style.curve
        detail = (
            "absent"
            if curve is None
            else (
                f"font={curve.font},width_m={curve.width},RGB="
                + ",".join(str(value) for value in curve.color)
            )
        )
        entries.append(f"{count} faces: surface RGB=({surface}); curve={detail}")
    return "; ".join(sorted(entries))


def _provenance_text(document: p21.Document) -> str:
    names: Counter[tuple[str, str]] = Counter()
    for record in document.records:
        nodes = record.value if isinstance(record.value, tuple) else (record.value,)
        for node in nodes:
            for value in node.arguments:
                if isinstance(value, str):
                    names[(node.kind, value)] += 1
    header = "; ".join(node.kind + repr(node.arguments) for node in document.header)
    labels = "; ".join(
        f"{kind}: {name!r} ({count})" for (kind, name), count in sorted(names.items())
    )
    return header + "; entity labels: " + labels


def _native_writer(document: p21.Document) -> bool:
    return (
        document.header[1].arguments[2:] == ((" ",), (" ",), "Spatial InterOp 3D", " ", " ")
        and document.header[0].arguments == (("STEP AP214",), "1")
        and document.header[2].arguments == (("AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }",),)
    )


def compare(source: bytes, persisted: bytes, *, native_profile: bool = False) -> Comparison:
    """Prove exact graph equality or the explicitly characterized planar profile.

    Source bytes remain canonical assets. A successful boundary comparison
    reports regenerated STEP serialization/provenance and every characterized
    intrinsic-color/context change; it never means raw asset bytes are equal.
    """
    before, after = p21.read(source), p21.read(persisted)
    old_graph, new_graph = p21.graph(before), p21.graph(after)
    old, new = _Boundary(before).read(), _Boundary(after).read()
    notes: list[Normalization] = []
    method = "exact-AP214-reference-graph-v1"

    def result(equal: bool, reason: str = "") -> Comparison:
        return Comparison(equal, method, before.sha256, after.sha256, tuple(notes), reason)

    if before.sha256 != after.sha256:
        notes.append(
            Normalization(
                "step.asset", before.sha256, after.sha256, "STEP-serialization-regenerated"
            )
        )
    for index, field in ((0, "filename"), (1, "timestamp")):
        previous, current = before.header[1].arguments[index], after.header[1].arguments[index]
        if previous != current:
            notes.append(
                Normalization(
                    "step.header." + field,
                    _text(previous),
                    _text(current),
                    "volatile-writer-header",
                )
            )
    if (
        old_graph.header == new_graph.header
        and old_graph.entities == new_graph.entities
        and old_graph.roots == new_graph.roots
    ):
        return result(True)
    if (
        native_profile
        and _native_writer(before)
        and _native_writer(after)
        and old_graph.header == new_graph.header
        and old_graph.layers == ("",)
        and new_graph.layers == ("1",)
    ):
        a, b = p21.graph(before, default_layer=True), p21.graph(after, default_layer=True)
        if (a.roots, a.entities) == (b.roots, b.entities):
            notes.append(
                Normalization(
                    "step.presentation_layer.name", "", "1", "observed-Cadence-empty-layer-default"
                )
            )
            return result(True)
    if (
        native_profile
        and _native_writer(before)
        and _native_writer(after)
        and old_graph.header == new_graph.header
        and old_graph.layers == new_graph.layers == ("1",)
        and old_graph.layer_descriptions == ("",)
        and new_graph.layer_descriptions == ("1",)
    ):
        a = p21.graph(before, default_layer_description=True)
        b = p21.graph(after, default_layer_description=True)
        if (a.roots, a.entities) == (b.roots, b.entities):
            notes.append(
                Normalization(
                    "step.presentation_layer.description",
                    "",
                    "1",
                    "observed-Cadence-empty-layer-description-default",
                )
            )
            return result(True)
    if not native_profile:
        return result(False, "Typed STEP reference graph differs.")
    if before.header[1].arguments[4] == "Spatial InterOp 3D":
        return result(False, "Recovered native STEP reference graph differs.")
    if not _native_writer(after):
        return result(False, "The characterized native STEP serializer is absent.")
    layer_labels = tuple(zip(new_graph.layers, new_graph.layer_descriptions, strict=True))
    if old_graph.layers or layer_labels not in {(), (("", ""),), (("1", ""),), (("1", "1"),)}:
        return result(
            False, "STEP presentation layers differ outside the characterized writer profile."
        )
    method = "exact-planar-LINE-boundary-and-reference-incidence-v1"
    if old.geometry != new.geometry:
        return result(
            False, "Analytic support, trim endpoints, face orientation or membership differs."
        )
    if old.wrapper != new.wrapper:
        return result(False, "Solid/surface model classification differs.")
    if (old.edge_partition, old.vertex_partition) != (new.edge_partition, new.vertex_partition):
        return result(False, "STEP edge/vertex identity sharing or incidence differs.")
    if old.styles != new.styles:
        if tuple(_native_style(style) for style in old.styles) != new.styles:
            return result(
                False, "Intrinsic STEP style differs from the exact binary32 writer profile."
            )
        notes.append(
            Normalization(
                "step.intrinsic_RGB",
                _style_text(old.styles),
                _style_text(new.styles),
                "exact-IEEE-binary32-nearest-even-then-decimal15",
            )
        )
    native_units = ((".METRE.", Q(1, 1000)), (".RADIAN.", Q(1)), (".STERADIAN.", Q(1)))
    degree_units = (
        (".METRE.", Q(1, 1000)),
        (".RADIAN.", Q(436332313, 25000000000)),
        (".STERADIAN.", Q(1)),
    )
    if old.units != new.units:
        if old.units != degree_units or new.units != native_units:
            return result(False, "STEP units differ outside the characterized millimetre profile.")
        notes.append(
            Normalization(
                "step.context.units", repr(old.units), repr(new.units), "planar-mm-degree-to-radian"
            )
        )
    if old.uncertainty != new.uncertainty:
        if old.uncertainty not in {(Q(1, 10**8),), (Q(1, 10**10),)} or new.uncertainty != (
            Q(1, 10**9),
        ):
            return result(
                False, "STEP uncertainty differs outside the characterized writer profile."
            )
        notes.append(
            Normalization(
                "step.context.uncertainty_m",
                repr(old.uncertainty),
                repr(new.uncertainty),
                "declared-quality-change-to-native-1e-6mm",
            )
        )
    notes.append(
        Normalization(
            "step.document.provenance",
            _provenance_text(before),
            _provenance_text(after),
            "neutral-STEP-provenance-and-parameterization-regenerated; exact-boundary-scope",
        )
    )
    return result(True)
