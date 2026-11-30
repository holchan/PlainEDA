"""Thin 3ds Max 2026 host projection. Run inside Max's Python interpreter.

Source resolution, identity normalization and semantic validation run in the shared
PlainEDA core. This module only constructs and reads public Max shape objects.
"""

import json
import math
import subprocess
import tempfile
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

from pymxs import runtime as rt
from pymxs import undo

KINDS = ("LINE", "CLINE", "SHAPE", "RECTANGLE", "CIRCLE", "ARC", "VOID")
SCALES = {"mm": 1.0, "mil": 0.0254, "in": 25.4, "um": 0.001}
ENTRY = None
PYTHON = None
_DEFINITION = None
_OWNER_DEFINITION = None
_SCENE_DEFINITION = None

_ATTRIBUTES = """attributes PlainEDAArtwork attribID:#(0x50454441,0x00000001) version:1
(
    parameters data rollout:authoring
    (
        kindIndex type:#integer default:1 ui:kindPick
        layerName type:#string default:"PACKAGE GEOMETRY/SILKSCREEN_TOP" ui:layerEdit
        semanticWidth type:#float default:0 ui:widthEdit
        segmentWidths type:#string default:"" ui:strokesEdit
        fillShape type:#boolean default:false ui:fillEdit
        netName type:#string default:"" ui:netEdit
        parentIdentity type:#string default:"" ui:parentEdit
        projectionRecord type:#string default:""
    )
    rollout authoring "PlainEDA"
    (
        dropdownlist kindPick "Type" items:#("LINE","CLINE","SHAPE","RECTANGLE",
            "CIRCLE","ARC","VOID")
        dropdownlist layerPick "Layer" items:#("PACKAGE GEOMETRY/SILKSCREEN_TOP",
            "PACKAGE GEOMETRY/ASSEMBLY_TOP", "PACKAGE GEOMETRY/PLACE_BOUND_TOP",
            "ETCH/TOP", "ETCH/BOTTOM")
        edittext layerEdit "" text:"PACKAGE GEOMETRY/SILKSCREEN_TOP"
        spinner widthEdit "Width (source units)" range:[0,1000000,0] scale:0.001 type:#float
        edittext strokesEdit "Segment widths" text:""
        checkbox fillEdit "Filled"
        edittext netEdit "Net"
        edittext parentEdit "Parent shape"
        on widthEdit changed v do segmentWidths = ""
        on layerPick selected i do layerName = layerPick.items[i]
        on authoring open do
        (
            if findItem layerPick.items layerName == 0 do
                layerPick.items = append layerPick.items layerName
            layerPick.selection = findItem layerPick.items layerName
        )
    )
)"""


@contextmanager
def _scene_edit(label, rollback):
    """Own one Max undo hold and leave a caller's existing hold untouched."""
    owned = not rt.theHold.Holding()
    if owned:
        rt.theHold.Begin()
    try:
        yield
    except BaseException:
        if owned:
            rt.theHold.Cancel()
        else:
            rollback()
        raise
    else:
        if owned:
            rt.theHold.Accept(label)


def _catalog_rollback():
    ca = rt.custAttributes.get(rt.rootNode, _SCENE_DEFINITION, baseObject=False)
    previous = str(ca.header) if ca is not None else None

    def restore():
        current = rt.custAttributes.get(rt.rootNode, _SCENE_DEFINITION, baseObject=False)
        if previous is None:
            if current is not None:
                rt.custAttributes.delete(rt.rootNode, _SCENE_DEFINITION, baseObject=False)
        elif current is not None:
            current.header = previous

    return restore


def configure(python, entry=None):
    """Select the installed/portable shared core explicitly; never use a shell."""
    global PYTHON, ENTRY
    PYTHON = Path(python).resolve()
    ENTRY = Path(entry).resolve() if entry is not None else None
    if not PYTHON.is_file() or (ENTRY is not None and not ENTRY.is_file()):
        raise RuntimeError("PlainEDA's Python or entry point is missing.")


class CoreRejection(RuntimeError):
    """The core explicitly proved that this command published no output."""


def _core_output(returncode, stdout, stderr):
    if not returncode:
        return stdout
    message = stderr.strip() or stdout.strip() or "PlainEDA failed."
    try:
        outcome = json.loads(stdout)
    except (ValueError, TypeError):
        outcome = None
    if (
        isinstance(outcome, dict)
        and outcome.get("schema") == "plaineda/max-save-outcome/1"
        and outcome.get("ok") is False
        and outcome.get("publication") == "rejected"
        and isinstance(outcome.get("error"), str)
        and isinstance(outcome.get("message"), str)
    ):
        raise CoreRejection(message)
    raise RuntimeError(message)


