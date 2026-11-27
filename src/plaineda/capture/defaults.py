"""Typed Capture collection and page defaults shared by public domain engines."""

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, Value, freeze, sequence, table, text
from plaineda.symbol.model import (
    Font,
    boolean,
    fields,
    font_data,
    font_from_data,
    integer,
    point,
)

_PAGE_RECORD = table(
    freeze(
        {
            "ANSIGridRefs": 0,
            "BorderDisplayed": 1,
            "BorderPrinted": 1,
            "GridRefDisplayed": 0,
            "GridRefPrinted": 0,
            "HorizontalLabelCount": 0,
            "HorizontalLabelIsAscending": 1,
            "HorizontalLabelIsChar": 1,
            "HorizontalLabelWidth": 0,
            "IsMetric": 0,
            "PinToPin": 100,
            "TitleBlockDisplayed": 0,
            "TitleBlockPrinted": 0,
            "VerticalLabelCount": 0,
            "VerticalLabelIsAscending": 1,
            "VerticalLabelIsChar": 1,
            "VerticalLabelWidth": 0,
        }
    )
)

PAGE = table(
    freeze(
        {
            "border_visible": 1,
            "color": 48,
            "font": font_data(Font(height=8)),
            "grid_references_visible": 0,
            "height": 0,
            "horizontal_ascending": 1,
            "horizontal_char": 1,
            "horizontal_count": 0,
            "horizontal_separator_width": 0,
            "horizontal_style": 0,
            "horizontal_visible": 0,
            "horizontal_width": 0,
            "inner_margin": [0, 0],
            "inner_style": 0,
            "inner_visible": 0,
            "inner_width": 0,
            "label_color": 48,
            "metric": 0,
            "outer_margin": [0, 0],
            "outer_style": 0,
            "outer_visible": 1,
            "outer_width": 0,
            "paper_size": "",
            "pin_spacing": 100,
            "titleblock_visible": 0,
            "vertical_ascending": 1,
            "vertical_char": 1,
            "vertical_count": 0,
            "vertical_separator_width": 0,
            "vertical_style": 0,
            "vertical_visible": 0,
            "vertical_width": 0,
            "width": 0,
        }
    )
)

_PAGE_TEXT_FIELDS = frozenset({"paper_size"})
_PAGE_POINT_FIELDS = frozenset({"inner_margin", "outer_margin"})
_PAGE_FONT_FIELDS = frozenset({"font", "label_font"})


def validate_page_settings(settings: Table) -> None:
    """Validate the public PageSettings fields without importing the native adapter."""
    settings = table(settings, "Page.settings")
    fields(settings, {key for key, _ in PAGE.entries}, "Page.settings")
    for key, value in settings.entries:
        location = f"Page.settings.{key}"
        if key in _PAGE_TEXT_FIELDS:
            text(value, location)
        elif key in _PAGE_POINT_FIELDS:
            point(value)
        elif key in _PAGE_FONT_FIELDS:
            font_from_data(table(value, location))
        else:
            integer(value, location)


def collection(domain: str) -> Table:
    if domain not in {"symbol", "schematic"}:
        raise PlainEDAError("INVALID_DEFAULT_CONTEXT", "Select Symbol or Schematic defaults.")
    return Table(
        (
            ("drawn_primitive", False),
            (
                "field_mappings",
                tuple(Table((("index", index), ("value", ""))) for index in range(1, 9)),
            ),
            (
                "fonts",
                tuple(
                    Table((("index", index), ("style", font_data(Font(height=8)))))
                    for index in range(24)
                ),
            ),
            ("page", _PAGE_RECORD),
            ("placed_primitive", domain == "schematic"),
        )
    )


def _indexed(
    base: tuple[Value, ...],
    overrides: tuple[Value, ...],
    *,
    value_field: str,
    location: str,
) -> tuple[Value, ...]:
    values = {integer(table(row).require("index")): table(row) for row in base}
    seen: set[int] = set()
    for ordinal, raw in enumerate(overrides):
        row_location = f"{location}[{ordinal}]"
        row = table(raw, row_location)
        index = integer(row.require("index"), f"{row_location}.index")
        if (
            index in seen
            or index not in values
            or {key for key, _ in row.entries} != {"index", value_field}
        ):
            raise PlainEDAError(
                "INVALID_DEFAULT_OVERRIDE", "Invalid default slot.", f"{row_location}.index={index}"
            )
        value_location = f"{row_location}.{value_field}"
        if value_field == "style":
            try:
                font_from_data(table(row.require(value_field), value_location))
            except PlainEDAError as exc:
                diagnostic = exc.diagnostic
                raise PlainEDAError(
                    diagnostic.code,
                    diagnostic.message,
                    diagnostic.location or value_location,
                    diagnostic.remedy,
                    diagnostic.report_path,
                ) from exc
        else:
            text(row.require(value_field), value_location)
        seen.add(index)
        values[index] = row
    return tuple(values[index] for index in sorted(values))


def effective(document: Table, domain: str) -> Table:
    base = collection(domain)
    location = f"{domain}.defaults"
    fields(document, {key for key, _ in base.entries}, location)
    result = base
    for key, value in document.entries:
        if key in {"fonts", "field_mappings"}:
            value = _indexed(
                sequence(base.require(key)),
                sequence(value, f"{location}.{key}"),
                value_field="style" if key == "fonts" else "value",
                location=f"{location}.{key}",
            )
        elif key == "page":
            page = table(value, f"{location}.page")
            fields(page, {key for key, _ in _PAGE_RECORD.entries}, f"{location}.page")
            for name, item in page.entries:
                integer(item, f"{location}.page.{name}")
            value = Table(
                tuple(sorted({**dict(_PAGE_RECORD.entries), **dict(page.entries)}.items()))
            )
        else:
            boolean(value, f"{location}.{key}")
        result = result.with_field(key, value)
    return result


def sparse(document: Table, domain: str) -> Table:
    base = collection(domain)
    result = Table()
    for key, value in document.entries:
        if key in {"fonts", "field_mappings"}:
            baseline = {
                table(row).require("index"): table(row) for row in sequence(base.require(key))
            }
            value = tuple(
                row
                for row in sequence(value)
                if table(row) != baseline.get(table(row).require("index"))
            )
            if not value:
                continue
        elif key == "page":
            value = Table(
                tuple(
                    (name, item)
                    for name, item in table(value).entries
                    if item != _PAGE_RECORD.get(name)
                )
            )
            if not value.entries:
                continue
        if value != base.get(key):
            result = result.with_field(key, value)
    return result


def page_state(document: Table) -> Table:
    validate_page_settings(document)
    return Table(tuple((key, value) for key, value in document.entries if value != PAGE.get(key)))


def effective_page(document: Table) -> Table:
    result = Table(tuple(sorted({**dict(PAGE.entries), **dict(document.entries)}.items())))
    validate_page_settings(result)
    return result
