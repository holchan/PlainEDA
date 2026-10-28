"""Closed test-preparation decoding, explicit recipe references and reopen judgment."""

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, table
from plaineda.core.values import Units, number
from plaineda.footprint.contacts import (
    SINGLE_USAGES,
    PadContext,
    Padstack,
    pad_slots,
    padstack_registry,
)
from plaineda.footprint.test_preparation import TestPreparation
from plaineda.native.allegro.contacts import DEFAULT_CONTEXT, coordinate, numeric, related
from plaineda.native.allegro.observation import Foreign, Observation
from plaineda.native.allegro.skill import string

FIELDS = (
    ("side", "enum", "layer", ("TOP", "BOTTOM", "EITHER")),
    ("method", "enum", "testMethod", ("SINGLE", "NODE", "FLOOD")),
    ("pin_type", "enum", "pinType", ("INPUT", "OUTPUT", "PIN", "VIA", "POINT")),
    ("allow_under_components", "bool", "allowUnderComp", ()),
    ("auto_insert", "bool", "autoInsert", ()),
    ("bare_board", "bool", "bareBoard", ()),
    ("direct_test", "bool", "directTest", ()),
    ("incremental", "bool", "executeInc", ()),
    ("replace_vias", "bool", "replaceVias", ()),
    ("unused_pins", "bool", "unusedPins", ()),
    ("minimum_spacing", "length", "minTestSpacing", ()),
    ("displacement.minimum", "length", "minTestDisplacement", ()),
    ("displacement.maximum", "length", "maxTestDisplacement", ()),
    ("grid.x_spacing", "length", "testGridX", ()),
    ("grid.y_spacing", "length", "testGridY", ()),
    ("probes.pad_type", "enum", "testPadType", ("SMD", "THROUGH", "EITHER")),
    ("probes.minimum_size", "length", "minPadSize", ()),
    ("probes.padstack", "reference", "testPad", ()),
    ("probes.via", "reference", "testVia", ()),
    ("labels.alphabetical", "bool", "alpha", ()),
    ("labels.visible", "bool", "displayText", ()),
    ("labels.offset_x", "length", "textOffsetX", ()),
    ("labels.offset_y", "length", "textOffsetY", ()),
    ("labels.rotation", "int", "textRotation", ()),
)


def _leaf(source: Table, path: str) -> Value | None:
    owner, separator, child = path.partition(".")
    value = source.get(owner)
    return (
        _leaf(table(value), child)
        if separator and value is not None
        else (None if separator else value)
    )


def _put(source: Table, path: str, value: Value) -> Table:
    owner, separator, child = path.partition(".")
    return source.with_field(
        owner, _put(table(source.get(owner, Table())), child, value) if separator else value
    )


def _reference(
    value: object,
    handle: object,
    observed: Observation,
    padstacks: tuple[Padstack, ...],
    path: str,
) -> str:
    if value is None and handle is None:
        return ""
    if not isinstance(value, str) or not value or not isinstance(handle, Foreign):
        raise PlainEDAError(
            "NATIVE_TEST_PADSTACK_UNCLASSIFIED",
            "Test padstack name and database handle disagree.",
            "test_preparation." + path,
        )
    candidates = related(observed.object(observed.root).attributes.get("padstacks"), observed)
    native = next((item for item in candidates if item.locator == handle.representation), None)
    native_name = native.attributes.get("name") if native is not None else None
    if not isinstance(native_name, str) or native_name.casefold() != value.casefold():
        raise PlainEDAError(
            "NATIVE_TEST_PADSTACK_UNCLASSIFIED",
            "Test padstack is not its named database recipe.",
            "test_preparation." + path,
        )
    recipes = [recipe for recipe in padstacks if recipe.name.casefold() == value.casefold()]
    if len(recipes) != 1:
        raise PlainEDAError(
            "PADSTACK_REFERENCE_UNRESOLVED",
            "Test padstack has no unique canonical recipe.",
            "test_preparation." + path,
        )
    return recipes[0].id.value


