"""Public Dbo field routes that XMATIC does not persist in special Symbol scenes."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from decimal import Decimal
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.geometry import Point
from plaineda.native.capture.cache import source as cache_source
from plaineda.native.capture.drawing_fields import fields as drawing_fields
from plaineda.native.capture.drawing_fields import polylines
from plaineda.native.capture.mapping import native_device_for
from plaineda.native.capture.runtime import Runtime, quoted
from plaineda.native.capture.symbols import ROLE_TAGS, Library
from plaineda.native.capture.xml import require_definition, save
from plaineda.schematic.connectivity import split_wires
from plaineda.schematic.model import ConnectionRole, Instance, Page, Schematic, symbol_for
from plaineda.symbol.images import Image
from plaineda.symbol.model import Display, Font, Role, Symbol, Unit, View


def cstring(value: str | Path) -> str:
    return f"[DboTclHelper_sMakeCString {quoted(value)}]"


def _needs_exact_native_property(value: object) -> bool:
    """XMATIC may trim property strings or reinterpret quotes during import."""
    content = str(value)
    return content != content.strip() or '"' in content


def coordinate(value: Decimal) -> str:
    if not value.is_finite() or value != value.to_integral_value():
        raise PlainEDAError("CAPTURE_OFF_GRID_COORDINATE", "Capture requires integer grid points.")
    return str(int(value))


def point(value: Point) -> str:
    return f"[DboTclHelper_sMakeCPoint {coordinate(value.x)} {coordinate(value.y)}]"


def bounds(value: tuple[Point, Point]) -> str:
    return (
        "[DboTclHelper_sMakeCRect "
        + " ".join(coordinate(v) for p in value for v in (p.x, p.y))
        + "]"
    )


def font(value: Font) -> str:
    # LOGFONT's face is a native char string, while most Dbo names use CString.
    return (
        f"[DboTclHelper_sMakeLOGFONT {quoted(value.name)} {value.height} {value.width} "
        f"{value.escapement} {value.orientation} {value.weight} {int(value.italic)} "
        f"0 0 {value.charset} 7 0 1 16]"
    )


def cache_locator(symbol: Symbol) -> str:
    return cstring(cache_source(symbol))


_GETTER = {
    Role.ERC: "GetERCSymbol",
    Role.BOOKMARK: "GetBookMarkSymbol",
    Role.GLOBAL: "GetGlobalSymbol",
    Role.OFFPAGE: "GetOffPageSymbol",
    Role.PORT: "GetPortSymbol",
    Role.TITLEBLOCK: "GetTitleBlockSymbol",
    Role.PIN_SHAPE: "GetPinShapeSymbol",
}
_NATIVE_TYPE = {
    Role.ERC: "ERC_SYMBOL",
    Role.BOOKMARK: "BOOK_MARK_SYMBOL",
    Role.GLOBAL: "GLOBAL_SYMBOL",
    Role.OFFPAGE: "OFF_PAGE_SYMBOL",
    Role.PORT: "PORT_SYMBOL",
    Role.TITLEBLOCK: "TITLEBLOCK_SYMBOL",
    Role.PIN_SHAPE: "PIN_VECTOR",
}


def symbol_projection(source: Path, destination: Path, *, design: bool = False) -> None:
    """Project fields with explicit Dbo writers out of the XMATIC-only plan."""
    root = ET.parse(source).getroot()
    if not design:
        # XMATIC treats another package's case-insensitive primary name as an
        # alias lookup and merges its definition. Restore these aliases only
        # after every distinct package has been constructed.
        names: set[str] = set()
        for package in root.findall("Package"):
            definition = require_definition(package)
            names.add(definition.get("name", "").casefold())
        for package in root.findall("Package"):
            definition = require_definition(package)
            owner = definition.get("name", "").casefold()
            for alias in package.findall("PackageAlias"):
                alias_definition = require_definition(alias)
                name = alias_definition.get("name", "").casefold()
                if name != owner and name in names:
                    package.remove(alias)
    for tag in (*ROLE_TAGS.values(), "NormalView", "ConvertView"):
        for symbol in root.iter(tag):
            for child in tuple(symbol):
                if child.tag in {"CommentText", "Text", "Bitmap", "Polygon", "Polyline"}:
                    symbol.remove(child)
    for vector in root.iter("SymbolVector"):
        for child in tuple(vector):
            if child.tag in {"CommentText", "Text"}:
                vector.remove(child)
    for owner in root.iter():
        for child in tuple(owner):
            if child.tag == "PackageUserProp":
                owner.remove(child)
            if child.tag == "PinDisplayProp":
                owner.remove(child)
            if child.tag == "SymbolDisplayProp":
                definition = child.find("PropFont/Defn")
                if definition is not None and not definition.get("name"):
                    owner.remove(child)
    if design:
        for scene in root.findall("Schematic"):
            pages = tuple(scene.findall("Page"))
            for index, marker in _trimmed_markers(
                tuple(require_definition(page).get("name", "") for page in pages),
                "__PlainEDA_page_name_",
            ):
                require_definition(pages[index]).set("name", marker)
        for page in root.iter("Page"):
            labels = tuple(page.findall("GraphicCommentTextInst"))
            for index, marker in _trimmed_markers(
                tuple(require_definition(label).get("name", "") for label in labels),
                "__PlainEDA_page_text_",
            ):
                # XMATIC trims authored leading/trailing whitespace. A private
                # staged marker selects its new instance for the exact Dbo
                # setter; it is never an authored or persistent source ID.
                require_definition(labels[index]).set("name", marker)
            for child in tuple(page):
                if child.tag in {"Port", "TitleBlock", "DrawnInst", "Bitmap", "GraphicBitMapInst"}:
                    page.remove(child)
        occurrences = root.find("Occurrences")
        if occurrences is not None:
            for child in tuple(occurrences):
                if child.tag != "Defn":
                    occurrences.remove(child)
            from plaineda.native.capture.xml import element

            element(occurrences, "InstOccurrence", refInstId=-1)
    save(root, destination)


def finish_library(
    value: Library,
    native: Path,
    runtime: Runtime,
    directory: Path,
    *,
    schematic: Schematic | None = None,
) -> None:
    """Complete owned scenes in a staged OLB, then leave independent reopen to the engine."""
    selected = tuple(symbol for symbol in value.symbols if symbol.role != Role.NORMAL)
    physical_properties = tuple(
        symbol for symbol in value.symbols if symbol.properties.entries or _pin_numbers(symbol)
    )
    normal_scenes = tuple(
        symbol
        for symbol in value.symbols
        if symbol.role == Role.NORMAL
        and any(
            view.labels
            or any(group.labels for group in view.groups)
            or view.images
            or any(display.font.default for display in view.displays)
            or _pin_fields(view)
            or polylines(view)
            or _exact_view_properties(view)
            for unit in symbol.units
            for view in unit.views
        )
    )
    aliases = _conflicting_aliases(value) if schematic is None else ()
    if (
        not selected
        and not normal_scenes
        and not physical_properties
        and not aliases
        and schematic is None
    ):
        return
    directory.mkdir(parents=True, exist_ok=True)
    opener = "GetDesignAndSchematics" if schematic is not None else "GetLib"
    script = [
        "set status [DboState]",
        "set session [DboTclHelper_sCreateSession]",
        f"set lib [$session {opener} {cstring(native.resolve())} $status]",
        'if {$lib eq "NULL" || [$status Failed]} {error SYMBOL_LIBRARY_OPEN_FAILED}',
    ]
    for symbol in physical_properties:
        getter = (
            f"$lib GetCachedPackage {cache_locator(symbol)} {cstring(symbol.name)}"
            if schematic is not None
            else f"$lib GetPackage {cstring(symbol.name)} $status"
        )
        script.extend(
            (
                f"set package [{getter}]",
                'if {$package eq "NULL"} {error SYMBOL_PACKAGE_MISSING}',
            )
        )
        for name, content in symbol.properties.entries:
            script.append(
                f"$package SetEffectivePropStringValue {cstring(name)} {cstring(str(content))}"
            )
        script.extend(_pin_numbers(symbol))
        script.extend(
            (
                "set saved [$lib SavePackage $package]",
                "if {[$saved Failed]} {error SYMBOL_PACKAGE_SAVE_FAILED}",
            )
        )
    for symbol in selected:
        view = symbol.units[0].views[0]
        role = _NATIVE_TYPE[symbol.role]
        lookup = (
            f"$lib GetCachedSymbol {cache_locator(symbol)} {cstring(symbol.name)} "
            f"$::DboBaseObject_{role}"
            if schematic is not None
            else f"$lib {_GETTER[symbol.role]} {cstring(symbol.name)} $status"
        )
        failed = '$symbol eq "NULL"'
        if schematic is None:
            failed += " || [$status Failed]"
        script.extend(
            (
                f"set symbol [{lookup}]",
                f'if {{{failed}}} {{error "SYMBOL_DEFINITION_MISSING '
                f'{symbol.role} {symbol.name}"}}',
            )
        )
        script.extend(_artwork(view, directory))
        script.extend(_pin_fields(view))
        for name, content in view.properties.entries:
            script.append(
                f"$symbol SetEffectivePropStringValue {cstring(name)} {cstring(str(content))}"
            )
        script.extend(
            (
                "set connection $symbol",
                *_display_properties(
                    tuple(display for display in view.displays if display.font.default),
                    clear=False,
                ),
            )
        )
        script.extend(
            (
                "$symbol MarkModified",
                "set saved [$lib SaveSymbol $symbol]",
                "if {[$saved Failed]} {error SYMBOL_SAVE_FAILED}",
            )
        )
    from plaineda.native.capture.mapping import cells

    if normal_scenes and schematic is None:
        script.extend(
            (
                "set native_parts {}",
                "set parts [$lib NewPartsIter $status]",
                "set part [$parts NextPart $status]",
                'while {$part ne "NULL"} {',
                " set symbol [DboGraphicObjectToDboSymbol [DboLibObjectToDboGraphicObject $part]]",
                " set name [DboTclHelper_sMakeCString]",
                " $symbol GetName $name",
                " set name [DboTclHelper_sGetConstCharPtr $name]",
                " if {[dict exists $native_parts $name]} {error SYMBOL_VIEW_AMBIGUOUS}",
                " dict set native_parts $name $part",
                " set part [$parts NextPart $status]",
                "}",
                "delete_DboLibPartsIter $parts",
            )
        )
    for symbol in normal_scenes:
        for cell in cells(symbol):
            for view in cell.unit.views:
                defaults = tuple(display for display in view.displays if display.font.default)
                pin_fields = _pin_fields(view)
                if (
                    not defaults
                    and not view.labels
                    and not any(group.labels for group in view.groups)
                    and not view.images
                    and not pin_fields
                    and not polylines(view)
                    and not _exact_view_properties(view)
                ):
                    continue
                name = cell.name + (".Normal" if view.name == "normal" else ".Convert")
                getter = (
                    f"$lib GetCachedPart {cache_locator(symbol)} {cstring(name)}"
                    if schematic is not None
                    else f"dict get $native_parts {quoted(name)}"
                )
                script.extend(
                    (
                        f"set connection [{getter}]",
                        'if {$connection eq "NULL"} {error SYMBOL_VIEW_MISSING}',
                        "set symbol [DboGraphicObjectToDboSymbol "
                        "[DboLibObjectToDboGraphicObject $connection]]",
                        # Modeling properties can regenerate a native view's
                        # presentation. Restore them before the owned artwork
                        # and pin displays, rather than discarding those edits.
                        *_exact_view_properties(view),
                        *_artwork(view, directory),
                        *pin_fields,
                        *_display_properties(defaults, clear=False),
                        "$symbol MarkModified",
                        "set saved [$lib SavePart $connection]",
                        "if {[$saved Failed]} {error SYMBOL_VIEW_SAVE_FAILED}",
                    )
                )
    script.extend(_restore_aliases(value, aliases))
    script.extend(
        (
            *(("$lib MarkModified",) if schematic is None else ()),
            *(_connections(schematic, native, directory) if schematic is not None else ()),
            f"set saved [$session {'SaveDesign' if schematic is not None else 'SaveLib'} $lib]",
            "if {[$saved Failed]} {error SYMBOL_LIBRARY_SAVE_FAILED}",
            "DboTclHelper_sDeleteSession $session",
        )
    )
    runtime.run("\n".join(script), directory / "runtime")
    if schematic is not None and schematic.occurrence_overrides:
        _occurrences(schematic, native, runtime, directory / "occurrences")


def _conflicting_aliases(value: Library) -> tuple[tuple[Symbol, tuple[str, ...]], ...]:
    names = {symbol.name.casefold() for symbol in value.symbols if symbol.role == Role.NORMAL}
    return tuple(
        (symbol, aliases)
        for symbol in value.symbols
        if symbol.role == Role.NORMAL
        if (
            aliases := tuple(
                alias
                for alias in symbol.aliases
                if alias.casefold() != symbol.name.casefold() and alias.casefold() in names
            )
        )
    )


def _restore_aliases(
    value: Library, conflicts: tuple[tuple[Symbol, tuple[str, ...]], ...]
) -> list[str]:
    if not conflicts:
        return []
    targets = {alias.casefold() for _, aliases in conflicts for alias in aliases}
    selected = tuple(
        symbol
        for symbol in value.symbols
        if symbol.role == Role.NORMAL and symbol.name.casefold() in targets
    )
    selected_names = {symbol.name for symbol in selected}
    reserved = {
        name.casefold() for symbol in value.symbols for name in (symbol.name, *symbol.aliases)
    }
    result = ["set alias_packages [dict create]"]
    for index, symbol in enumerate(selected):
        temporary = f"__PlainEDA_alias_stage_{index}"
        while temporary.casefold() in reserved:
            temporary += "_"
        reserved.add(temporary.casefold())
        result.extend(
            (
                f"set package [$lib GetPackage {cstring(symbol.name)} $status]",
                'if {$package eq "NULL" || [$status Failed]} {error ALIAS_PACKAGE_MISSING}',
                f"dict set alias_packages {quoted(symbol.name)} $package",
                f"set changed [$lib RenameObject $package {cstring(temporary)}]",
                "if {[$changed Failed]} {error ALIAS_PACKAGE_STAGE_FAILED}",
            )
        )
    for symbol, aliases in conflicts:
        getter = (
            f"dict get $alias_packages {quoted(symbol.name)}"
            if symbol.name in selected_names
            else f"$lib GetPackage {cstring(symbol.name)} $status"
        )
        result.extend(
            (
                f"set package [{getter}]",
                'if {$package eq "NULL"} {error ALIAS_OWNER_MISSING}',
            )
        )
        for alias in aliases:
            result.extend(
                (
                    f"set changed [$package AddAlias {cstring(alias)}]",
                    "if {[$changed Failed]} {error SYMBOL_ALIAS_WRITE_FAILED}",
                )
            )
        result.extend(
            (
                "set saved [$lib SavePackage $package]",
                "if {[$saved Failed]} {error SYMBOL_ALIAS_SAVE_FAILED}",
            )
        )
    for symbol in selected:
        result.extend(
            (
                f"set package [dict get $alias_packages {quoted(symbol.name)}]",
                f"set changed [$lib RenameObject $package {cstring(symbol.name)}]",
                "if {[$changed Failed]} {error ALIAS_PACKAGE_RESTORE_FAILED}",
                "set saved [$lib SavePackage $package]",
                "if {[$saved Failed]} {error ALIAS_PACKAGE_RESTORE_SAVE_FAILED}",
            )
        )
    return result


def _exact_view_properties(view: View) -> list[str]:
    """Restore exact text through Dbo, independently of XMATIC's string parsing."""
    result: list[str] = []
    for name, content in view.properties.entries:
        value = str(content)
        result.extend(
            (
                f"set changed [$symbol SetEffectivePropStringValue {cstring(name)} "
                f"{cstring(value)}]",
                "if {[$changed Failed]} {error SYMBOL_VIEW_PROPERTY_WRITE_FAILED}",
            )
        )
    if view.value != view.value.strip() or '"' in view.value:
        result.extend(
            (
                f"set changed [$connection SetPartValue {cstring(view.value)}]",
                "if {[$changed Failed]} {error SYMBOL_VIEW_VALUE_WRITE_FAILED}",
            )
        )
    return result


