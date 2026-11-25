"""Typed staging for explicit NULL pads and legacy zero drills; no native seed."""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from xml.etree.ElementTree import Element, SubElement, tostring

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.values import Units, decimal_text
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import PadContext, Padstack, PlainFigure, pad_slots
from plaineda.footprint.drilling import Manufacturing, Tolerance
from plaineda.native.allegro.assets import Resource
from plaineda.native.allegro.names import NativeName
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.session import session

CATEGORIES = ("REGULAR", "ANTIPAD", "THERMAL")
XML_UNITS = {"mm": "mm", "mil": "mils", "in": "inch", "um": "um"}
ZERO = Point(Decimal(0), Decimal(0))
XML_MASKS = {
    "SOLDERMASK_TOP": "TOP_SOLDER_MASK_PAD",
    "SOLDERMASK_BOTTOM": "BOTTOM_SOLDER_MASK_PAD",
    "PASTEMASK_TOP": "TOP_PASTE_MASK_PAD",
    "PASTEMASK_BOTTOM": "BOTTOM_PASTE_MASK_PAD",
}


def no_hole_bbvia(recipe: Padstack) -> bool:
    return recipe.usage == "BBVIA" and recipe.drill.kind == "NONE"


def zero_drill(recipe: Padstack) -> bool:
    return recipe.drill.kind == "CIRCLE_DRILL" and recipe.drill.width == 0


def required(recipe: Padstack, context: PadContext) -> bool:
    """An absent slot must not replace an explicit suppression of its default."""
    if zero_drill(recipe) or no_hole_bbvia(recipe):
        return True
    for pad in recipe.pads:
        if pad.shape != "NULL":
            continue
        inherited = pad_slots(
            replace(recipe, pads=tuple(item for item in recipe.pads if item is not pad)), context
        )
        if any(
            selector == pad.selector.upper() and category == pad.category and value is not None
            for selector, category, value in inherited
        ):
            return True
    return False


def validate(recipe: Padstack, units: Units, context: PadContext) -> None:
    """Restrict this route to the complete, independently characterized recipe."""

    def refuse(message: str) -> None:
        raise PlainEDAError("NATIVE_CAPABILITY_UNAVAILABLE", message, recipe.id.value)

    NativeName(recipe.name)
    Padstack.read(recipe.document())
    pad_slots(recipe, context)
    if no_hole_bbvia(recipe):
        if not context.conductors:
            refuse("A no-hole BBVIA requires a declared conductor context.")
        regular = [pad for pad in recipe.pads if pad.category == "REGULAR"]
        if (
            len(regular) != 1
            or regular[0].selector.upper()
            not in {context.conductors[0].upper(), context.conductors[-1].upper()}
            or recipe.fixed
            or recipe.span_locked
            or recipe.plural_via
            or recipe.drill.offset != ZERO
            or recipe.drill.width
            or recipe.drill.height
            or replace(recipe.drill.manufacturing, tolerance=Tolerance()) != Manufacturing()
        ):
            refuse("This no-hole BBVIA route requires one outer regular pad and default controls.")
        side = "TOP" if regular[0].selector.upper() == context.conductors[0].upper() else "BOTTOM"
        for pad in recipe.pads:
            if (
                pad is not regular[0]
                and pad.selector.upper() not in {f"SOLDERMASK_{side}", f"PASTEMASK_{side}"}
                or pad.shape != "CIRCLE"
                or pad is regular[0]
                and pad.offset != ZERO
                or not isinstance(pad.detail, PlainFigure)
            ):
                refuse(
                    "No-hole BBVIA requires a centered circle and same-side circular masks."
                )
            if any(
                Fraction(value) % Fraction(units.quantum) != 0
                for value in (pad.width, pad.height, pad.offset.x, pad.offset.y)
            ):
                raise PlainEDAError("OFF_NATIVE_GRID", "A pad amount is outside its native grid.")
        return
    if recipe.usage != "THROUGH_PIN" or recipe.drill.kind != "CIRCLE_DRILL":
        refuse("Internal NULL-pad staging requires a circular through-pin recipe.")
    if recipe.drill.plating != "PLATED" or recipe.drill.offset != ZERO:
        refuse("This internal NULL-pad route requires a plated, centered drill.")
    if recipe.fixed or recipe.span_locked or recipe.plural_via:
        refuse("Internal NULL-pad staging with these padstack flags needs characterization.")
    manufacturing = recipe.drill.manufacturing
    if replace(manufacturing, symbol=None) != Manufacturing():
        refuse("These manufacturing controls need an internal NULL-pad staging route.")
    symbol = manufacturing.symbol
    if (
        symbol is not None
        and symbol.shape != "CIRCLE"
        and not (
            zero_drill(recipe)
            and symbol.shape == "NULL"
            and symbol.width == symbol.height == 0
            and not symbol.characters
        )
    ):
        refuse("This drill symbol needs an internal NULL-pad staging route.")
    if zero_drill(recipe):
        conductors = {layer.upper() for layer in context.conductors}
        if not recipe.pads or any(
            pad.selector.upper() not in conductors
            or pad.category != "REGULAR"
            or pad.shape != "CIRCLE"
            or pad.offset != ZERO
            or not isinstance(pad.detail, PlainFigure)
            for pad in recipe.pads
        ):
            refuse("This zero-drill route requires centered circular regular conductor pads.")
        if any(
            Fraction(value) % Fraction(units.quantum) != 0
            for pad in recipe.pads
            for value in (pad.width, pad.height)
        ):
            raise PlainEDAError("OFF_NATIVE_GRID", "A pad amount is outside its native grid.")
        return
    authored = {(pad.selector.upper(), pad.category): pad for pad in recipe.pads}
    top, bottom = (context.conductors[index].upper() for index in (0, -1))
    internal = {name.upper() for name in context.conductors[1:-1]}
    for layer in (top, bottom, "DEFAULT_INTERNAL"):
        if any(
            (layer, category) not in authored or authored[layer, category].shape != "CIRCLE"
            for category in CATEGORIES
        ):
            refuse("This NULL-pad route needs circular regular, antipad and thermal defaults.")
    if {key[0] for key in authored} - {top, bottom, "DEFAULT_INTERNAL", *internal}:
        refuse("This NULL-pad route needs declared internal conductor layers.")
    for pad in recipe.pads:
        if (
            pad.category not in CATEGORIES
            or pad.offset != ZERO
            or not isinstance(pad.detail, PlainFigure)
            or pad.shape not in {"CIRCLE", "NULL"}
        ):
            refuse("This internal NULL-pad route supports centered circular figures and NULL pads.")
    dimensions = [
        recipe.drill.width,
        recipe.drill.height,
        *(dimension for pad in recipe.pads for dimension in (pad.width, pad.height)),
    ]
    if symbol is not None:
        dimensions.extend((symbol.width, symbol.height))
    if any(Fraction(value) % Fraction(units.quantum) != 0 for value in dimensions):
        raise PlainEDAError(
            "OFF_NATIVE_GRID", "A padstack amount is outside its native grid.", recipe.id.value
        )