def read(
    observed: Observation,
    units: Units,
    padstacks: tuple[Padstack, ...] = (),
) -> TestPreparation:
    native = dict(observed.parameters).get("testprep")
    expected = {"objType", "testPadDB", "testViaDB", *(name for _, _, name, _ in FIELDS)}
    # The characterized S010 record says artwork; the vendor table says testprep.
    # Classify the actual record rather than silently replacing its header.
    if (
        native is None
        or len(native.entries) != len(expected)
        or {key for key, _ in native.entries} != expected
        or native.get("objType") != "artwork"
    ):
        raise PlainEDAError(
            "NATIVE_PARAMETER_UNCLASSIFIED",
            "Missing or unclassified test-preparation fields.",
            "test_preparation",
        )
    source = Table()
    for path, kind, name, choices in FIELDS:
        value = native.get(name)
        location = "test_preparation." + path
        if kind == "bool":
            if value is not True and value is not None:
                raise PlainEDAError(
                    "NATIVE_PARAMETER_UNAVAILABLE", "Invalid test Boolean.", location
                )
            decoded = value is True
        elif kind == "enum":
            if not isinstance(value, str) or value.upper() not in choices or value != value.lower():
                raise PlainEDAError(
                    "NATIVE_PARAMETER_UNAVAILABLE", "Unknown test selection.", location
                )
            decoded = value.upper()
        elif kind == "int":
            if type(value) is not int or value not in {0, 90, 180, 270}:
                raise PlainEDAError(
                    "NATIVE_PARAMETER_UNAVAILABLE", "Invalid test-label angle.", location
                )
            decoded = value
        elif kind == "reference":
            decoded = _reference(value, native.get(name + "DB"), observed, padstacks, path)
        else:
            decoded = numeric(value, units)
        source = _put(source, path, decoded)
    from plaineda.footprint.parameters import Settings

    result = Settings.read(Settings(test_preparation=TestPreparation.read(source)).document())
    assert result.test_preparation is not None
    if result.test_preparation.probes is not None:
        result.test_preparation.probes.validate_context(padstacks)
    return result.test_preparation


def _eligibility(
    value: TestPreparation,
    padstacks: tuple[Padstack, ...],
    context: PadContext,
) -> list[str]:
    probes = value.probes
    if probes is None:
        return []
    recipes = padstack_registry(padstacks)
    guards: list[str] = []
    for path, choice, forbidden in (
        ("padstack", probes.padstack, "THROUGH"),
        ("via", probes.via, "SMD"),
    ):
        if choice is None or choice.id is None:
            continue
        location = "test_preparation.probes." + path
        if probes.pad_type == forbidden:
            raise PlainEDAError(
                "NATIVE_CAPABILITY_UNAVAILABLE",
                "Selected probe is inactive for this pad type.",
                location,
            )
        if probes.pad_type is None:
            guards.extend(
                [
                    f"(when (eq pedaParameter->testPadType '{forbidden.lower()})",
                    f' (pedaFail "NATIVE_CAPABILITY_UNAVAILABLE" {string(location)}',
                    ' "Selected probe is inactive for the inherited pad type."))',
                ]
            )
        recipe = recipes[choice.id.value]
        if path == "padstack" and recipe.usage not in SINGLE_USAGES:
            raise PlainEDAError(
                "NATIVE_CAPABILITY_UNAVAILABLE",
                "This test-pad route requires an SMD recipe.",
                location,
            )
        physical = {
            layer
            for layer, category, pad in pad_slots(recipe, context)
            if category == "REGULAR" and pad is not None
        }
        top, bottom = context.conductors[0].upper(), context.conductors[-1].upper()
        allowed = [
            side
            for side, layers in (("TOP", {top}), ("BOTTOM", {bottom}), ("EITHER", {top, bottom}))
            if layers <= physical
        ]
        if path == "via" and "EITHER" not in allowed:
            raise PlainEDAError(
                "INVALID_TEST_PADSTACK",
                "Test via needs regular pads on both outer conductors.",
                location,
            )
        if path == "padstack":
            if value.side is not None and value.side not in allowed:
                raise PlainEDAError(
                    "INVALID_TEST_PADSTACK",
                    "Test pad does not cover the selected probe side.",
                    location,
                )
            if value.side is None:
                options = " ".join(side.lower() for side in allowed)
                guards.extend(
                    [
                        f"(unless (member pedaParameter->layer '({options}))",
                        f' (pedaFail "INVALID_TEST_PADSTACK" {string(location)}',
                        ' "Test pad does not cover the inherited probe side."))',
                    ]
                )
    return guards