def _pin_numbers(symbol: Symbol) -> list[str]:
    """Restore package-number whitespace that XMATIC trims independently of pin names."""
    result: list[str] = []
    for mapping in symbol.mappings:
        selected = tuple((p, n) for p, n in mapping.numbers if n != n.strip() or '"' in n)
        if not selected:
            continue
        result.extend(
            (
                f"set device [$package GetDevice {cstring(mapping.designator)} $status]",
                'if {$device eq "NULL" || [$status Failed]} {error SYMBOL_DEVICE_MISSING}',
            )
        )
        for position, number in selected:
            result.extend(
                (
                    f"set changed [$device SetPinNumber {position} {cstring(number)}]",
                    "if {[$changed Failed]} {error SYMBOL_PIN_NUMBER_WRITE_FAILED}",
                    "set exact_pin_number [DboTclHelper_sMakeCString]",
                    f"$device GetPinNumber {position} $exact_pin_number",
                    "if {[DboTclHelper_sGetConstCharPtr $exact_pin_number] ne "
                    + quoted(number)
                    + "} {error SYMBOL_PIN_NUMBER_READBACK_FAILED}",
                )
            )
    return result


def _pin_fields(view: View) -> list[str]:
    """Restore exact names and complete displays, keyed by logical pin position."""
    selected = tuple(
        pin for pin in view.pins if pin.name != pin.name.strip() or '"' in pin.name or pin.displays
    )
    if not selected:
        return []
    result = [
        "set restored_pin_fields 0",
        "set symbol_pins [$symbol NewPinsIter $status]",
        "set symbol_pin [$symbol_pins NextPin $status]",
        'while {$symbol_pin ne "NULL"} {',
    ]
    for pin in selected:
        result.extend(
            (
                f" if {{[$symbol_pin GetPinPosition $status] == {pin.position}}} {{",
                f"  $symbol_pin SetName {cstring(pin.name)}",
                "  set exact_pin_name [DboTclHelper_sMakeCString]",
                "  $symbol_pin GetName $exact_pin_name",
                "  if {[DboTclHelper_sGetConstCharPtr $exact_pin_name] ne "
                + quoted(pin.name)
                + "} {error SYMBOL_PIN_NAME_WRITE_FAILED}",
                *_display_properties(pin.displays, clear=False, target="symbol_pin"),
                "  incr restored_pin_fields",
                " }",
            )
        )
    result.extend(
        (
            " set symbol_pin [$symbol_pins NextPin $status]",
            "}",
            "delete_DboSymbolPinsIter $symbol_pins",
            f"if {{$restored_pin_fields != {len(selected)}}} {{error SYMBOL_PIN_FIELDS_MISSING}}",
        )
    )
    return result


