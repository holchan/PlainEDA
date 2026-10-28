"""Translate exact layer appearance through the public color and parameter APIs."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, load, table
from plaineda.footprint.display import LayerStyle, Palette, layer_name
from plaineda.footprint.parameters import Display
from plaineda.native.allegro.observation import Fields, NativeValue, Observation
from plaineda.native.allegro.skill import literal, string

type Presence = tuple[tuple[str, tuple[str, ...]], ...]


@dataclass(frozen=True)
class Profile:
    palette: Palette
    layers: tuple[tuple[str, LayerStyle], ...]
    patterns: int

    def style(self, name: str) -> LayerStyle:
        return next((style for key, style in self.layers if key == name), LayerStyle(24, 0, True))


@dataclass(frozen=True)
class LayerGroup:
    name: str
    members: tuple[str, ...]
    custom: tuple[str, ...]


@lru_cache(maxsize=1)
def profile() -> Profile:
    document = load(Path(__file__).parent / "profiles/layer-display-25.1.toml")
    if document.get("schema") != "plaineda/allegro-layer-defaults/1":
        raise PlainEDAError("INVALID_LAYER_PROFILE", "Invalid layer appearance profile.")
    colors, patterns = document.require("color_count"), document.require("pattern_count")
    palette = Palette.read(table(document.require("palette")))
    if type(colors) is not int or colors != len(palette.colors) or type(patterns) is not int:
        raise PlainEDAError("INVALID_LAYER_PROFILE", "Invalid profile palette dimensions.")
    assert isinstance(patterns, int)
    layers = tuple(
        (name, LayerStyle.read(table(raw)))
        for name, raw in table(document.require("layers")).entries
    )
    if any(
        style.color is None or style.pattern is None or style.visible is None for _, style in layers
    ):
        raise PlainEDAError("INVALID_LAYER_PROFILE", "Profile styles must be complete.")
    return Profile(palette, layers, patterns)


def _rgb(value: NativeValue) -> tuple[int, int, int]:
    if (
        not isinstance(value, tuple)
        or len(value) != 3
        or any(type(channel) is not int or not 0 <= channel <= 255 for channel in value)
    ):
        raise PlainEDAError("NATIVE_PALETTE_INVALID", "A native RGB color is malformed.")
    red, green, blue = value
    assert isinstance(red, int) and isinstance(green, int) and isinstance(blue, int)
    return red, green, blue


def palette(observation: Observation) -> Palette | None:
    """Old modeled observations may lack this inventory; the preservation audit rejects it."""
    raw = dict(observation.inventory).get("layer_palette")
    if raw is None:
        return None
    if not isinstance(raw, tuple) or len(raw) != 4:
        raise PlainEDAError("NATIVE_PALETTE_INVALID", "Palette acquisition is incomplete.")
    background, colors, count, patterns = raw
    if (
        not isinstance(colors, tuple)
        or type(count) is not int
        or len(colors) != count
        or count != len(profile().palette.colors)
        or type(patterns) is not int
        or patterns != profile().patterns
    ):
        raise PlainEDAError("NATIVE_PALETTE_INVALID", "Unexpected palette or pattern dimensions.")
    return Palette(_rgb(background), tuple(_rgb(color) for color in colors))


def records(observation: Observation) -> tuple[tuple[str, Fields], ...]:
    result: list[tuple[str, Fields]] = []
    for name, fields in observation.parameters:
        if "/paramLayer:" not in name:
            continue
        group, _, child = name.partition("/paramLayer:")
        if (
            not group.startswith("paramLayerGroup:")
            or fields.get("objType") != "paramLayer"
            or fields.get("parentName") != group.removeprefix("paramLayerGroup:")
            or fields.get("name") != child
        ):
            raise PlainEDAError(
                "NATIVE_LAYER_STATE_INVALID", "Layer identity fields disagree.", name
            )
        result.append((group.removeprefix("paramLayerGroup:") + "/" + child, fields))
    if len({name.casefold() for name, _ in result}) != len(result):
        raise PlainEDAError("NATIVE_LAYER_STATE_INVALID", "Duplicate layer appearance record.")
    return tuple(sorted(result))


def inventory(observation: Observation) -> tuple[LayerGroup, ...]:
    """Bind complete class, group and leaf acquisition before interpreting any defaults."""
    raw = dict(observation.inventory).get("layers")
    if not isinstance(raw, tuple):
        raise PlainEDAError(
            "NATIVE_LAYER_INVENTORY_INVALID", "Complete layer inventory is missing."
        )
    groups: list[LayerGroup] = []
    for row in raw:
        if not isinstance(row, tuple) or len(row) != 3 or not isinstance(row[0], str):
            raise PlainEDAError(
                "NATIVE_LAYER_INVENTORY_INVALID", "Malformed layer class inventory."
            )
        name, members, custom = row
        assert isinstance(name, str)
        layer_name(name + "/x")
        members = () if members is None else members
        custom = () if custom is None else custom
        if (
            not isinstance(members, tuple)
            or any(not isinstance(item, str) for item in members)
            or not isinstance(custom, tuple)
            or any(not isinstance(item, str) for item in custom)
        ):
            raise PlainEDAError("NATIVE_LAYER_INVENTORY_INVALID", "Malformed subclass inventory.")
        children = tuple(item for item in members if isinstance(item, str))
        authored = tuple(item for item in custom if isinstance(item, str))
        if (
            len({item.casefold() for item in children}) != len(children)
            or len({item.casefold() for item in authored}) != len(authored)
            or not set(authored) <= set(children)
        ):
            raise PlainEDAError("NATIVE_LAYER_INVENTORY_INVALID", "Invalid subclass membership.")
        for child in children:
            layer_name(name + "/" + child)
        groups.append(LayerGroup(name, children, authored))
    if len({group.name.casefold() for group in groups}) != len(groups):
        raise PlainEDAError("NATIVE_LAYER_INVENTORY_INVALID", "Duplicate layer class.")
    parameters = dict(observation.parameters)
    root = parameters.get("paramLayerGroup")
    if (
        root is None
        or len([name for name, _ in observation.parameters if name == "paramLayerGroup"]) != 1
        or frozenset(name for name, _ in root.entries)
        != frozenset({"objType", "nChildren", "groupMembers"})
        or root.get("objType") != "paramLayerGroup"
        or type(root.get("nChildren")) is not int
        or root.get("nChildren") != len(groups)
        or root.get("groupMembers") != (tuple(group.name for group in groups) or None)
    ):
        raise PlainEDAError(
            "NATIVE_LAYER_INVENTORY_INVALID", "Root layer-class membership differs."
        )
    named = tuple(name for name, _ in observation.parameters if name.startswith("paramLayerGroup:"))
    expected = {
        name
        for group in groups
        for name in (
            "paramLayerGroup:" + group.name,
            *(
                "paramLayerGroup:" + group.name + "/paramLayer:" + member
                for member in group.members
            ),
        )
    }
    if len(set(named)) != len(named) or set(named) != expected:
        raise PlainEDAError(
            "NATIVE_LAYER_INVENTORY_INVALID", "Class/group/leaf acquisition differs."
        )
    if {name for name, _ in records(observation)} != {
        group.name + "/" + child for group in groups for child in group.members
    }:
        raise PlainEDAError(
            "NATIVE_LAYER_INVENTORY_INVALID", "Layer identities differ from inventory."
        )
    for group in groups:
        fields = parameters["paramLayerGroup:" + group.name]
        if (
            fields.get("objType") != "paramLayerGroup"
            or fields.get("name") != group.name
            or type(fields.get("nChildren")) is not int
            or fields.get("nChildren") != len(group.members)
            or fields.get("groupMembers") != (group.members or None)
        ):
            raise PlainEDAError("NATIVE_LAYER_INVENTORY_INVALID", "Group membership differs.")
    return tuple(groups)


def style(fields: Fields) -> LayerStyle:
    color, pattern, visible = fields.get("color"), fields.get("pattern"), fields.get("visible")
    if (
        type(color) is not int
        or not 0 <= color <= len(profile().palette.colors)
        or type(pattern) is not int
        or not 0 <= pattern < profile().patterns
        or visible is not True
        and visible is not None
    ):
        raise PlainEDAError("NATIVE_LAYER_STATE_INVALID", "Invalid color, pattern or visibility.")
    assert isinstance(color, int) and isinstance(pattern, int)
    return LayerStyle(color, pattern, visible is True)


def read(
    observation: Observation, *, presence: Presence = (), palette_present: bool = False
) -> Display:
    if (
        "layers" in dict(observation.inventory)
        or "layer_palette" in dict(observation.inventory)
        or any(name.startswith("paramLayerGroup:") for name, _ in observation.parameters)
    ):
        inventory(observation)
    configured = dict(presence)
    if len(configured) != len(presence):
        raise PlainEDAError("NATIVE_LAYER_STATE_INVALID", "Duplicate appearance presence key.")
    found: set[str] = set()
    layers: list[tuple[str, LayerStyle]] = []
    for name, fields in records(observation):
        found.add(name)
        actual, default = style(fields), profile().style(name)
        names = configured.get(name, ())
        if len(set(names)) != len(names) or set(names) - {"color", "pattern", "visible"}:
            raise PlainEDAError("NATIVE_LAYER_STATE_INVALID", "Unknown appearance presence key.")
        kept = {
            key: value
            for key, value, fallback in (
                ("color", actual.color, default.color),
                ("pattern", actual.pattern, default.pattern),
                ("visible", actual.visible, default.visible),
            )
            if key in names or value != fallback
        }
        if kept:
            layers.append((name, LayerStyle.read(table_from_style(kept))))
    if set(configured) - found:
        raise PlainEDAError(
            "NATIVE_LAYER_STATE_INVALID", "Appearance presence names a missing layer."
        )
    colors = palette(observation)
    if palette_present and colors is None:
        raise PlainEDAError("NATIVE_PALETTE_INVALID", "Explicit palette acquisition is missing.")
    return Display(
        layers=tuple(layers),
        palette=colors if palette_present or colors != profile().palette else None,
    )


def table_from_style(values: dict[str, int | bool | None]) -> Table:
    from plaineda.core.document import freeze

    return table(freeze(values))


def presence(display: Display) -> Presence:
    """Only equal-to-default presence is unavailable from live native values."""
    result: list[tuple[str, tuple[str, ...]]] = []
    for name, value in sorted(display.layers):
        default = profile().style(name)
        fields = tuple(
            key
            for key, actual, fallback in (
                ("color", value.color, default.color),
                ("pattern", value.pattern, default.pattern),
                ("visible", value.visible, default.visible),
            )
            if actual is not None and actual == fallback
        )
        if fields:
            result.append((name, fields))
    return tuple(result)


def palette_presence(display: Display) -> bool:
    return display.palette is not None and display.palette == profile().palette


def plan(display: Display) -> list[str]:
    selected = profile()
    colors = display.palette or selected.palette
    if len(colors.colors) != len(selected.palette.colors):
        raise PlainEDAError("NATIVE_PALETTE_UNSUPPORTED", "This profile needs 192 palette entries.")
    for name, value in display.layers:
        if value.color is not None and value.color > len(colors.colors):
            raise PlainEDAError(
                "NATIVE_PALETTE_UNSUPPORTED", "Layer color index is unavailable.", name
            )
        if value.pattern is not None and value.pattern >= selected.patterns:
            raise PlainEDAError("NATIVE_PATTERN_UNSUPPORTED", "Layer pattern is unavailable.", name)
    lines = [
        "; axlColorGet/Set, axlLayerGet/Set: public SKILL reference pages of the same names.",
        f"(unless (equal (axlColorGet 'count) {len(colors.colors)}) "
        '(error "PALETTE_PROFILE_MISMATCH"))',
        f"(unless (equal (axlColorGet 'pattern) {selected.patterns}) "
        '(error "PATTERN_PROFILE_MISMATCH"))',
        f"(unless (axlColorSet 'background {literal(colors.background)}) "
        '(error "PALETTE_BACKGROUND_WRITE_FAILED"))',
        f'(unless (axlColorSet \'all {literal(colors.colors)}) (error "PALETTE_WRITE_FAILED"))',
        '(setq pedaLayerDefaults (makeTable "plaineda_layer_defaults" nil))',
    ]
    effective = dict(selected.layers)
    for name, override in display.layers:
        default = selected.style(name)
        effective[name] = LayerStyle(
            default.color if override.color is None else override.color,
            default.pattern if override.pattern is None else override.pattern,
            default.visible if override.visible is None else override.visible,
        )
    for name, value in sorted(effective.items()):
        lines.append(
            f"(setarray pedaLayerDefaults {string(name)} "
            f"{literal((value.color, value.pattern, value.visible))})"
        )
    lines.extend(
        [
            "(foreach pedaClass (axlClasses)",
            " (foreach pedaSubclass (axlSubclasses pedaClass)",
            '  (let ((pedaName (strcat pedaClass "/" pedaSubclass)) '
            "(pedaStyle nil) (pedaLayer nil))",
            "   (setq pedaStyle (or (arrayref pedaLayerDefaults pedaName) (list 24 0 t)))",
            "   (setq pedaLayer (axlLayerGet pedaName))",
            '   (unless pedaLayer (error "LAYER_APPEARANCE_TARGET_MISSING"))',
            "   pedaLayer->visible = t",
            '   (unless (axlLayerSet pedaLayer) (error "LAYER_VISIBILITY_WRITE_FAILED"))',
            "   (setq pedaLayer (axlLayerGet pedaName))",
            "   pedaLayer->color = (car pedaStyle)",
            '   (unless (axlLayerSet pedaLayer) (error "LAYER_COLOR_WRITE_FAILED"))',
            "   (setq pedaLayer (axlLayerGet pedaName))",
            "   pedaLayer->pattern = (cadr pedaStyle)",
            '   (unless (axlLayerSet pedaLayer) (error "LAYER_PATTERN_WRITE_FAILED"))',
            "   (setq pedaLayer (axlLayerGet pedaName))",
            "   pedaLayer->visible = (caddr pedaStyle)",
            '   (unless (axlLayerSet pedaLayer) (error "LAYER_VISIBILITY_WRITE_FAILED"))',
            "  )))",
            "(axlVisibleUpdate t)",
        ]
    )
    for name, _ in display.layers:
        lines.append(
            f'(unless (axlLayerGet {string(name)}) (error "LAYER_APPEARANCE_TARGET_MISSING"))'
        )
    return lines


def verify(display: Display, observation: Observation) -> None:
    inventory(observation)
    actual = dict(records(observation))
    if palette(observation) != (display.palette or profile().palette):
        raise PlainEDAError("NATIVE_PALETTE_MISMATCH", "The saved palette differs.")
    overrides = dict(display.layers)
    if set(overrides) - set(actual):
        raise PlainEDAError("NATIVE_LAYER_STATE_MISMATCH", "An appearance target is missing.")
    for name, fields in actual.items():
        default = profile().style(name)
        override = overrides.get(name, LayerStyle())
        expected = LayerStyle(
            default.color if override.color is None else override.color,
            default.pattern if override.pattern is None else override.pattern,
            default.visible if override.visible is None else override.visible,
        )
        if style(fields) != expected:
            raise PlainEDAError("NATIVE_LAYER_STATE_MISMATCH", "Saved appearance differs.", name)
