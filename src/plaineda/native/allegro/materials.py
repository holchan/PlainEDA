"""Strict semantic material decoder for the characterized CMF library format."""

import re
import xml.etree.ElementTree as ET
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import load
from plaineda.core.values import decimal_text, number
from plaineda.footprint.materials import Library, Material, Model
from plaineda.native.allegro.observation import Observation
from plaineda.native.allegro.skill import string

# Parent path defines the engineering model. Coefficient rows remain explicit
# numeric source values, including disabled models and stored zero coefficients.
MODELS = {
    "Dielectric/Model": ("dielectric", 3),
    "Metal/Model": ("metal", 2),
    "Thermal/Model": ("thermal", 6),
    "Structural/Elasticity": ("elasticity", 3),
    "Structural/CTE": ("cte", 2),
    "Structural/Viscoplastic/Anand": ("anand", 9),
    "Structural/Viscoplastic/ModifiedAnand": ("modified_anand", 14),
    "Structural/Fatigue/Darveaux": ("darveaux", 7),
    "Structural/Fatigue/Solomon": ("solomon", 2),
    "Structural/Failure/Tension": ("tension", 1),
    "Structural/Failure/Compression": ("compression", 1),
    "Structural/Failure/MaxPressure": ("max_pressure", 1),
    "Structural/Failure/EffectiveStrain": ("effective_strain", 1),
    "Structural/Failure/MaxStrain": ("max_strain", 1),
}
GROUPS = {
    "Flags",
    "Dielectric",
    "Metal",
    "Thermal",
    "Structural",
    "Structural/Viscoplastic",
    "Structural/Fatigue",
    "Structural/Failure",
}


def write(library: Library) -> bytes:
    """Encode complete typed tables, never preserve an unexamined native XML node."""
    if library.removed:
        raise PlainEDAError(
            "INVALID_MATERIAL_BASELINE", "Resolve tombstones before native encoding."
        )
    root = ET.Element("Cadence_Material_Lib", {"Version": "1.050"})
    paths = {kind: path for path, (kind, _) in MODELS.items()}
    for material in library.materials:
        attributes = {"name": material.name}
        if material.thickness is not None:
            attributes["DefaultThickness"] = (
                decimal_text(material.thickness) + material.thickness_unit.upper()
            )
        owner = ET.SubElement(root, "Material", attributes)
        if material.flags:
            flags = ET.SubElement(owner, "Flags")
            for flag in material.flags:
                ET.SubElement(flags, "v").text = flag
        groups: dict[str, ET.Element] = {"": owner}
        for model in material.models:
            parts = paths[model.kind].split("/")
            prefix = ""
            parent = owner
            for part in parts[:-1]:
                prefix = prefix + "/" + part
                if prefix not in groups:
                    groups[prefix] = ET.SubElement(parent, part)
                parent = groups[prefix]
            attributes: dict[str, str] = {}
            if model.enabled is not None:
                attributes["Enable"] = "true" if model.enabled else "false"
            if model.reference_temperature is not None:
                attributes["RefTemperature"] = decimal_text(model.reference_temperature)
            element = ET.SubElement(parent, parts[-1], attributes)
            element.text = "\n".join(
                " ".join(decimal_text(value) for value in row) for row in model.rows
            )
    ET.indent(root, space="  ")
    result = ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"
    if read(result) != library:
        raise PlainEDAError("MATERIAL_CODEC_MISMATCH", "Material encoding changed typed state.")
    return result


@lru_cache(maxsize=1)
def defaults(profile: str = "25.1-2025-s010") -> Library:
    if profile != "25.1-2025-s010":
        raise PlainEDAError(
            "NATIVE_MATERIAL_PROFILE_UNAVAILABLE", "Unknown material default profile."
        )
    return Library.read(load(Path(__file__).parent / "profiles/materials-25.1-s010.toml"))


def observe(observed: Observation) -> Library:
    payload = dict(observed.inventory).get("material_library")
    if payload is None:
        return Library()
    if not isinstance(payload, str):
        raise PlainEDAError(
            "NATIVE_MATERIAL_UNCLASSIFIED", "Material XML must have valid UTF-8 text."
        )
    return read(payload.encode("utf-8")).delta(defaults())


def plan(state: Library) -> tuple[str, ...]:
    if not state.materials and not state.removed:
        return ()
    payload = write(state.apply(defaults())).decode("utf-8")
    result = ['(setq pedaMaterialPort (outfile "source-materials.xml"))']
    result.extend(
        f'(fprintf pedaMaterialPort "%s" {string(payload[index : index + 16000])})'
        for index in range(0, len(payload), 16000)
    )
    result.extend(
        (
            "(close pedaMaterialPort)",
            '(setq pedaMaterialAttachment (axlGetAttachment "CMFDBAttachment"))',
            '(unless pedaMaterialAttachment (error "MATERIAL_DEFAULT_MISSING"))',
            "pedaMaterialAttachment->dataFormat = 'file",
            'pedaMaterialAttachment->data = "source-materials.xml"',
            '(unless (axlSetAttachment pedaMaterialAttachment) (error "MATERIAL_WRITE_FAILED"))',
        )
    )
    return tuple(result)


def verify(state: Library, observed: Observation) -> None:
    if observe(observed) != state:
        raise PlainEDAError("NATIVE_MATERIAL_MISMATCH", "Reopened authored material tables differ.")