def _connections(value: Schematic, native: Path, directory: Path) -> list[str]:
    from plaineda.native.capture.symbols import PIN_TYPES

    definitions = {symbol.id: symbol for symbol in value.definitions}
    result: list[str] = []
    for membership in value.memberships:
        result.append(f"set scene [$lib GetSchematic {cstring(membership.name)} $status]")
        result.append('if {$scene eq "NULL"} {error CONNECTION_SCENE_MISSING}')
        pages = tuple(page for page in value.pages if page.id in membership.pages)
        names = dict(_trimmed_markers(tuple(page.name for page in pages), "__PlainEDA_page_name_"))
        for index, page in enumerate(pages):
            result.append(
                f"set page [$scene GetPage {cstring(names.get(index, page.name))} $status]"
            )
            result.append('if {$page eq "NULL"} {error CONNECTION_PAGE_MISSING}')
            if index in names:
                result.extend(
                    (
                        f"set changed [$scene Rename $page {cstring(page.name)}]",
                        "if {[$changed Failed]} {error PAGE_NAME_WRITE_FAILED}",
                    )
                )
            result.extend(_page_fields(page))
            result.extend(_bitmaps(page.images, directory, page=True))
            for instance in page.instances:
                if isinstance(instance.definition, Unit):
                    result.extend(_local_instance(instance))
            result.extend(_instance_fields(page, value.definitions))
            for connection in page.connections:
                if connection.role not in {ConnectionRole.PORT, ConnectionRole.TITLEBLOCK}:
                    continue
                symbol = definitions[connection.definition]
                result.append(
                    f"set symbol [$lib GetCachedSymbol {cache_locator(symbol)} "
                    f"{cstring(symbol.name)} $::DboBaseObject_{_NATIVE_TYPE[symbol.role]}]"
                )
                result.append('if {$symbol eq "NULL"} {error CONNECTION_SYMBOL_MISSING}')
                if connection.role == ConnectionRole.PORT:
                    result.append(
                        "set symbol [DboNetSymbolToDboPortSymbol [DboSymbolToDboNetSymbol $symbol]]"
                    )
                    result.append(
                        f"set connection [$page NewPort $status {cstring(connection.name)} "
                        f"$symbol {point(connection.at)} "
                        f"{connection.rotation // 90} {int(connection.mirror)}]"
                    )
                    result.append(
                        f"$connection SetPinType {PIN_TYPES.index(connection.electrical)}"
                    )
                else:
                    if connection.mirror:
                        raise PlainEDAError(
                            "CAPTURE_TITLEBLOCK_MIRROR_UNSUPPORTED",
                            "TitleBlock has no native mirror selection.",
                        )
                    result.append("set symbol [DboSymbolToDboTitleBlockSymbol $symbol]")
                    result.append(
                        "set connection [$page NewTitleBlock $status $symbol "
                        f"{cstring(connection.name)}]"
                    )
                    result.append(f"$connection SetLocation {point(connection.at)}")
                    result.append(f"$connection SetRotation {connection.rotation // 90}")
                    result.append(
                        f"$connection SetKeepInLowerRightCorner {int(connection.keep_lower_right)}"
                    )
                    result.append(f"$connection SetPageCount {connection.page_count}")
                    result.append(f"$connection SetPageNumber {connection.page_number}")
                result.append(
                    'if {$connection eq "NULL" || [$status Failed]} '
                    "{error CONNECTION_CREATE_FAILED}"
                )
                result.append(f"$connection SetColor {connection.color}")
                for name, content in connection.properties.entries:
                    result.append(
                        f"$connection NewUserProp {cstring(name)} {cstring(str(content))} $status"
                    )
                result.extend(_display_properties(connection.displays))
            result.extend(
                (
                    "DboTclHelper_sEvalPage $page",
                    *_junctions(page, value.definitions),
                    "set saved [$scene SavePage $page]",
                    "if {[$saved Failed]} {error CONNECTION_PAGE_SAVE_FAILED}",
                )
            )
        result.extend(
            (
                "set saved [$lib SaveSchematic $scene]",
                "if {[$saved Failed]} {error CONNECTION_SCENE_SAVE_FAILED}",
            )
        )
    return result