def plan(
    value: TestPreparation | None,
    units: Units,
    padstacks: tuple[Padstack, ...] = (),
    context: PadContext = DEFAULT_CONTEXT,
) -> list[str]:
    if value is None:
        return []
    from plaineda.footprint.parameters import Settings

    Settings.read(Settings(test_preparation=value).document())
    if value.unused_pins is True:
        raise PlainEDAError(
            "NATIVE_CAPABILITY_UNAVAILABLE",
            "Enabled unused-pin testing needs a faithful write route.",
            "test_preparation.unused_pins",
        )
    if value.probes is not None:
        value.probes.validate_context(padstacks)
    recipes = padstack_registry(padstacks)
    encoded_fields: dict[str, str] = {}
    updates: list[str] = []
    for path, kind, name, _ in FIELDS:
        item = _leaf(value.document(), path)
        if item is None:
            continue
        if kind == "reference":
            assert isinstance(item, str)
            encoded = string(recipes[item].name) if item else "nil"
        elif kind == "enum":
            assert isinstance(item, str)
            encoded = "'" + item.lower()
        elif kind == "bool":
            encoded = "t" if item else "nil"
        elif kind == "int":
            encoded = str(int(number(item)))
        else:
            encoded = coordinate(number(item), units)
            if "." not in encoded:
                encoded += ".0"
        encoded_fields[name] = encoded
        updates.extend(
            [
                f"(unless (equal pedaParameter->{name} {encoded})",
                f" pedaParameter->{name} = {encoded}",
                " (setq pedaParameterDirty t))",
            ]
        )
    if not updates:
        return []
    guards = _eligibility(value, padstacks, context)
    if "minTestDisplacement" in encoded_fields or "maxTestDisplacement" in encoded_fields:
        lower = encoded_fields.get("minTestDisplacement", "pedaParameter->minTestDisplacement")
        upper = encoded_fields.get("maxTestDisplacement", "pedaParameter->maxTestDisplacement")
        guards.extend(
            [
                f"(when ({lower} > {upper})",
                ' (pedaFail "INVALID_TEST_DISPLACEMENT" "test_preparation.displacement"',
                ' "Inherited test displacement minimum exceeds maximum."))',
            ]
        )
    return [
        '(setq pedaParameter (axlGetParam "testprep"))',
        '(unless pedaParameter (pedaFail "NATIVE_CAPABILITY_UNAVAILABLE" "test_preparation"',
        ' "This Allegro product does not provide test-preparation parameters."))',
        "(setq pedaParameterDirty nil)",
        *guards,
        *updates,
        "(when pedaParameterDirty (unless (axlSetParam pedaParameter)",
        ' (error "TEST_PREPARATION_WRITE_FAILED")))',
    ]


def verify(
    value: TestPreparation | None,
    observed: Observation,
    units: Units,
    padstacks: tuple[Padstack, ...] = (),
) -> None:
    if value is None:
        return
    expected, actual = value.document(), read(observed, units, padstacks).document()
    for path, kind, _, _ in FIELDS:
        requested = _leaf(expected, path)
        persisted = _leaf(actual, path)
        if kind == "reference" and requested is not None:
            registry = padstack_registry(padstacks)
            if not isinstance(requested, str) or not isinstance(persisted, str):
                raise PlainEDAError(
                    "NATIVE_PARAMETER_MISMATCH", "A padstack reference requires text."
                )
            requested = registry[requested].name if requested else ""
            persisted = registry[persisted].name if persisted else ""
        if requested is not None and requested != persisted:
            raise PlainEDAError(
                "NATIVE_PARAMETER_MISMATCH",
                "Persisted test-preparation preference differs.",
                "test_preparation." + path,
            )