def selected(
    recipes: tuple[Padstack, ...],
    units: Units,
    context: PadContext,
) -> tuple[Padstack, ...]:
    result = tuple(recipe for recipe in recipes if required(recipe, context))
    for recipe in result:
        validate(recipe, units, context)
    return result


def document(recipes: tuple[Padstack, ...], units: Units, context: PadContext) -> bytes:
    """Serialize only shared typed values. XML is a disposable native input."""
    root = Element("padstacks")

    def field(owner: Element, name: str, value: str | int) -> None:
        SubElement(owner, name).text = str(value)

    for recipe in recipes:
        validate(recipe, units, context)
        item = SubElement(root, "padstack", {"version": "1.0"})
        for name, value in (
            ("padstackname", recipe.name),
            ("padstackusage", "BBVIA" if no_hole_bbvia(recipe) else "THRU_PIN"),
            ("units", XML_UNITS[units.name]),
            ("accuracy", units.accuracy),
        ):
            field(item, name, value)
        info = SubElement(item, "drillinfo")
        hole = SubElement(info, "slothole")
        for name, value in (
            ("holetype", "NONE" if no_hole_bbvia(recipe) else "CIRCLE"),
            ("plating", "Y"),
            ("width", decimal_text(recipe.drill.width)),
            ("height", decimal_text(recipe.drill.height)),
            ("offset", "(0;0)"),
        ):
            field(hole, name, value)
        symbol = recipe.drill.manufacturing.symbol
        if symbol is not None:
            native = SubElement(info, "drillsymbol")
            for name, value in (
                ("figure", "NONE" if symbol.shape == "NULL" else symbol.shape),
                ("characters", symbol.characters),
                ("width", decimal_text(symbol.width)),
                ("height", decimal_text(symbol.height)),
            ):
                field(native, name, value)
        ends = {
            context.conductors[0].upper(): "BEGIN_LAYER",
            context.conductors[-1].upper(): "END_LAYER",
        }
        # XML creates NULL companions for an incomplete layer record. Compile
        # the effective inherited companions without adding authored source
        # entries; independent readback removes redundant default equivalents.
        compiled = list(recipe.pads)
        authored = {(pad.selector.upper(), pad.category) for pad in recipe.pads}
        internal = {layer.upper() for layer in context.conductors[1:-1]}
        explicit_layers = {layer for layer, _category in authored} & internal
        for layer, category, effective in pad_slots(recipe, context):
            if (
                layer in explicit_layers
                and category in CATEGORIES
                and (layer, category) not in authored
                and effective is not None
            ):
                compiled.append(replace(effective, selector=layer))
        if zero_drill(recipe):
            # Pad Editor derives the zero-hole span from ordered layer records.
            # Canonical pad order is textual; compile the physical stackup order.
            order = {name.upper(): index for index, name in enumerate(context.conductors)}
            compiled.sort(key=lambda pad: (order[pad.selector.upper()], pad.category))
        for source in compiled:
            pad = SubElement(item, "pad")
            for name, value in (
                (
                    "type",
                    "REGULAR_PAD"
                    if source.selector.upper() in XML_MASKS
                    else source.category + "_PAD",
                ),
                (
                    "layer",
                    XML_MASKS.get(
                        source.selector.upper(), ends.get(source.selector.upper(), source.selector)
                    ),
                ),
                ("figure", "NONE" if source.shape == "NULL" else source.shape),
                ("width", decimal_text(source.width)),
                ("height", decimal_text(source.height)),
                ("offset", f"({decimal_text(source.offset.x)};{decimal_text(source.offset.y)})"),
            ):
                field(pad, name, value)
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + tostring(root, encoding="utf-8") + b"\n"