def _trimmed_markers(contents: tuple[str, ...], prefix: str) -> tuple[tuple[int, str], ...]:
    reserved = set(contents)
    result: list[tuple[int, str]] = []
    for index, content in enumerate(contents):
        if content == content.strip():
            continue
        marker = f"{prefix}{index}__"
        while marker in reserved:
            marker += "_"
        reserved.add(marker)
        result.append((index, marker))
    return tuple(result)


def _page_fields(page: Page) -> list[str]:
    """Restore exact authored fields omitted or trimmed by the XML materializer."""
    result: list[str] = []
    for field, method in (
        ("horizontal_width", "HorizontalLabelWidth"),
        ("vertical_width", "VerticalLabelWidth"),
    ):
        value = page.settings.get(field)
        if value is not None:
            result.append(f"$page Set{method} {value}")
    markers = _trimmed_markers(
        tuple(label.content for label in page.labels), "__PlainEDA_page_text_"
    )
    if not markers:
        return result
    result.extend(
        (
            "set restored_page_text 0",
            "set graphics [$page NewCommentGraphicsIter $status]",
            "set graphic [$graphics NextCommentGraphic $status]",
            'while {$graphic ne "NULL"} {',
            " if {[$graphic GetObjectType] == $::DboBaseObject_GRAPHIC_COMMENTTEXT_INST} {",
            "  set text [DboGraphicInstanceToDboGraphicCommentTextInst $graphic]",
            "  set content [DboTclHelper_sGetConstCharPtr "
            "[DboGraphicCommentTextInst_sGetText $text $status]]",
        )
    )
    for index, marker in markers:
        label = page.labels[index]
        result.extend(
            (
                f"  if {{$content eq {quoted(marker)}}} {{",
                f"   $text SetText {cstring(label.content)}",
                "   incr restored_page_text",
                "  }",
            )
        )
    result.extend(
        (
            " }",
            " set graphic [$graphics NextCommentGraphic $status]",
            "}",
            "delete_DboPageCommentGraphicsIter $graphics",
            f"if {{$restored_page_text != {len(markers)}}} {{error PAGE_TEXT_MISSING}}",
        )
    )
    return result