def read(payload: bytes) -> Library:
    if (
        len(payload) > 8_000_000
        or b"<!DOCTYPE" in payload.upper()
        or b"<!ENTITY" in payload.upper()
    ):
        raise PlainEDAError("INVALID_MATERIAL_LIBRARY", "Unsafe or oversized material XML.")
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise PlainEDAError("INVALID_MATERIAL_LIBRARY", "Invalid material XML.") from exc
    if (
        root.tag != "Cadence_Material_Lib"
        or root.attrib != {"Version": "1.050"}
        or (root.text or "").strip()
    ):
        raise PlainEDAError("NATIVE_MATERIAL_UNCLASSIFIED", "Unknown material library format.")
    if len(tuple(root.iter())) > 8192:
        raise PlainEDAError("INVALID_MATERIAL_LIBRARY", "Material element budget exceeded.")
    result: list[Material] = []
    names: set[str] = set()
    for material in root:
        name = material.get("name", "")
        if (
            material.tag != "Material"
            or not name
            or name.casefold() in names
            or not set(material.attrib) <= {"name", "DefaultThickness"}
        ):
            raise PlainEDAError("NATIVE_MATERIAL_UNCLASSIFIED", "Unknown or duplicate material.")
        if (material.text or "").strip() or (material.tail or "").strip():
            raise PlainEDAError("NATIVE_MATERIAL_UNCLASSIFIED", "Unclassified material text.")
        names.add(name.casefold())
        thickness: Decimal | None = None
        unit = ""
        if raw := material.get("DefaultThickness"):
            match = re.fullmatch(
                r"([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?)\s*(MIL|MM|IN|UM)", raw
            )
            if not match:
                raise PlainEDAError("NATIVE_MATERIAL_UNCLASSIFIED", "Unknown default thickness.")
            thickness, unit = number(match[1]), match[2].lower()
        flags: list[str] = []
        models: list[Model] = []
        paths: set[str] = set()

        def visit(
            element: ET.Element,
            path: str,
            paths: set[str],
            flags: list[str],
            models: list[Model],
            material_name: str = name,
        ) -> None:
            if path in paths:
                raise PlainEDAError(
                    "NATIVE_MATERIAL_UNCLASSIFIED", "Duplicate material model.", path
                )
            paths.add(path)
            if (element.tail or "").strip():
                raise PlainEDAError(
                    "NATIVE_MATERIAL_UNCLASSIFIED", "Unclassified trailing text.", path
                )
            if path in GROUPS:
                if element.attrib or (element.text or "").strip():
                    raise PlainEDAError(
                        "NATIVE_MATERIAL_UNCLASSIFIED", "Unknown model group fields.", path
                    )
                for child in element:
                    visit(child, path + "/" + child.tag, paths, flags, models)
                return
            if path == "Flags/v":
                if element.attrib or len(element) or not element.text or element.text != "Used":
                    raise PlainEDAError("NATIVE_MATERIAL_UNCLASSIFIED", "Unknown material flag.")
                flags.append(element.text)
                return
            definition = MODELS.get(path)
            if definition is None or len(element):
                raise PlainEDAError("NATIVE_MATERIAL_UNCLASSIFIED", "Unknown material model.", path)
            kind, columns = definition
            expected: set[str] = (
                {"RefTemperature"}
                if kind == "cte"
                else {"Enable"}
                if kind
                in {
                    "anand",
                    "modified_anand",
                    "darveaux",
                    "solomon",
                    "tension",
                    "compression",
                    "max_pressure",
                    "effective_strain",
                    "max_strain",
                }
                else set()
            )
            if set(element.attrib) != expected:
                raise PlainEDAError(
                    "NATIVE_MATERIAL_UNCLASSIFIED", "Unknown model attributes.", path
                )
            enabled = None
            if "Enable" in expected:
                raw_enabled = element.get("Enable")
                if raw_enabled not in {"true", "false"}:
                    raise PlainEDAError(
                        "NATIVE_MATERIAL_UNCLASSIFIED", "Invalid model enable flag."
                    )
                enabled = raw_enabled == "true"
            rows = tuple(
                tuple(number(token) for token in row.split())
                for row in (element.text or "").splitlines()
                if row.strip()
            )
            if not rows or any(len(row) != columns for row in rows):
                raise PlainEDAError(
                    "NATIVE_MATERIAL_UNCLASSIFIED", "Model row shape differs.", path
                )
            reference = (
                number(element.attrib["RefTemperature"]) if "RefTemperature" in expected else None
            )
            try:
                decoded = Model(kind, rows, enabled, reference)
            except PlainEDAError as exc:
                diagnostic = exc.diagnostic
                raise PlainEDAError(
                    diagnostic.code,
                    diagnostic.message,
                    f"material[name={material_name}].model[type={kind}]",
                    diagnostic.remedy,
                    diagnostic.report_path,
                ) from exc
            models.append(decoded)

        for child in material:
            visit(child, child.tag, paths, flags, models)
        result.append(
            Material(
                name,
                tuple(flags),
                tuple(sorted(models, key=lambda item: item.kind)),
                thickness,
                unit,
            )
        )
    return Library(tuple(sorted(result, key=lambda item: item.name.casefold())))