def materialize(
    directory: Path,
    recipes: tuple[Padstack, ...],
    units: Units,
    context: PadContext,
    runtime: Runtime,
) -> tuple[Resource, ...]:
    if not recipes:
        return ()
    payload = document(recipes, units, context)
    executable = runtime.root / "tools/bin/padstack_editor.exe"
    if not executable.is_file():
        raise PlainEDAError(
            "PADSTACK_EDITOR_NOT_FOUND", "The selected installation lacks Pad Editor."
        )
    executable_digest = hashlib.sha256(executable.read_bytes()).hexdigest()
    expected = {(recipe.name + ".pad").casefold() for recipe in recipes}
    if len(expected) != len(recipes):
        raise PlainEDAError("NATIVE_RESOURCE_COLLISION", "Padstack staging names are ambiguous.")
    directory.mkdir(parents=True, exist_ok=False)
    with (
        session(runtime.root, runtime.timeout, runtime.lease),
        tempfile.TemporaryDirectory(prefix="plaineda-padxml-", ignore_cleanup_errors=True) as temp,
    ):
        native = Path(temp) / "run"
        native.mkdir()
        environment = runtime.environment(native)
        # The vendor's local env includes the installation's global env.
        # The automation flag suppresses a pre-save dialog, retaining log warnings.
        (native / "home/pcbenv/env").write_text(
            "source $ALLEGRO_INSTALL_DIR/text/env\nset padstack_nowarning_display\n",
            encoding="utf-8",
        )
        (native / "input.pxml").write_bytes(payload)
        result: int | None = None
        try:
            with (
                (native / "stdout.log").open("wb") as stdout,
                (native / "stderr.log").open("wb") as stderr,
            ):
                process = subprocess.Popen(
                    [str(executable), "-x", "input.pxml"],
                    cwd=native,
                    env=environment,
                    stdout=stdout,
                    stderr=stderr,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                )
                try:
                    result = runtime.wait(process)
                except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
                    if os.name == "nt":
                        subprocess.run(
                            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                            capture_output=True,
                            timeout=15,
                            check=False,
                        )
                    else:
                        process.kill()
                    process.wait(timeout=15)
                    if isinstance(exc, KeyboardInterrupt):
                        raise
                    raise PlainEDAError(
                        "NATIVE_TIMEOUT", "Pad Editor exceeded its time limit.", str(directory)
                    ) from exc
        finally:
            shutil.copytree(native, directory, dirs_exist_ok=True)
    logs = tuple(path for path in directory.glob("*.log") if path.is_file())
    errors: list[str] = []
    warnings: list[str] = []
    for path in logs:
        if path.stat().st_size > 1024 * 1024:
            raise PlainEDAError("INVALID_NATIVE_DIAGNOSTIC", "Pad Editor log exceeds its limit.")
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith(("Error-", "ERROR:", "Error:", "FATAL:")):
                errors.append(line)
            elif line.startswith("Warning-"):
                warnings.append(line)
    outputs = tuple(directory.glob("*.pad"))
    (directory / "execution.json").write_text(
        json.dumps(
            {
                "returncode": result,
                "errors": errors,
                "warnings": warnings,
                "tool_sha256": executable_digest,
                "input_sha256": hashlib.sha256(payload).hexdigest(),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    if (
        result != 0
        or errors
        or {path.name.casefold() for path in outputs} != expected
        or any(
            not path.is_file() or path.is_symlink() or path.stat().st_size == 0 for path in outputs
        )
        or hashlib.sha256(executable.read_bytes()).hexdigest() != executable_digest
    ):
        raise PlainEDAError(
            "NATIVE_EXECUTION_FAILED",
            "Pad Editor did not materialize the recipe set.",
            str(directory),
            "Inspect the retained conversion diagnostics.",
        )
    return tuple(Resource.read(path) for path in sorted(outputs))