def _instance_fields(page: Page, symbols: tuple[Symbol, ...]) -> list[str]:
    selected = tuple(
        instance
        for instance in page.instances
        if isinstance(instance.definition, str)
        and (
            any(
                _needs_exact_native_property(str(value)) for _, value in instance.properties.entries
            )
            or any(
                pin.number is not None
                or any(_needs_exact_native_property(value) for _, value in pin.properties.entries)
                for pin in instance.pins
            )
            or instance.reference_fixed
        )
    )
    if not selected:
        return []
    result = [
        "set instances [$page NewPartInstsIter $status]",
        "set instance [$instances NextPartInst $status]",
        'while {$instance ne "NULL"} {',
        " set reference [DboTclHelper_sMakeCString]",
        " $instance GetReferenceDesignator $reference",
        " set device [DboTclHelper_sMakeCString]",
        " set placed [DboPartInstToDboPlacedInst $instance]",
        ' if {$placed ne "NULL"} {$placed GetDeviceDesignator $device}',
    ]
    for instance in selected:
        symbol = symbol_for(instance, symbols)
        device = native_device_for(symbol, instance.unit, instance.device)
        result.append(
            " if {[DboTclHelper_sGetConstCharPtr $reference] eq "
            + quoted(instance.reference)
            + " && [DboTclHelper_sGetConstCharPtr $device] eq "
            + quoted(device)
            + "} {"
        )
        for name, content in instance.properties.entries:
            if _needs_exact_native_property(str(content)):
                result.append(
                    f"  $instance SetEffectivePropStringValue "
                    f"{cstring(name)} {cstring(str(content))}"
                )
        if instance.reference_fixed:
            result.extend(
                (
                    f"  $instance SetUserEditAttributeOnProp {cstring('Reference')} 1",
                    f"  if {{[$instance GetUserEditAttributeOnProp {cstring('Reference')}] != 1}} "
                    "{error REFERENCE_ASSIGNMENT_WRITE_FAILED}",
                    "  $instance MarkModified",
                )
            )
        view = next(
            v
            for u in symbol.units
            if u.id == instance.unit
            for v in u.views
            if v.name == instance.view
        )
        selected_pin_fields = tuple(
            override
            for override in instance.pins
            if override.number is not None
            or any(
                _needs_exact_native_property(content) for _, content in override.properties.entries
            )
        )
        if selected_pin_fields:
            result.extend(
                (
                    "  set pins [$instance NewPinsIter $status 1 1]",
                    "  set pin [$pins NextPin $status]",
                    "  set restored_pin_fields 0",
                    '  while {$pin ne "NULL"} {',
                )
            )
            for override in selected_pin_fields:
                pin = next(p for p in view.pins if p.id == override.pin)
                actions: list[str] = []
                if override.number is not None:
                    actions.extend(
                        (
                            f"    set changed [$pin SetPinNumber {cstring(override.number)}]",
                            "    if {[$changed Failed]} {error INSTANCE_PIN_NUMBER_WRITE_FAILED}",
                        )
                    )
                for name, content in override.properties.entries:
                    if not _needs_exact_native_property(content):
                        continue
                    actions.extend(
                        (
                            f"    set changed [$pin SetEffectivePropStringValue "
                            f"{cstring(name)} {cstring(str(content))}]",
                            "    if {[$changed Failed]} {error INSTANCE_PIN_PROPERTY_WRITE_FAILED}",
                        )
                    )
                result.extend(
                    (
                        f"   if {{[$pin GetPinPosition $status] == {pin.position}}} {{",
                        *actions,
                        "    $pin MarkModified",
                        "    incr restored_pin_fields",
                        "   }",
                    )
                )
            result.extend(
                (
                    "   set pin [$pins NextPin $status]",
                    "  }",
                    "  delete_DboPartInstPinsIter $pins",
                    f"  if {{$restored_pin_fields != {len(selected_pin_fields)}}} "
                    "{error INSTANCE_PIN_FIELDS_MISSING}",
                )
            )
        result.append(" }")
    result.extend(
        (
            " set instance [$instances NextPartInst $status]",
            "}",
            "delete_DboPagePartInstsIter $instances",
        )
    )
    return result


