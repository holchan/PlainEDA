"""Prove layer ownership with changed-parent witnesses from a disposable copy."""

from decimal import Decimal
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.allegro.observation import Fields, NativeValue, Observation
from plaineda.native.allegro.shape_overrides import FIELDS, PREFIX
from plaineda.native.allegro.skill import Symbol, literal

GROUPS = ("cdn_outer", "cdn_inner_plane", "cdn_inner_signal")
KEYS = (*(row[2] for row in FIELDS), "xHatchFillPartial")
INVENTORY = "dynamic_shape_ownership"
KINDS = {native: kind for _, kind, native in FIELDS} | {"xHatchFillPartial": "text"}


def _invalid(message: str) -> PlainEDAError:
    return PlainEDAError("NATIVE_SHAPE_INHERITANCE_UNCLASSIFIED", message)


def _validate_value(key: str, value: NativeValue) -> None:
    """Native nil is false; integers cannot impersonate booleans in witnesses."""
    kind = KINDS[key]

    def numeric(item: NativeValue) -> bool:
        return type(item) is int or isinstance(item, Decimal) and item.is_finite()

    if (
        kind in {"bool", "clearance"}
        and (value is True or value is None)
        or kind == "int"
        and type(value) is int
        or kind in {"number", "angle"}
        and numeric(value)
        or kind == "text"
        and isinstance(value, str)
        or kind == "point"
        and isinstance(value, tuple)
        and len(value) == 2
        and all(numeric(item) for item in value)
    ):
        return
    raise _invalid("Invalid native ownership value type for " + key + ".")


def _groups(observed: Observation, names: tuple[str, ...]) -> dict[str, str]:
    rows = dict(observed.inventory).get("xsection")
    if not isinstance(rows, tuple):
        raise _invalid("Ownership needs the independently observed physical stackup.")
    layers: list[tuple[str, str]] = []
    for row in rows:
        fields = Fields.from_native(row)
        conductor, kind = fields.get("conductor"), fields.get("layerType")
        if conductor is True:
            name = fields.get("name")
            if not isinstance(name, str) or kind not in {"CONDUCTOR", "PLANE"}:
                raise _invalid("Unknown physical conductor ownership.")
            assert isinstance(kind, str)
            layers.append((name, kind))
        elif conductor is not None or kind in {"CONDUCTOR", "PLANE"}:
            raise _invalid("Conductor classification differs from its physical layer kind.")
    if not layers or len({name for name, _ in layers}) != len(layers):
        raise _invalid("Missing or duplicated physical conductors.")
    if set(names) != {name for name, _ in layers}:
        raise _invalid("Ownership census differs from the physical conductors.")
    return {
        name: "cdn_outer"
        if index in {0, len(layers) - 1}
        else "cdn_inner_plane"
        if kind == "PLANE"
        else "cdn_inner_signal"
        for index, (name, kind) in enumerate(layers)
    }


def local_fields(observed: Observation, names: tuple[str, ...]) -> dict[str, frozenset[str]]:
    """Recompute every verdict from original records and actual native witnesses."""
    expected_groups = _groups(observed, names)
    raw = dict(observed.inventory).get(INVENTORY)
    if not isinstance(raw, tuple) or len(raw) != len(names):
        raise _invalid("Missing or incomplete layer ownership evidence.")
    records = dict(observed.parameters)
    result: dict[str, frozenset[str]] = {}
    for row in raw:
        if (
            not isinstance(row, tuple)
            or len(row) != 3
            or not isinstance(row[0], str)
            or row[0] not in expected_groups
            or row[0] in result
            or row[1] != expected_groups[row[0]]
            or not isinstance(row[2], tuple)
        ):
            raise _invalid("Invalid or duplicated layer ownership context.")
        name = row[0]
        parent = dict(records[PREFIX + expected_groups[name]].entries)
        child = dict(records[PREFIX + name].entries)
        for values in (parent, child):
            for key in KEYS:
                if key in values:
                    _validate_value(key, values[key])
        seen: set[str] = set()
        local: set[str] = set()
        for field in row[2]:
            if (
                not isinstance(field, tuple)
                or len(field) != 3
                or not isinstance(field[0], str)
                or field[0] not in KEYS
                or field[0] in seen
                or field[1] not in {"ABSENT", "LOCAL", "INHERITED"}
                or field[2] is not None
                and not isinstance(field[2], tuple)
            ):
                raise _invalid("Unclassified native ownership field or witness.")
            key, claimed, witnesses = field
            assert isinstance(key, str)
            seen.add(key)
            direct = key not in child or key not in parent or child[key] != parent[key]
            if direct and witnesses is not None:
                raise _invalid("Direct ownership classifications cannot carry marker witnesses.")
            if key not in child:
                verdict = "ABSENT"
                if key in parent:
                    raise _invalid("An inherited group field is missing from its layer record.")
            elif key not in parent or child[key] != parent[key]:
                verdict = "LOCAL"
            else:
                if not isinstance(witnesses, tuple) or not witnesses:
                    raise _invalid("Equal parent/layer values require changed-parent witnesses.")
                verdicts: set[str] = set()
                for witness in witnesses:
                    if not isinstance(witness, tuple) or len(witness) != 3:
                        raise _invalid("Invalid native marker witness.")
                    for value in witness:
                        _validate_value(key, value)
                    if witness[0] == parent[key] or witness[1] != witness[0]:
                        raise _invalid("A marker did not independently change the native parent.")
                    verdicts.add(
                        "LOCAL"
                        if witness[2] == child[key]
                        else "INHERITED"
                        if witness[2] == witness[0]
                        else "AMBIGUOUS"
                    )
                if len(verdicts) != 1 or "AMBIGUOUS" in verdicts:
                    raise _invalid("Native ownership witnesses are ambiguous or contradictory.")
                verdict = next(iter(verdicts))
            if claimed != verdict:
                raise _invalid("Claimed ownership differs from independent witness evaluation.")
            if verdict == "LOCAL":
                local.add(key)
        if seen != set(KEYS):
            raise _invalid("Layer ownership evidence omits a characterized field.")
        result[name] = frozenset(local)
    return result