def _core(*arguments):
    if PYTHON is None:
        raise RuntimeError("Configure the PlainEDA core before importing or exporting.")
    result = subprocess.run(
        [
            str(PYTHON),
            *([str(ENTRY)] if ENTRY is not None else ["-m", "plaineda"]),
            *map(str, arguments),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return _core_output(result.returncode, result.stdout, result.stderr)


def _initialize():
    global _DEFINITION, _OWNER_DEFINITION, _SCENE_DEFINITION
    rt.execute("""
        fn pedaLocalKnot n s k = in coordsys local (getKnotPoint n s k)
        fn pedaLocalIn n s k = in coordsys local (getInVec n s k)
        fn pedaLocalOut n s k = in coordsys local (getOutVec n s k)
    """)
    if _DEFINITION is None:
        _DEFINITION = rt.execute(_ATTRIBUTES)
        _OWNER_DEFINITION = rt.execute("""attributes PlainEDAOwner
            attribID:#(0x50454441,0x00000002) version:1
            (parameters data (record type:#string default:""))""")
        _SCENE_DEFINITION = rt.execute("""attributes PlainEDADocument
            attribID:#(0x50454441,0x00000003) version:1
            (parameters data (header type:#string default:""))""")
        rt.callbacks.removeScripts(id=rt.name("PlainEDACloneOwnership"))
        rt.callbacks.addScript(
            rt.name("postNodesCloned"),
            'python.execute "import plaineda_max; plaineda_max._on_nodes_cloned()"',
            id=rt.name("PlainEDACloneOwnership"),
        )
    return _DEFINITION


def _scene_catalog():
    _initialize()
    ca = rt.custAttributes.get(rt.rootNode, _SCENE_DEFINITION, baseObject=False)
    if ca is None or not str(ca.header):
        return {"schema": "plaineda/max-scene/2", "active": None, "documents": []}
    record = json.loads(str(ca.header))
    if set(record) == {"id", "unit", "accuracy"}:
        return {
            "schema": "plaineda/max-scene/2",
            "active": record["id"],
            "documents": [{"header": str(ca.header), "label": "Artwork"}],
        }
    if (
        record.get("schema") != "plaineda/max-scene/2"
        or set(record) != {"schema", "active", "documents"}
        or not isinstance(record["documents"], list)
    ):
        raise RuntimeError("Unsupported PlainEDA scene metadata.")
    identities = set()
    for document in record["documents"]:
        if (
            not {"header", "label"} <= set(document)
            or set(document)
            - {
                "header",
                "label",
                "context",
                "session",
                "source",
                "baseline",
                "owner",
                "pending_save",
            }
            or not isinstance(document["label"], str)
            or ("pending_save" in document and not isinstance(document["pending_save"], str))
        ):
            raise RuntimeError("Invalid PlainEDA document metadata.")
        identity = json.loads(document["header"])["id"]
        context = document.get("context")
        if context is not None and (
            not isinstance(context, dict)
            or context.get("schema") != "plaineda/artwork-context/1"
            or context.get("document") != identity
            or context.get("role") not in {"ARTWORK", "SHAPE", "FLASH"}
        ):
            raise RuntimeError("Invalid artwork editing context.")
        if identity in identities:
            raise RuntimeError("A scene contains duplicate PlainEDA document identities.")
        identities.add(identity)
    if record["active"] is not None and record["active"] not in identities:
        raise RuntimeError("The active PlainEDA document is missing from this scene.")
    return record


def _store_catalog(record):
    ca = rt.custAttributes.get(rt.rootNode, _SCENE_DEFINITION, baseObject=False)
    if ca is None:
        rt.custAttributes.add(rt.rootNode, _SCENE_DEFINITION, baseObject=False)
        ca = rt.custAttributes.get(rt.rootNode, _SCENE_DEFINITION, baseObject=False)
    ca.header = json.dumps(record, ensure_ascii=False, allow_nan=False)


def _scene_header(
    header=None, label=None, context=None, session=None, source=None, baseline=None, owner=None
):
    record = _scene_catalog()
    if header is not None:
        identity = json.loads(header)["id"]
        existing = next(
            (item for item in record["documents"] if json.loads(item["header"])["id"] == identity),
            None,
        )
        if existing is not None and json.loads(existing["header"]) != json.loads(header):
            raise RuntimeError("The document's units or accuracy conflict with this scene.")
        if existing is None:
            existing = {"header": header, "label": label or "Artwork"}
            record["documents"].append(existing)
        if context is not None:
            existing["context"] = context
        if session is not None:
            existing["session"] = str(session)
        if source is not None:
            existing["source"] = str(source)
        if owner is not None:
            existing["owner"] = str(owner)
        if baseline is not None:
            existing["baseline"] = baseline
        record["active"] = identity
        _store_catalog(record)
    return next(
        (
            item["header"]
            for item in record["documents"]
            if json.loads(item["header"])["id"] == record["active"]
        ),
        None,
    )


def documents():
    """Expose scene document choices, including empty artwork and legacy scenes."""
    record = _scene_catalog()
    known = {json.loads(item["header"])["id"]: item for item in record["documents"]}
    counts = {}
    for node in list(rt.objects):
        raw = _record(node)
        if raw:
            header = json.loads(raw)["header"]
            identity = json.loads(header)["id"]
            counts[identity] = counts.get(identity, 0) + 1
            if identity in known and json.loads(known[identity]["header"]) != json.loads(header):
                raise RuntimeError("A document's node units conflict with its scene header.")
            if identity not in known:
                item = {"header": header, "label": "Artwork"}
                record["documents"].append(item)
                known[identity] = item
    return [
        {
            "id": identity,
            "label": item["label"],
            "unit": json.loads(item["header"])["unit"],
            "objects": counts.get(identity, 0),
            "active": identity == record["active"],
            "source": item.get("source", ""),
            "session": item.get("session", ""),
        }
        for identity, item in known.items()
    ]


def activate_document(identity):
    record = _scene_catalog()
    headers = [item["header"] for item in record["documents"]]
    headers.extend(
        json.loads(_record(node))["header"] for node in list(rt.objects) if _record(node)
    )
    header = next((value for value in headers if json.loads(value)["id"] == identity), None)
    if header is None:
        raise RuntimeError("Choose an artwork document present in the scene.")
    _scene_header(header)
    return identity


def _on_nodes_cloned():
    """Copy document membership and explicit parent links within a cloned group."""
    originals, copies, _ = rt.callbacks.notificationParam()
    pairs = list(zip(originals, copies, strict=True))
    handles = {int(original.handle): int(clone.handle) for original, clone in pairs}
    for original, clone in pairs:
        record = _record(original)
        if record:
            clone.name = rt.uniqueName(str(original.name))
            payload = json.loads(record)
            payload["parent"] = handles.get(payload.get("parent", 0), payload.get("parent", 0))
            owner = rt.custAttributes.get(clone, _OWNER_DEFINITION, baseObject=False)
            if owner is None:
                rt.custAttributes.add(clone, _OWNER_DEFINITION, baseObject=False)
                owner = rt.custAttributes.get(clone, _OWNER_DEFINITION, baseObject=False)
            owner.record = json.dumps(payload, ensure_ascii=False, allow_nan=False)


def _scene_per_mm():
    value = float(rt.units.decodeValue("1mm"))
    if not math.isfinite(value) or value <= 0:
        raise RuntimeError("The Max scene has an invalid physical system scale.")
    return value


def _p(value, scale):
    return rt.Point3(float(value[0]) * scale, float(value[1]) * scale, 0)


def _world(value, node, factor):
    world = value * node.objectTransform
    if abs(float(world.z)) * factor > 1e-6:
        raise RuntimeError("PlainEDA artwork must lie in the XY plane.")
    return [float(world.x) * factor, float(world.y) * factor]


def _basis(node):
    matrix = node.objectTransform
    x, y = matrix.row1, matrix.row2
    xx = float(rt.dot(x, x))
    yy = float(rt.dot(y, y))
    xy = float(rt.dot(x, y))
    if xx <= 0 or yy <= 0 or abs(xy) > max(xx, yy) * 1e-6 or abs(xx - yy) > max(xx, yy) * 1e-6:
        raise RuntimeError(
            "A circle or arc needs uniform scale without shear; convert it to a spline first."
        )
    if abs(float(x.z)) + abs(float(y.z)) > 1e-6:
        raise RuntimeError("PlainEDA artwork must lie in the XY plane.")
    return math.sqrt(xx), float(rt.cross(x, y).z) < 0


def _spline(node, factor):
    """Evaluate a disposable copy, preserving the user's actual modifier stack."""
    with undo(False):
        return _evaluated_spline(node, factor)


def _evaluated_spline(node, factor):
    disposable = rt.copy(node)
    try:
        rt.convertToSplineShape(disposable)
        if int(rt.numSplines(disposable)) != 1:
            raise RuntimeError("One PlainEDA entity requires one connected spline.")
        count = int(rt.numKnots(disposable, 1))
        closed = bool(rt.isClosed(disposable, 1))
        if count < 2:
            raise RuntimeError("A spline requires at least two knots.")
        segments = []
        for index in range(1, count + (1 if closed else 0)):
            following = index % count + 1
            start = _world(rt.pedaLocalKnot(disposable, 1, index), disposable, factor)
            end = _world(rt.pedaLocalKnot(disposable, 1, following), disposable, factor)
            curve = str(rt.getSegmentType(disposable, 1, index)).lower() == "curve"
            segment = {"type": "cubic" if curve else "line", "start": start, "end": end}
            if curve:
                segment["control1"] = _world(
                    rt.pedaLocalOut(disposable, 1, index), disposable, factor
                )
                segment["control2"] = _world(
                    rt.pedaLocalIn(disposable, 1, following), disposable, factor
                )
            segments.append(segment)
        return {"type": "path", "closed": closed, "segments": segments}
    finally:
        rt.delete(disposable)


def _geometry(node, unit):
    factor = 1.0 / (_scene_per_mm() * SCALES[unit])
    cls = str(rt.classOf(node.baseObject)).lower()
    if int(node.modifiers.count) == 0 and cls == "circle":
        scale, _ = _basis(node)
        return {
            "type": "circle",
            "center": _world(rt.Point3(0, 0, 0), node, factor),
            "radius": float(node.radius) * scale * factor,
        }
    if (
        int(node.modifiers.count) == 0
        and cls == "rectangle"
        and rt.isProperty(node, rt.name("cornerRadius"))
        and float(node.cornerRadius) == 0
    ):
        width, height = float(node.width) / 2, float(node.length) / 2
        corners = [
            _world(rt.Point3(x, y, 0), node, factor)
            for x, y in ((-width, -height), (width, -height), (width, height), (-width, height))
        ]
        return {
            "type": "path",
            "closed": True,
            "segments": [
                {"type": "line", "start": corners[i], "end": corners[(i + 1) % 4]} for i in range(4)
            ],
        }
    if int(node.modifiers.count) == 0 and cls == "arc" and not bool(node.pie):
        scale, reflected = _basis(node)
        start_angle = math.radians(float(rt.getProperty(node, rt.name("from"))))
        end_angle = math.radians(float(rt.getProperty(node, rt.name("to"))))
        radius = float(node.radius)
        start = _world(
            rt.Point3(radius * math.cos(start_angle), radius * math.sin(start_angle), 0),
            node,
            factor,
        )
        end = _world(
            rt.Point3(radius * math.cos(end_angle), radius * math.sin(end_angle), 0), node, factor
        )
        clockwise = bool(node.reverse) != reflected
        if bool(node.reverse):
            start, end = end, start
        return {
            "type": "path",
            "closed": False,
            "segments": [
                {
                    "type": "arc",
                    "start": start,
                    "end": end,
                    "center": _world(rt.Point3(0, 0, 0), node, factor),
                    "clockwise": clockwise,
                }
            ],
        }
    return _spline(node, factor)


def _create_shape(entity, unit, owned=None):
    geometry = entity["geometry"]
    scale = SCALES[unit] * _scene_per_mm()
    if geometry["type"] == "circle":
        node = rt.Circle(radius=float(geometry["radius"]) * scale)
        if owned is not None:
            owned.append(node)
        node.position = _p(geometry["center"], scale)
        return node
    source = geometry["segments"]
    if len(source) == 1 and source[0]["type"] == "arc":
        segment = source[0]
        center = segment["center"]
        start, end = segment["start"], segment["end"]
        if segment["clockwise"]:
            start, end = end, start
        a = math.degrees(math.atan2(start[1] - center[1], start[0] - center[0])) % 360
        b = math.degrees(math.atan2(end[1] - center[1], end[0] - center[0])) % 360
        if b <= a:
            b += 360
        node = rt.Arc(radius=math.hypot(start[0] - center[0], start[1] - center[1]) * scale)
        if owned is not None:
            owned.append(node)
        rt.setProperty(node, rt.name("from"), a)
        rt.setProperty(node, rt.name("to"), b)
        node.reverse = segment["clockwise"]
        node.position = _p(center, scale)
        return node
    if (
        entity["kind"] == "RECTANGLE"
        and len(source) == 4
        and all(s["type"] == "line" for s in source)
    ):
        xs = sorted(set(s["start"][0] for s in source))
        ys = sorted(set(s["start"][1] for s in source))
        if len(xs) == len(ys) == 2:
            node = rt.Rectangle(width=(xs[1] - xs[0]) * scale, length=(ys[1] - ys[0]) * scale)
            if owned is not None:
                owned.append(node)
            node.position = _p([(xs[0] + xs[1]) / 2, (ys[0] + ys[1]) / 2], scale)
            return node
    segments = source
    if any(s["type"] == "arc" for s in segments):
        raise RuntimeError("A mixed path requires its shared-core viewport projection.")
    node = rt.SplineShape()
    if owned is not None:
        owned.append(node)
    rt.addNewSpline(node)
    knots = len(segments) if geometry["closed"] else len(segments) + 1
    for index in range(knots):
        outgoing = segments[index] if index < len(segments) else None
        incoming = segments[index - 1] if index or geometry["closed"] else None
        point = outgoing["start"] if outgoing else incoming["end"]
        in_vec = incoming["control2"] if incoming and incoming["type"] == "cubic" else point
        out_vec = outgoing["control1"] if outgoing and outgoing["type"] == "cubic" else point
        knot_type = "bezierCorner" if in_vec != point or out_vec != point else "corner"
        segment_type = "curve" if outgoing and outgoing["type"] == "cubic" else "line"
        rt.addKnot(
            node,
            1,
            rt.name(knot_type),
            rt.name(segment_type),
            _p(point, scale),
            _p(in_vec, scale),
            _p(out_vec, scale),
        )
    if geometry["closed"]:
        rt.close(node, 1)
    rt.updateShape(node)
    return node


def _metadata_source(entity):
    return _exact_json(
        {key: entity[key] for key in ("width", "properties", "segment_widths") if key in entity}
    )


def _attach(node, entity, header, definition):
    if not rt.isProperty(node.baseObject, rt.name("PlainEDAArtwork")):
        rt.custAttributes.add(node.baseObject, definition)
    ca = node.PlainEDAArtwork
    ca.kindIndex = KINDS.index(entity["kind"]) + 1
    ca.layerName, ca.semanticWidth = entity["layer"], float(entity["width"])
    ca.segmentWidths = ", ".join(str(value) for value in entity.get("segment_widths", []))
    ca.fillShape, ca.netName = entity["filled"], entity["net"]
    ca.parentIdentity = entity.get("parent", "")
    payload = {
        "schema": "plaineda/max-node/2",
        "source": _metadata_source(entity),
        "header": header,
        "width_witness": float(ca.semanticWidth),
        "parent": int(ca.parentIdentity) if str(ca.parentIdentity).isdigit() else 0,
        "parent_witness": str(ca.parentIdentity),
        "node_local": True,
    }
    rt.custAttributes.add(node, _OWNER_DEFINITION, baseObject=False)
    rt.custAttributes.get(node, _OWNER_DEFINITION, baseObject=False).record = json.dumps(
        payload, ensure_ascii=False, allow_nan=False
    )
    ca.projectionRecord = json.dumps(payload, ensure_ascii=False, allow_nan=False)


def import_artwork(path, owner=None, artwork=None):
    """Import through the canonical core as one undoable scene operation."""
    arguments = ["artwork", "open", str(Path(path).resolve()), "--json"]
    if owner is not None:
        arguments.extend(["--owner", str(Path(owner).resolve())])
    if artwork is not None:
        arguments.extend(["--artwork", artwork])
    raw = _core(*arguments)
    return _open_projection(raw, path)


def scopes(path):
    return json.loads(_core("artwork", "scopes", str(Path(path).resolve()), "--json"))["scopes"]


def _projection_rows(document):
    """Flatten explicit source ownership for visible host occurrences."""
    rows = []

    def append(entity, parent=None):
        index = len(rows)
        rows.append((entity, parent))
        for child in entity.get("voids", []):
            append(child, index)

    for entity in document["entities"]:
        append(entity)
    identities = {entity["id"]: index for index, (entity, _) in enumerate(rows) if "id" in entity}
    return [
        (
            entity,
            identities[entity["parent"]] if parent is None and entity.get("parent") else parent,
        )
        for entity, parent in rows
    ]


def _open_projection(raw, path):
    """Project engine-provided session content without discovering semantic owners."""
    envelope = json.loads(raw)
    document = envelope["source"]
    exact = json.loads(raw, parse_float=Decimal)["source"]
    projected = envelope["projection"]
    projected_exact = json.loads(raw, parse_float=Decimal)["projection"]
    source_rows = _projection_rows(exact)
    reserved_names = {entity["id"] for entity, _ in source_rows if "id" in entity}
    context = envelope.get("context")
    ordinary = context is None or context["role"] == "ARTWORK"
    unit = document.get("units", document.get("unit"))
    source_key = (
        context.get("document")
        if context is not None and context.get("role") in {"SHAPE", "FLASH"}
        else document.get("id", document.get("layer"))
    )
    if not isinstance(unit, str) or not isinstance(source_key, str) or not source_key:
        raise RuntimeError("Artwork source does not declare a document key and canonical units.")
    fields = {"id": source_key, "unit": unit, "accuracy": document["accuracy"]}
    if ordinary:
        fields.update(id="session:" + str(uuid4()), key=source_key)
    header = json.dumps(fields)
    if any(
        item.get("source") == envelope["source_path"]
        and item.get("owner", "") == envelope.get("owner_path", "")
        for item in _scene_catalog()["documents"]
    ):
        raise RuntimeError("This artwork is already open; choose it in the document picker.")
    definition = _initialize()
    created = []
    restore_catalog = _catalog_rollback()
    selection = list(rt.selection)

    def rollback():
        for node in created:
            if rt.isValidNode(node):
                rt.delete(node)
        restore_catalog()
        rt.select(rt.Array(*(node for node in selection if rt.isValidNode(node))))

    with _scene_edit("Open PlainEDA artwork", rollback):
        for index, ((precise, _), (proxy, _), (proxy_precise, _)) in enumerate(
            zip(
                source_rows,
                _projection_rows(projected),
                _projection_rows(projected_exact),
                strict=True,
            )
        ):
            node = _create_shape(proxy, unit, created)
            name = precise.get("id")
            if name is None:
                name = f"{precise['kind'].lower()}-{index + 1}"
                while name in reserved_names:
                    name += "-copy"
            reserved_names.add(name)
            node.name = name
            _attach(
                node,
                precise | {"segment_widths": proxy_precise.get("segment_widths", [])},
                header,
                definition,
            )
        for (_, parent_index), node in zip(source_rows, created, strict=True):
            parent = int(created[parent_index].handle) if parent_index is not None else 0
            node.PlainEDAArtwork.parentIdentity = str(parent) if parent else ""
            payload = json.loads(_record(node))
            payload["parent"] = parent
            payload["parent_witness"] = str(node.PlainEDAArtwork.parentIdentity)
            precise = source_rows[created.index(node)][0]
            if precise["geometry"]["type"] == "circle":
                payload["circle_reading"] = {
                    "source": _exact_json(precise["geometry"]),
                    "evaluated": _geometry(node, unit),
                    "occurrence": created.index(node),
                }
                payload["circle_handle"] = int(node.handle)
            rt.custAttributes.get(node, _OWNER_DEFINITION, baseObject=False).record = json.dumps(
                payload
            )
        context = dict(context, document=fields["id"]) if context else None
        _scene_header(
            header,
            context["label"] if context else Path(path).stem,
            context,
            envelope["session"],
            envelope["source_path"],
            envelope["baseline_digest"],
            owner=envelope.get("owner_path", ""),
        )
        editable = list(created)
        helper_document = dict(document, id=fields["id"], unit=unit)
        _create_helpers(envelope.get("helpers", []), helper_document, created)
        if editable:
            check_artwork(editable)
            rt.select(rt.Array(*editable))
        rt.redrawViews()
    return editable


def _create_helpers(helpers, document, owned):
    scale = SCALES[document["unit"]] * _scene_per_mm()
    layer = rt.LayerManager.getLayerFromName("PlainEDA context")
    if layer is None:
        layer = rt.LayerManager.newLayerFromName("PlainEDA context")
    for helper in helpers:
        if helper["type"] == "anchor":
            node = rt.Point(size=0.35 * scale, cross=True, box=False)
            node.position = _p(helper["point"], scale)
        elif helper["type"] == "geometry":
            node = _create_shape(helper["entity"], document["unit"])
        elif helper["type"] == "bounds":
            minimum, maximum = helper["minimum"], helper["maximum"]
            node = rt.Rectangle(
                width=(maximum[0] - minimum[0]) * scale, length=(maximum[1] - minimum[1]) * scale
            )
            node.position = _p(
                [(minimum[0] + maximum[0]) / 2, (minimum[1] + maximum[1]) / 2], scale
            )
        elif helper["type"] in {"circle", "rectangle"}:
            node = (
                rt.Circle(radius=float(helper["width"]) * scale / 2)
                if helper["type"] == "circle"
                else rt.Rectangle(
                    width=float(helper["width"]) * scale, length=float(helper["height"]) * scale
                )
            )
            node.position = _p(helper["center"], scale)
            node.rotation = rt.eulerAngles(0, 0, float(helper["rotation"]))
        else:
            raise RuntimeError("Unsupported read-only geometry helper.")
        owned.append(node)
        node.name = helper["label"]
        rt.setUserProp(node, "PlainEDAContext", document["id"])
        layer.addNode(node)
        rt.freeze(node)


def _document_record(identity=None):
    catalog = _scene_catalog()
    identity = identity or catalog["active"]
    record = next(
        (item for item in catalog["documents"] if json.loads(item["header"])["id"] == identity),
        None,
    )
    if record is None:
        raise RuntimeError("Choose an open PlainEDA geometry document.")
    return record


def source_path(document=None):
    return _document_record(document).get("source", "")


def reload_artwork(document=None):
    """Explicit reload discards this projection only and rebuilds committed source."""
    if rt.theHold.Holding():
        raise RuntimeError("Finish the current Max operation before reloading geometry.")
    record = _document_record(document)
    if not record.get("session"):
        raise RuntimeError("Save this new artwork source before reloading it.")
    raw = _core("artwork", "reload", record["session"], "--json")
    identity = json.loads(record["header"])["id"]
    # Parse and validate native-independent payload before changing scene membership.
    envelope = json.loads(raw)
    key = json.loads(record["header"]).get("key", identity)
    if envelope["source"]["id"] != key:
        raise RuntimeError("The canonical source identity changed; open it as a new document.")
    targets = []
    for node in list(rt.objects):
        payload = _record(node)
        if (payload and json.loads(json.loads(payload)["header"])["id"] == identity) or str(
            rt.getUserProp(node, "PlainEDAContext")
        ) == identity:
            targets.append(node)
    with _scene_edit("Reload PlainEDA geometry", lambda: None):
        for node in targets:
            rt.delete(node)
        catalog = _scene_catalog()
        catalog["documents"] = [
            item for item in catalog["documents"] if json.loads(item["header"])["id"] != identity
        ]
        catalog["active"] = None
        _store_catalog(catalog)
        return _open_projection(raw, record["source"])


def save_artwork(document=None):
    """Save explicitly to the engine-owned source, then refresh the optimistic baseline."""
    record = _document_record(document)
    if record.get("pending_save"):
        raise RuntimeError(
            f"Save acknowledgement is incomplete for {record['pending_save']}. "
            f"Previous active source: {record.get('source', '')}. "
            "Reopen the committed source before another Save."
        )
    if not record.get("session"):
        raise RuntimeError("Save this new artwork with Save as before using Save.")
    identity = json.loads(record["header"])["id"]
    request = _witness(document=identity)
    with tempfile.TemporaryDirectory(prefix="plaineda-max-") as temporary:
        witness = Path(temporary) / "witness.json"
        witness.write_text(json.dumps(request, allow_nan=False), encoding="utf-8")
        try:
            raw = _core(
                "artwork",
                "save",
                record["session"],
                "--witness",
                witness,
                "--json",
                "--baseline",
                record.get("baseline", ""),
            )
        except CoreRejection:
            raise
        except Exception as exc:
            _pending_save(request, Path(record["source"]))
            raise RuntimeError(
                f"Save did not acknowledge {record['source']}. Publication may have completed; "
                f"reopen this source before another Save. {exc}"
            ) from exc
    _acknowledge_saved(raw, request, Path(record["source"]))
    return Path(record["source"])


def _accept_saved(raw, request):
    envelope = json.loads(raw, parse_float=Decimal)
    by_handle = {int(node.handle): node for node in list(rt.objects)}
    bindings = {item["handle"]: item["entity"] for item in envelope["bindings"]}
    occurrences = {item["handle"]: item["occurrence"] for item in envelope["bindings"]}
    handles = {row["handle"] for row in request["nodes"]}
    if len(bindings) != len(request["nodes"]) or set(bindings) != handles:
        raise RuntimeError("Saved artwork did not acknowledge every submitted node.")
    if not handles <= by_handle.keys():
        raise RuntimeError("A saved artwork node is no longer present in the scene.")
    for row in request["nodes"]:
        entity = bindings[row["handle"]]
        node = by_handle[row["handle"]]
        payload = json.loads(_record(node))
        payload["source"] = _metadata_source(entity)
        if entity["geometry"]["type"] == "circle":
            payload["circle_reading"] = {
                "source": _exact_json(entity["geometry"]),
                "evaluated": row["current"],
                "occurrence": occurrences[row["handle"]],
            }
            payload["circle_handle"] = row["handle"]
        else:
            payload.pop("circle_reading", None)
        payload["width_witness"] = float(node.PlainEDAArtwork.semanticWidth)
        payload["parent"] = row["metadata"]["parent"]
        payload["parent_witness"] = str(node.PlainEDAArtwork.parentIdentity)
        serialized = json.dumps(payload, allow_nan=False)
        rt.custAttributes.get(node, _OWNER_DEFINITION, baseObject=False).record = serialized
        node.PlainEDAArtwork.projectionRecord = serialized
    refreshed = json.loads(raw)
    _scene_header(
        request["header"],
        context=dict(refreshed["context"], document=json.loads(request["header"])["id"]),
        session=refreshed["session"],
        source=refreshed["source_path"],
        baseline=refreshed["baseline_digest"],
        owner=refreshed.get("owner_path", ""),
    )


def _pending_save(request, path):
    catalog = _scene_catalog()
    identity = json.loads(request["header"])["id"]
    record = next(
        item for item in catalog["documents"] if json.loads(item["header"])["id"] == identity
    )
    record["pending_save"] = str(path)
    _store_catalog(catalog)


def _acknowledge_saved(raw, request, path):
    # Publication has completed. Keep the live document blocked if scene refresh fails.
    _pending_save(request, path)
    try:
        _accept_saved(raw, request)
    except Exception as exc:
        raise RuntimeError(
            f"Artwork committed to {path}; scene acknowledgement failed. "
            "Reopen this source before another Save."
        ) from exc
    catalog = _scene_catalog()
    identity = json.loads(request["header"])["id"]
    for item in catalog["documents"]:
        if json.loads(item["header"])["id"] == identity:
            item.pop("pending_save", None)
    _store_catalog(catalog)


def _exact_json(value):
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, dict):
        return "{" + ",".join(json.dumps(k) + ":" + _exact_json(v) for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ",".join(map(_exact_json, value)) + "]"
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _source_key(node):
    # Max names are visible and editable. Encoding punctuation cannot create
    # hidden identity: duplicate encoded names are rejected by the core.
    import re

    key = re.sub(r"[^A-Za-z0-9_.:-]", "-", str(node.name))
    return key if key and key[0].isalnum() else "shape-" + key


def _parent_handle(node, payload):
    current = str(node.PlainEDAArtwork.parentIdentity)
    if current == payload.get("parent_witness", ""):
        return payload.get("parent", 0)
    try:
        return int(current or "0")
    except ValueError as exc:
        raise RuntimeError(f"{node.name}: choose a parent shape from this drawing.") from exc


def _witness(nodes=None, document=None):
    _initialize()
    records, headers = [], set()
    selected = list(rt.objects) if nodes is None else list(nodes)
    if nodes is not None and not selected:
        raise RuntimeError("Select the artwork objects to export.")
    target = document
    if target is None and nodes is None:
        active = _scene_header()
        target = json.loads(active)["id"] if active is not None else None
    for node in selected:
        payload_text = _record(node)
        if payload_text is None:
            continue
        payload = json.loads(str(payload_text))
        if payload.get("schema") != "plaineda/max-node/2":
            raise RuntimeError(
                "This scene uses an older PlainEDA extension; reopen the TOML source."
            )
        if target is not None and json.loads(payload["header"])["id"] != target:
            if nodes is not None:
                raise RuntimeError("The selected objects belong to another artwork document.")
            continue
        headers.add(payload["header"])
        ca = node.PlainEDAArtwork
        if not 1 <= int(ca.kindIndex) <= len(KINDS):
            raise RuntimeError("Select a valid PlainEDA entity type.")
        source = json.loads(payload["source"], parse_float=Decimal)
        stroke_text = str(ca.segmentWidths) if rt.isProperty(ca, rt.name("segmentWidths")) else None
        strokes = (
            ([value.strip() for value in stroke_text.split(",")] if stroke_text else [])
            if stroke_text is not None
            else [str(value) for value in source.get("segment_widths", [])]
        )
        width = (
            str(source["width"])
            if float(ca.semanticWidth) == payload["width_witness"]
            else str(float(ca.semanticWidth))
        )
        try:
            current_geometry = _geometry(node, json.loads(payload["header"])["unit"])
        except (
            RuntimeError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            ArithmeticError,
        ) as exc:
            rt.select(node)
            raise RuntimeError(f"{node.name}: {exc}") from exc
        records.append(
            {
                "handle": int(node.handle),
                "key": _source_key(node),
                "properties": source["properties"],
                "current": current_geometry,
                "metadata": {
                    "kind": KINDS[int(ca.kindIndex) - 1],
                    "layer": str(ca.layerName),
                    "width": width,
                    "segment_widths": strokes,
                    "filled": bool(ca.fillShape),
                    "net": str(ca.netName),
                    "parent": _parent_handle(node, payload),
                },
            }
        )
        if (
            payload.get("circle_handle") == int(node.handle)
            and current_geometry["type"] == "circle"
            and "circle_reading" in payload
        ):
            records[-1]["circle_reading"] = payload["circle_reading"]
    if nodes is not None and not records:
        raise RuntimeError("The selection contains no PlainEDA artwork objects.")
    if not headers:
        if target is not None:
            record = _scene_catalog()
            headers.update(
                item["header"]
                for item in record["documents"]
                if json.loads(item["header"])["id"] == target
            )
        elif _scene_header() is not None:
            headers.add(_scene_header())
    if len(headers) != 1:
        raise RuntimeError("Export one managed artwork document at a time; select its objects.")
    return {"schema": "plaineda/max-witness/2", "header": headers.pop(), "nodes": records}


def check_artwork(nodes=None, document=None):
    """Validate actual geometry before an import is accepted into the scene."""
    with tempfile.TemporaryDirectory(prefix="plaineda-max-") as temporary:
        witness = Path(temporary) / "witness.json"
        request = _witness(nodes, document)
        witness.write_text(json.dumps(request, allow_nan=False), encoding="utf-8")
        identity = json.loads(request["header"])["id"]
        record = next(
            (
                item
                for item in _scene_catalog()["documents"]
                if json.loads(item["header"])["id"] == identity
            ),
            {},
        )
        if record.get("session"):
            return _core(
                "artwork",
                "validate",
                record["session"],
                "--witness",
                witness,
                "--json",
                "--baseline",
                record.get("baseline", ""),
            )
        return _core(
            "artwork", "reconcile", witness, "--check", "--json", *_role_arguments(request)
        )


def export_artwork(path, nodes=None, replace=False, document=None, bind_source=False):
    """Explicit Save as writes canonical TOML through the core."""
    if bind_source and nodes is not None:
        raise RuntimeError("Save as binds the complete document; export a selection separately.")
    request = _witness(nodes, document)
    with tempfile.TemporaryDirectory(prefix="plaineda-max-") as temporary:
        witness = Path(temporary) / "witness.json"
        witness.write_text(json.dumps(request, allow_nan=False), encoding="utf-8")
        arguments = ["artwork", "reconcile", str(witness), "--output", str(Path(path).resolve())]
        arguments.extend(_role_arguments(request))
        identity = json.loads(request["header"])["id"]
        record = _document_record(identity)
        if record.get("session"):
            arguments.extend(
                ["--session", record["session"], "--baseline", record.get("baseline", "")]
            )
        if replace:
            arguments.append("--replace")
        if bind_source:
            arguments.extend(["--bind", "--json"])
        try:
            raw = _core(*arguments)
        except CoreRejection:
            raise
        except Exception as exc:
            if bind_source:
                _pending_save(request, Path(path).resolve())
                raise RuntimeError(
                    f"Save As did not acknowledge {Path(path).resolve()}. "
                    "Publication may have completed; "
                    f"previous active source: {record.get('source', '')}. "
                    f"Reopen the intended source before another Save. {exc}"
                ) from exc
            raise
    if bind_source:
        _acknowledge_saved(raw, request, Path(path).resolve())
    return Path(path).resolve()


def _record(node):
    owner = rt.custAttributes.get(node, _OWNER_DEFINITION, baseObject=False)
    if owner is not None:
        return str(owner.record)
    if rt.isProperty(node.baseObject, rt.name("PlainEDAArtwork")):
        record = str(node.PlainEDAArtwork.projectionRecord)
        if record:
            if json.loads(record).get("node_local"):
                return None
            return record
    return None


def _document_context(identity):
    return next(
        (
            item.get("context")
            for item in _scene_catalog()["documents"]
            if json.loads(item["header"])["id"] == identity
        ),
        None,
    )


def _role_arguments(request):
    context = _document_context(json.loads(request["header"])["id"])
    if context is None or context["role"] == "ARTWORK":
        return []
    return ["--role", context["role"], "--master-name", context["name"]]


def metadata_choices(node):
    """Read names from one artwork context; IDs stay behind the UI choices."""
    row = _witness([node])
    header = row["header"]
    identity = json.loads(header)["id"]
    context = _document_context(identity)
    layers = (
        set(context["layers"])
        if context
        else {
            "PACKAGE GEOMETRY/SILKSCREEN_TOP",
            "PACKAGE GEOMETRY/ASSEMBLY_TOP",
            "PACKAGE GEOMETRY/PLACE_BOUND_TOP",
            "ETCH/TOP",
            "ETCH/BOTTOM",
        }
    )
    nets, parents = set(context["nets"] if context else ()), []
    for candidate in list(rt.objects):
        raw = _record(candidate)
        if raw and json.loads(raw)["header"] == header:
            ca = candidate.PlainEDAArtwork
            layers.add(str(ca.layerName))
            nets.add(str(ca.netName))
            if (
                candidate != node
                and 1 <= int(ca.kindIndex) <= len(KINDS)
                and KINDS[int(ca.kindIndex) - 1] in {"SHAPE", "RECTANGLE", "CIRCLE"}
            ):
                parents.append({"id": str(int(candidate.handle)), "label": str(candidate.name)})
    metadata = dict(row["nodes"][0]["metadata"])
    metadata["parent"] = str(metadata["parent"]) if metadata["parent"] else ""
    return {
        "document": identity,
        "unit": json.loads(header)["unit"],
        "metadata": metadata,
        "layers": sorted(layers),
        "nets": sorted(nets),
        "parents": parents,
        "kinds": context["kinds"] if context else KINDS,
        "role": context["role"] if context else "ARTWORK",
        "scope_layer": context.get("scope_layer", "") if context else "",
    }


def set_metadata(node, *, kind, layer, filled, net, parent, width=None, segment_widths=None):
    """Edit native fields together and validate the whole document before accept."""
    context = metadata_choices(node)
    if kind not in context["kinds"] or type(filled) is not bool:
        raise RuntimeError("Choose a valid artwork type and fill setting.")
    try:
        exact_width = Decimal(str(width)) if width is not None else None
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise RuntimeError("Width must be a finite nonnegative number.") from exc
    if exact_width is not None and (
        isinstance(width, bool)
        or not exact_width.is_finite()
        or exact_width < 0
        or not math.isfinite(float(exact_width))
    ):
        raise RuntimeError("Width must be a finite nonnegative number.")
    ca = node.PlainEDAArtwork
    original_record = _record(node)
    if original_record is None:
        raise RuntimeError("Reimport this artwork before editing semantic metadata.")
    previous = (
        ca.kindIndex,
        ca.layerName,
        ca.semanticWidth,
        ca.fillShape,
        ca.netName,
        ca.parentIdentity,
    )
    old_strokes = str(ca.segmentWidths) if rt.isProperty(ca, rt.name("segmentWidths")) else None
    if segment_widths is not None and old_strokes is None:
        raise RuntimeError("Reimport this artwork to edit segment widths in its current scene.")

    def rollback():
        (
            ca.kindIndex,
            ca.layerName,
            ca.semanticWidth,
            ca.fillShape,
            ca.netName,
            ca.parentIdentity,
        ) = previous
        if old_strokes is not None:
            ca.segmentWidths = old_strokes
        rt.custAttributes.get(node, _OWNER_DEFINITION, baseObject=False).record = original_record
        ca.projectionRecord = original_record

    with _scene_edit("Edit PlainEDA properties", rollback):
        ca.kindIndex, ca.layerName = KINDS.index(kind) + 1, layer
        ca.fillShape, ca.netName, ca.parentIdentity = filled, net, parent
        if exact_width is not None:
            ca.semanticWidth = float(exact_width)
            if old_strokes is not None:
                ca.segmentWidths = ""
        elif segment_widths is not None:
            ca.segmentWidths = str(segment_widths)
        if exact_width is not None:
            payload = json.loads(original_record)
            source = json.loads(payload["source"], parse_float=Decimal)
            source["width"] = exact_width
            payload["source"] = _exact_json(source)
            payload["width_witness"] = float(ca.semanticWidth)
            serialized = json.dumps(payload, ensure_ascii=False, allow_nan=False)
            rt.custAttributes.get(node, _OWNER_DEFINITION, baseObject=False).record = serialized
            ca.projectionRecord = serialized
        check_artwork(document=context["document"])


def adopt_selection(unit="mm", accuracy=4, layer=None, document=None):
    """Give ordinary Max artwork a semantic owner, with explicit source units."""
    definition = _initialize()
    selection = list(rt.selection)
    if not selection:
        raise RuntimeError("Select the shapes to add to your artwork.")
    headers = set()
    for node in selection:
        if rt.getUserProp(node, "PlainEDAContext") is not None:
            raise RuntimeError("Read-only context helpers cannot be adopted as artwork.")
        record = _record(node)
        if record:
            headers.add(json.loads(record)["header"])
    if len(headers) > 1:
        raise RuntimeError("Select a single artwork document before adding new shapes.")
    if document is not None and any(json.loads(value)["id"] != document for value in headers):
        raise RuntimeError("The selected shapes belong to another artwork document.")
    if document is not None:
        catalog = _scene_catalog()
        header = next(
            (
                item["header"]
                for item in catalog["documents"]
                if json.loads(item["header"])["id"] == document
            ),
            None,
        )
        if header is None:
            header = next(iter(headers), None)
        if header is None:
            raise RuntimeError("Choose an artwork document present in the scene.")
    else:
        header = next(iter(headers)) if headers else _scene_header()
    if header is None:
        header = _new_artwork_header(unit, accuracy, layer)
    unit = json.loads(header)["unit"]
    pending = []
    for node in selection:
        if _record(node):
            continue
        shared = None
        existing_attributes = rt.isProperty(node.baseObject, rt.name("PlainEDAArtwork"))
        if existing_attributes:
            shared = json.loads(str(node.PlainEDAArtwork.projectionRecord))
            if not shared.get("node_local"):
                raise RuntimeError(
                    "A shape has incomplete PlainEDA metadata; restore its owner first."
                )
            if json.loads(shared["header"]) != json.loads(header):
                raise RuntimeError(
                    "Shared instances must belong to one document; make a copy first."
                )
        geometry = _geometry(node, unit)
        if geometry["type"] == "circle":
            kind = "CIRCLE"
        elif len(geometry["segments"]) == 1 and geometry["segments"][0]["type"] == "arc":
            kind = "ARC"
        else:
            kind = (
                "RECTANGLE"
                if str(rt.classOf(node.baseObject)) == "Rectangle"
                and int(node.modifiers.count) == 0
                and geometry["closed"]
                else "SHAPE"
                if geometry["closed"]
                else "LINE"
            )
        context = _document_context(json.loads(header)["id"])
        master = context is not None and context["role"] in {"SHAPE", "FLASH"}
        if master and shared is None:
            kind = "RECTANGLE" if kind == "RECTANGLE" else "SHAPE"
        semantic_layer = (
            layer
            if layer is not None
            else ("ETCH/TOP" if master else "PACKAGE GEOMETRY/SILKSCREEN_TOP")
        )
        entity = {
            "id": "art:" + str(uuid4()),
            "kind": kind,
            "layer": semantic_layer,
            "geometry": geometry,
            "width": 0,
            "filled": kind == "SHAPE" or (master and kind == "RECTANGLE"),
            "net": "",
            "parent": "",
            "properties": {},
        }
        if shared is not None:
            ca = node.PlainEDAArtwork
            if not 1 <= int(ca.kindIndex) <= len(KINDS):
                raise RuntimeError("Select a valid PlainEDA entity type.")
            entity.update(
                kind=KINDS[int(ca.kindIndex) - 1],
                layer=str(ca.layerName),
                width=float(ca.semanticWidth),
                filled=bool(ca.fillShape),
                net=str(ca.netName),
                parent=str(ca.parentIdentity),
            )
        pending.append((node, entity, existing_attributes))
    restore_catalog = _catalog_rollback()

    def rollback():
        for node, _, existing_attributes in pending:
            rt.custAttributes.delete(node, _OWNER_DEFINITION, baseObject=False)
            if not existing_attributes:
                rt.custAttributes.delete(node.baseObject, definition)
        restore_catalog()

    with _scene_edit("Add PlainEDA shapes", rollback):
        for node, entity, _ in pending:
            _attach(node, entity, header, definition)
            # Authorship originates in a float host. The core owns quantization.
        if pending:
            check_artwork(document=json.loads(header)["id"])
        _scene_header(header)
    return [node for node, _, _ in pending]


def _new_artwork_header(unit, accuracy, layer=None):
    """Use the declared layer as the document key; never invent one."""
    if not isinstance(layer, str) or not layer:
        raise RuntimeError("Choose an artwork layer before adopting shapes.")
    return json.dumps(
        {"id": layer, "unit": unit, "accuracy": accuracy},
        ensure_ascii=False,
        allow_nan=False,
    )