def _local_instance(value: Instance) -> list[str]:
    from plaineda.native.capture.symbols import PIN_FLAGS, PIN_TYPES

    if not isinstance(value.definition, Unit):
        raise PlainEDAError(
            "CAPTURE_LOCAL_DEFINITION_REQUIRED",
            "A local drawing instance requires a Unit.",
            value.key,
            "Use the package-instance route for a reusable Symbol.",
        )
    view = value.definition.views[0]
    result = [
        f"set instance [$page NewDrawnInst $status {cstring(value.name or value.reference)} "
        f"{bounds(view.bounds)} {point(value.at)} "
        f"{value.rotation // 90} {int(value.mirror)} {value.color}]",
        'if {$instance eq "NULL" || [$status Failed]} {error LOCAL_INSTANCE_CREATE_FAILED}',
        f"$instance SetReference {cstring(value.reference)}",
        f"$instance SetIsPrimitiveProp {2 if value.primitive is None else int(value.primitive)}",
        f"$instance SetContentsLibName {cstring('')}",
        f"$instance SetContentsViewName {cstring(value.contents or view.contents)}",
        f"$instance SetContentsViewType {1 if value.contents or view.contents else 0}",
        "set connection $instance",
        *_display_properties(value.displays),
    ]
    for name, content in value.properties.entries:
        result.append(
            f"$instance SetEffectivePropStringValue {cstring(name)} {cstring(str(content))}"
        )
    for pin in view.pins:
        mode = "Bus" if pin.bus else "Scalar"
        result.extend(
            (
                f"set pin [$instance NewPortInst{mode} $status {cstring(pin.name)} "
                f"{PIN_TYPES.index(pin.electrical)} {point(pin.start)} {point(pin.hotspot)} "
                f"{int(pin.visible)}]",
                'if {$pin eq "NULL" || [$status Failed]} {error LOCAL_PIN_CREATE_FAILED}',
            )
        )
        for tag, field, _ in PIN_FLAGS:
            if field == "number_visible":
                if not pin.number_visible:
                    raise PlainEDAError(
                        "CAPTURE_LOCAL_NUMBER_DISPLAY_UNSUPPORTED",
                        "A local terminal has no package-number presentation.",
                        pin.id,
                    )
                continue
            result.append(f"$pin Set{tag} {int(getattr(pin, field))}")
        for name, content in pin.properties.entries:
            result.append(f"$pin NewUserProp {cstring(name)} {cstring(str(content))} $status")
        result.extend(("set connection $pin", *_display_properties(pin.displays, clear=False)))
    return result


def _occurrences(value: Schematic, native: Path, runtime: Runtime, directory: Path) -> None:
    """Reopen after constructing the scene, derive its tree, then apply sparse owned values."""
    from plaineda.native.capture.occurrences import terminal_properties
    from plaineda.schematic.hierarchy import occurrence_paths
    from plaineda.schematic.model import Bus, symbol_for

    selected_instances = occurrence_paths(value)
    script = [
        "proc pe_text {object} {return [DboTclHelper_sGetConstCharPtr $object]}",
        "set status [DboState]",
        "set session [DboTclHelper_sCreateSession]",
        f"set lib [$session GetDesignAndSchematics {cstring(native.resolve())} $status]",
        'if {$lib eq "NULL" || [$status Failed]} {error OCCURRENCE_OPEN_FAILED}',
        "array set owners {}",
    ]
    for scene in value.memberships:
        script.append(f"set scene [$lib GetSchematic {cstring(scene.name)} $status]")
        for page in value.pages:
            if page.id not in scene.pages:
                continue
            script.extend(
                (
                    f"set page [$scene GetPage {cstring(page.name)} $status]",
                    "set instances [$page NewPartInstsIter $status]",
                    "set instance [$instances NextPartInst $status]",
                    'while {$instance ne "NULL"} {',
                    " set reference [DboTclHelper_sMakeCString]",
                    " $instance GetReferenceDesignator $reference",
                    " set device [DboTclHelper_sMakeCString]",
                    " set placed [DboPartInstToDboPlacedInst $instance]",
                    ' if {$placed ne "NULL"} {$placed GetDeviceDesignator $device}',
                )
            )
            for instance in page.instances:
                device = native_device_for(
                    symbol_for(instance, value.definitions), instance.unit, instance.device
                )
                script.extend(
                    (
                        f" if {{[pe_text $reference] eq {quoted(instance.reference)} "
                        f"&& [pe_text $device] eq {quoted(device)}}} {{",
                        f"  set owners($instance) [list {quoted(page.id)} {quoted(instance.key)}]",
                        " }",
                    )
                )
            script.extend(
                (
                    " set instance [$instances NextPartInst $status]",
                    "}",
                    "delete_DboPagePartInstsIter $instances",
                )
            )
    script.extend(
        (
            "proc pe_visit {occurrence path} {",
            " global status owners occurrences",
            " dict set occurrences $path $occurrence",
            " set children [$occurrence NewChildrenIter $status $::IterDefs_INSTS]",
            " set child [$children NextOccurrence $status]",
            ' while {$child ne "NULL"} {',
            "  set child [DboOccurrenceToDboInstOccurrence $child]",
            "  set instance [$child GetPartInst $status]",
            "  if {![info exists owners($instance)]} {error OCCURRENCE_OWNER_MISSING}",
            "  pe_visit $child [concat $path $owners($instance)]",
            "  set child [$children NextOccurrence $status]",
            " }",
            " delete_DboOccurrenceChildrenIter $children",
            "}",
            "set occurrences {}",
            "set root [$lib GetRootOccurrence $status]",
            'if {$root eq "NULL"} {error OCCURRENCE_ROOT_MISSING}',
            "pe_visit $root {}",
        )
    )
    page_lookup = {
        page.id: (scene.name, page.name)
        for scene in value.memberships
        for page in value.pages
        if page.id in scene.pages
    }
    for override in value.occurrence_overrides:
        path = "[list " + " ".join(quoted(part) for part in override.path) + "]"
        script.append(f"set occurrence [dict get $occurrences {path}]")
        if override.reference is not None:
            script.append(f"$occurrence SetReference {cstring(override.reference)}")
        if override.value is not None:
            script.append(f"$occurrence SetPartValue {cstring(override.value)}")
        for name, content in override.properties.entries:
            script.append(
                f"$occurrence NewUserProp {cstring(name)} {cstring(str(content))} $status"
            )
        for tb_override in override.titleblocks:
            tb_scene, tb_page = page_lookup[tb_override.page]
            script.extend(
                (
                    f"set tb_scene [$lib GetSchematic {cstring(tb_scene)} $status]",
                    f"set tb_page [$tb_scene GetPage {cstring(tb_page)} $status]",
                    "set tbs [$tb_page NewTitleBlocksIter $status]",
                    "set tb [$tbs NextTitleBlock $status]",
                    f"for {{set tb_idx 0}} "
                    f"{{$tb_idx < {tb_override.index} && $tb ne \"NULL\"}} "
                    "{incr tb_idx} {",
                    " set tb [$tbs NextTitleBlock $status]",
                    "}",
                    'if {$tb eq "NULL"} {error OCCURRENCE_TITLEBLOCK_SELECTION_FAILED}',
                    "set tb_id [$tb GetId $status]",
                    "set tb_occ [$occurrence GetTitleBlockOccurrence $tb_id $status]",
                    'if {$tb_occ eq "NULL"} {error OCCURRENCE_TITLEBLOCK_SELECTION_FAILED}',
                )
            )
            for name, content in tb_override.properties.entries:
                script.append(
                    f"$tb_occ SetEffectivePropStringValue {cstring(name)} {cstring(str(content))}"
                )
            script.append("delete_DboPageTitleBlocksIter $tbs")
        instance = selected_instances[override.path]
        if override.pins and instance is not None:
            symbol = symbol_for(instance, value.definitions)
            view = next(
                v
                for u in symbol.units
                if u.id == instance.unit
                for v in u.views
                if v.name == instance.view
            )
            for terminal in override.pins:
                pin = next(p for p in view.pins if p.id == terminal.pin)
                member = (
                    Bus.parse(pin.name).members[terminal.member]
                    if terminal.member is not None
                    else ""
                )
                match = (
                    "[pe_text $pin_name] eq " + quoted(pin.name)
                    if isinstance(instance.definition, Unit)
                    else "[$pin GetPinPosition $status] == " + str(pin.position)
                )
                script.extend(
                    (
                        "set matched 0",
                        "set ports [$occurrence NewChildrenIter $status $::IterDefs_PORTS]",
                        "set port [$ports NextOccurrence $status]",
                        'while {$port ne "NULL"} {',
                        " set port [DboOccurrenceToDboPortOccurrence $port]",
                        " set pin [$port GetPortInst $status]",
                        " set pin_name [DboTclHelper_sMakeCString]",
                        " $pin GetPinName $pin_name",
                        ' set member ""',
                        " if {[$port GetObjectType] == "
                        "$::DboBaseObject_PORT_BUS_MEMBER_OCCURRENCE} {",
                        "  set bus_member [DboPortOccurrenceToDboPortBusMemberOccurrence $port]",
                        "  set member_name [DboTclHelper_sMakeCString]",
                        "  $bus_member GetMemberName $member_name",
                        "  set member [pe_text $member_name]",
                        " }",
                        f" if {{{match} && $member eq {quoted(member)}}} {{",
                        "  incr matched",
                    )
                )
                for name, content in terminal_properties(terminal).entries:
                    script.append(
                        f"  $port NewUserProp {cstring(name)} {cstring(str(content))} $status"
                    )
                script.extend(
                    (
                        "  $port MarkModified",
                        " }",
                        " set port [$ports NextOccurrence $status]",
                        "}",
                        "delete_DboOccurrenceChildrenIter $ports",
                        "if {$matched != 1} {error OCCURRENCE_TERMINAL_SELECTION_FAILED}",
                    )
                )
        script.append("$occurrence MarkModified")
    script.extend(
        (
            "$lib MarkModified $root",
            "set saved [$session SaveDesign $lib]",
            "if {[$saved Failed]} {error OCCURRENCE_SAVE_FAILED}",
            "DboTclHelper_sDeleteSession $session",
        )
    )
    runtime.run("\n".join(script), directory)