def _ordered() -> tuple[str, ...]:
    return tuple(
        sorted(
            KEYS,
            key=lambda key: (
                0
                if key.endswith("ThermalType")
                else 1
                if key.endswith("MaxTherms")
                else 2
                if key.endswith("MinTherms")
                else 3
                if key.startswith("xHatchLineWidth")
                else 4
                if key == "xHatchBorderWidth"
                else 5,
                key,
            ),
        )
    )


def program() -> str:
    """Generate only native consultation code; it receives no desired source state."""
    kinds = {native: kind for _, kind, native in FIELDS}
    lengths = tuple(native for _, kind, native in FIELDS if kind == "number")
    markers: list[str] = []
    for key in KEYS:
        if key == "acuteAngleTrim":
            values = '(list "Round" "Full Round")'
        elif key == "xHatchFillPartial":
            values = '(list "Off" "Low")'
        elif key.endswith("ThermalType"):
            values = '(list "None" "Full contact")'
        elif key.endswith("MinTherms"):
            values = "(list 1 2)"
        elif key.endswith("MaxTherms"):
            values = "(list 6 8)"
        elif key.startswith("xHatchLineAngle"):
            values = "(list 33.333 77.777)"
        elif key == "xHatchOrigin":
            values = "(list (list (45.0 * q) (-67.0 * q)) (list (56.0 * q) (-78.0 * q)))"
        elif key == "xHatchBorderWidth":
            values = (
                "(list (working->xHatchBorderWidth + (3.0 * q)) "
                "(working->xHatchBorderWidth + (7.0 * q)))"
            )
        elif key in lengths:
            values = "(list (34.0 * q) (45.0 * q))"
        elif kinds.get(key) in {"bool", "clearance"}:
            values = "(list t nil)"
        else:
            raise RuntimeError("No ownership marker for " + key)
        markers.append(f"((eq field '{key}) {values})")
    configuration = "(setq pedaShapeFields " + literal(tuple(Symbol(key) for key in KEYS)) + ")\n"
    configuration += "(defun pedaShapeMarkers (field working q) (cond\n" + "\n".join(markers)
    configuration += '\n(t (error "SHAPE_DIAGNOSTIC_FIELD_UNCLASSIFIED"))))\n'
    prepare = ["(defun pedaShapePrepareMarker (p field marker q)"]
    for prefix in ("pin", "smd", "via"):
        prepare.extend(
            [
                f"(when (member field '({prefix}MinTherms {prefix}MaxTherms {prefix}ThermalType))",
                f" p->{prefix}MinTherms = 1",
                f' p->{prefix}ThermalType = "8 way connect"',
                f" p->{prefix}MaxTherms = 8)",
            ]
        )
    prepare.extend(
        [
            "(when (member field '(xHatchLineWidth1 xHatchLineWidth2))",
            " p->xHatchBorderWidth = (max p->xHatchBorderWidth marker) + q)",
            ")",
        ]
    )
    configuration += "\n".join(prepare) + "\n"
    configuration += (
        "(defun pedaShapeGridNumber (value) (atof (sprintf nil "
        '(strcat "%." (sprintf nil "%d" (axlGetParam "paramDesign")->accuracy) "f") value)))\n'
        "(defun pedaShapeGridMarker (field marker) (cond\n"
        "((member field "
        + literal(tuple(Symbol(key) for key in lengths))
        + ") (pedaShapeGridNumber marker))\n"
        "((eq field 'xHatchOrigin) (foreach mapcar value marker (pedaShapeGridNumber value)))\n"
        "(t marker)))\n"
    )
    configuration += (
        "(defun pedaShapeSetMarker (p field marker) (cond\n"
        + "\n".join(f"((eq field '{key}) p->{key} = marker)" for key in KEYS)
        + '\n(t (error "SHAPE_DIAGNOSTIC_FIELD_UNCLASSIFIED"))))\n'
    )
    materialize = "\n".join(
        f"pedaShapeWorking->{key} = (if (member '{key} authored->?) authored->{key} global->{key})"
        for key in _ordered()
    )
    reset = "\n".join(
        f"pedaShapeWorking->{prefix}MinTherms = 1\n"
        f'pedaShapeWorking->{prefix}ThermalType = "8 way connect"\n'
        f"pedaShapeWorking->{prefix}MaxTherms = 8"
        for prefix in ("pin", "smd", "via")
    )
    restore = (
        reset
        + "\n"
        + "\n".join(
            f"(when (member '{key} working->?) pedaShapeWorking->{key} = working->{key})"
            for key in _ordered()
        )
    )
    resource = (Path(__file__).parent / "resources/shape_ownership.il").read_text(encoding="utf-8")
    for placeholder, replacement in (
        ("PLAINEDA_SHAPE_MATERIALIZE", materialize),
        ("PLAINEDA_SHAPE_RESTORE", restore),
    ):
        if resource.count(placeholder) != 1:
            raise RuntimeError("Invalid native ownership template.")
        resource = resource.replace(placeholder, replacement)
    return configuration + resource