def _display_properties(
    values: tuple[Display, ...], *, clear: bool = True, target: str = "connection"
) -> list[str]:
    result = [f"${target} DeleteAllDisplayProps"] if clear else []
    for display in values:
        result.extend(
            (
                f"set display [${target} NewDisplayProp $status "
                f"{cstring(display.property)} {point(display.at)} "
                f"{display.rotation // 90} "
                f"{font(Font() if display.font.default else display.font)} {display.color}]",
                'if {$display eq "NULL" || [$status Failed]} {error DISPLAY_CREATE_FAILED}',
                f"$display SetHorizontalTextJustification {display.justification}",
                f"$display SetDisplayType {display.mode}",
                *(
                    ("$display SetBitmask $::DboBaseObject_MASK_VALUE_IFVALUE",)
                    if display.value_if_present
                    else ()
                ),
                *(("$display setFontToDefault",) if display.font.default else ()),
            )
        )
    return result


def _junctions(value: Page, symbols: tuple[Symbol, ...]) -> list[str]:
    """Restore authored markers after native topology evaluation removes extra dots."""
    result: list[str] = []
    visited: set[tuple[Point, bool]] = set()
    for wire in split_wires(value, symbols):
        for at in wire.junctions:
            if (at, wire.bus) in visited:
                continue
            visited.add((at, wire.bus))
            x, y = coordinate(at.x), coordinate(at.y)
            native_type = "WIRE_BUS" if wire.bus else "WIRE_SCALAR"
            result.extend(
                (
                    "set wires [$page NewWiresIter $status]",
                    "set wire [$wires NextWire $status]",
                    "set matching {}",
                    'while {$wire ne "NULL"} {',
                    " set start [$wire GetStartPoint $status]",
                    " set end [$wire GetEndPoint $status]",
                    " set x1 [DboTclHelper_sGetCPointX $start]",
                    " set y1 [DboTclHelper_sGetCPointY $start]",
                    " set x2 [DboTclHelper_sGetCPointX $end]",
                    " set y2 [DboTclHelper_sGetCPointY $end]",
                    f" if {{[$wire GetObjectType] == $::DboBaseObject_{native_type}",
                    f" && ($x2-$x1)*({y}-$y1) == ($y2-$y1)*({x}-$x1)",
                    f" && min($x1,$x2) <= {x} && {x} <= max($x1,$x2)",
                    f" && min($y1,$y2) <= {y} && {y} <= max($y1,$y2)",
                    " } {lappend matching $wire}",
                    " set wire [$wires NextWire $status]",
                    "}",
                    "delete_DboPageWiresIter $wires",
                    "if {[llength $matching] == 0} {error JUNCTION_WIRE_MISSING}",
                    "set wire [lindex $matching 0]",
                    f"if {{![$wire PointIsJunction {point(at)} $status]}} {{",
                    f"set changed [$wire NewJunction {point(at)}]",
                    "if {[$changed Failed]} {error JUNCTION_WRITE_FAILED}",
                    "}",
                )
            )
    return result


def _artwork(view: View, directory: Path) -> list[str]:
    result: list[str] = drawing_fields(view, point)
    # The materializer owns these complete typed collections. Replace only
    # their staged native projections, including on runtimes that write some.
    for mode in ("COMMENTS", "BITMAPS"):
        result.extend(
            (
                f"set vectors [$symbol NewVectorsIter $status $::IterDefs_{mode}]",
                "set remove {}",
                "set vector [$vectors NextVector $status]",
                'while {$vector ne "NULL"} {',
                " lappend remove $vector;set vector [$vectors NextVector $status]",
                "}",
                "delete_DboGraphicObjectVectorsIter $vectors",
                "foreach vector $remove {$symbol DeleteVector $vector}",
            )
        )
    for label in view.labels:
        if label.rotation or label.color != 48:
            raise PlainEDAError(
                "CAPTURE_SYMBOL_TEXT_PRESENTATION_UNSUPPORTED",
                "Symbol text uses its font orientation and containing scene color.",
                "Symbol.labels",
            )
        result.extend(
            (
                f"set text [$symbol NewCommentText $status {cstring(label.content)} "
                f"{bounds(label.bounds or (label.at, label.at))} "
                f"{point(label.at)} {font(label.font)}]",
                'if {$text eq "NULL" || [$status Failed]} {error SYMBOL_TEXT_CREATE_FAILED}',
                f"$text SetHorizontalTextJustification {label.justification}",
            )
        )
    grouped_labels = tuple(group for group in view.groups if group.labels)
    if grouped_labels:
        for group in grouped_labels:
            for label in group.labels:
                if label.color != 48:
                    raise PlainEDAError(
                        "CAPTURE_GROUP_TEXT_COLOR_UNSUPPORTED",
                        "Grouped Symbol text uses the containing view's color.",
                        f"{group.name or 'group'}.labels",
                    )
                if label.rotation:
                    raise PlainEDAError(
                        "CAPTURE_SYMBOL_TEXT_PRESENTATION_UNSUPPORTED",
                        "Symbol text uses its font orientation and containing scene color.",
                        f"{group.name or 'group'}.labels",
                    )
        result.extend(
            (
                "set symbol_vectors {}",
                "set vectors [$symbol NewVectorsIter $status $::IterDefs_SYMBOL_VECTORS]",
                "set vector [$vectors NextVector $status]",
                'while {$vector ne "NULL"} {',
                " set sv [DboVectorToDboSymbolVector $vector]",
                " set vname [DboTclHelper_sMakeCString]",
                " $sv GetName $vname",
                ' set vkey "[DboTclHelper_sGetConstCharPtr $vname]|'
                "[DboSymbolVector_sGetLocationX $sv $status]|"
                '[DboSymbolVector_sGetLocationY $sv $status]"',
                " dict lappend symbol_vectors $vkey $sv",
                " set vector [$vectors NextVector $status]",
                "}",
                "delete_DboGraphicObjectVectorsIter $vectors",
            )
        )
        for group in grouped_labels:
            group_key = f"{group.name}|{coordinate(group.at.x)}|{coordinate(group.at.y)}"
            result.extend(
                (
                    f"if {{![dict exists $symbol_vectors {quoted(group_key)}]}} "
                    "{error SYMBOL_GROUP_MISSING}",
                    f"set group_list [dict get $symbol_vectors {quoted(group_key)}]",
                    "if {[llength $group_list] == 0} {error SYMBOL_GROUP_MISSING}",
                    "set sv [lindex $group_list 0]",
                    f"dict set symbol_vectors {quoted(group_key)} [lrange $group_list 1 end]",
                )
            )
            for label in group.labels:
                result.extend(
                    (
                        f"set text [$sv NewCommentText $status {cstring(label.content)} "
                        f"{bounds(label.bounds or (label.at, label.at))} "
                        f"{point(label.at)} {font(label.font)}]",
                        'if {$text eq "NULL" || [$status Failed]} '
                        "{error SYMBOL_TEXT_CREATE_FAILED}",
                        f"$text SetLocation {point(label.at)}",
                        f"$text SetHorizontalTextJustification {label.justification}",
                    )
                )
    result.extend(_bitmaps(view.images, directory))
    return result


def _bitmaps(images: tuple[Image, ...], directory: Path, *, page: bool = False) -> list[str]:
    result: list[str] = []
    owner, constructor = ("page", "NewGraphicBitMapInst") if page else ("symbol", "NewBitMap")
    for ordinal, image in enumerate(images):
        if page and image.asset.width == image.asset.height == 1:
            raise PlainEDAError(
                "CAPTURE_IMAGE_DIMENSIONS_UNSUPPORTED",
                "Capture cannot reliably persist a one-pixel Page bitmap.",
                f"{owner}.images[{ordinal}]",
            )
        if page and image.at != image.bounds[0]:
            raise PlainEDAError(
                "CAPTURE_IMAGE_PLACEMENT_UNSUPPORTED",
                "Capture Page images require their anchor at the first bounding corner.",
                f"{owner}.images[{ordinal}]",
            )
        # Native bitmap loading has a narrower path limit than Python. Short
        # operation-local aliases keep the full digest in canonical source and
        # reuse only exact bytes; separate views must never overwrite a bitmap.
        index = 0
        while True:
            asset = directory / f"bitmap{index}.bmp"
            if not asset.exists():
                asset.write_bytes(image.asset.content)
                break
            if asset.is_file() and asset.read_bytes() == image.asset.content:
                break
            index += 1
        result.extend(
            (
                "set dimension [DboTclHelper_sMakeCSize]",
                "set length [DboTclHelper_sMakeULong]",
                f"set dib [DboBitMap_sGetCBitmapDIB {quoted(asset.resolve())} $dimension $length]",
                'if {$dib eq "NULL"} {error SYMBOL_BITMAP_READ_FAILED}',
                *(("lappend page_bitmap_buffers $dib",) if page else ()),
                f"set bitmap [${owner} {constructor} $status "
                f"{bounds(image.bounds)} {point(image.at)} "
                "$dimension [DboTclHelper_sGetULong $length] $dib" + (" 0]" if page else "]"),
                'if {$bitmap eq "NULL" || [$status Failed]} {error SYMBOL_BITMAP_CREATE_FAILED}',
                # A Page instance can retain the DIB until the design is saved.
                # Its isolated runtime owns the buffer for the process lifetime.
                *(("DboBitMap_sDeleteCBitmapDIB $dib",) if not page else ()),
            )
        )
    return result
