"""Convert the typed dimensions owned by one resolved Footprint source set."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal

from plaineda.core.constraints import RuleType, convert_cset_lengths
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import Table, freeze, table
from plaineda.core.values import (
    LengthConversion,
    QuantizationPolicy,
    Units,
    convert_length,
    number,
)
from plaineda.footprint.artwork import (
    Arc,
    Artwork,
    Circle,
    Cubic,
    Entity,
    convert_artwork_units,
)
from plaineda.footprint.constraints import (
    Constraints,
    cset_catalog,
)
from plaineda.footprint.constraints import (
    Definition as LegacyConstraintDefinition,
)
from plaineda.footprint.constraints import (
    Value as LegacyConstraintValue,
)
from plaineda.footprint.contacts import (
    convert_contact_units,
    pin_source_reference,
    via_source_reference,
)
from plaineda.footprint.land_contact import check_land_separation
from plaineda.footprint.masters import PadMaster
from plaineda.footprint.materials import convert_material_units
from plaineda.footprint.parameters import convert_parameter_units
from plaineda.footprint.properties import Assignment, Definition
from plaineda.footprint.sources import Sources
from plaineda.footprint.step import convert_step_units
from plaineda.footprint.technology import convert_technology_units
from plaineda.footprint.text import TextReference, convert_font_style_units, convert_text_units


@dataclass(frozen=True)
class ConvertedFootprint:
    sources: Sources
    report: tuple[LengthConversion, ...]

    def report_document(self, source: Units, target: Units) -> Table:
        rows = tuple(
            table(
                freeze(
                    {
                        "owner": item.owner,
                        "field": item.field,
                        "observed": item.observed,
                        "observed_unit": item.observed_units.name,
                        "emitted": item.emitted,
                        "emitted_unit": item.emitted_units.name,
                        "difference_mm": item.difference_mm,
                        "count": item.count,
                        "quantized": item.quantized,
                        "quantization_rounding": item.quantization_rounding or "",
                        "quantization_evidence": item.quantization_evidence or "",
                    }
                )
            )
            for item in self.report
        )
        return table(
            freeze(
                {
                    "schema": "plaineda/length-conversion-report/1",
                    "source_units": source.name,
                    "source_accuracy": source.accuracy,
                    "target_units": target.name,
                    "target_accuracy": target.accuracy,
                    "converted_fields": len(rows),
                    "quantized_fields": sum(item.quantized for item in self.report),
                    "conversions": rows,
                }
            )
        )


def _artwork_length_fields(
    artwork: Artwork, definitions: tuple[Definition, ...]
) -> tuple[tuple[str, str], ...]:
    dimension_types = {"DESIGN_UNITS", "ALTITUDE", "DISTANCE", "LAYER_THICKNESS"}
    by_name = {item.name.casefold(): item for item in definitions}
    fields: list[tuple[str, str]] = []
    for occurrence, entity in enumerate(artwork.entities):
        entity_key = entity.id.value if entity.id is not None else f"entities[{occurrence}]"
        paths = {"width"}
        if isinstance(entity.geometry, Circle):
            paths.update(("geometry.center.x", "geometry.center.y", "geometry.radius"))
        else:
            for index, segment in enumerate(entity.geometry.segments):
                prefix = f"geometry.segments[{index}]"
                paths.update(
                    f"{prefix}.{endpoint}.{axis}"
                    for endpoint in ("start", "end")
                    for axis in ("x", "y")
                )
                if isinstance(segment, Arc):
                    paths.update(f"{prefix}.center.{axis}" for axis in ("x", "y"))
                elif isinstance(segment, Cubic):
                    paths.update(
                        f"{prefix}.{control}.{axis}"
                        for control in ("control1", "control2")
                        for axis in ("x", "y")
                    )
            paths.update(f"segment_widths[{index}]" for index in range(len(entity.segment_widths)))
        paths.update(
            f"properties[{name}]"
            for name, _ in entity.properties.entries
            if (definition := by_name.get(name.casefold())) is not None
            and definition.data_type in dimension_types
        )
        fields.extend((entity_key, path) for path in paths)
    return tuple(fields)


def convert_sources_units(
    sources: Sources,
    target: Units,
    *,
    policies: Mapping[tuple[str, str], QuantizationPolicy] | None = None,
    default_quantization: QuantizationPolicy | None = None,
) -> ConvertedFootprint:
    """Convert every currently classified typed Footprint length owner.

    ``policies`` uses exact ``(owner, field)`` locations. It never grants a
    policy to a different owner or field. Owners without a typed conversion
    route are refused when their value is dimensioned and not classified.
    """
    source = sources.units
    selected = dict(policies or {})
    if source == target:
        if selected:
            owner, field = sorted(selected)[0]
            raise PlainEDAError(
                "UNUSED_QUANTIZATION_POLICY",
                "A quantization policy is unnecessary when units and accuracy do not change.",
                f"{owner}.{field}",
            )
        return ConvertedFootprint(sources, ())
    used: set[tuple[str, str]] = set()
    report: list[LengthConversion] = []

    def subset(
        predicate: Callable[[tuple[str, str]], bool],
    ) -> dict[tuple[str, str], QuantizationPolicy]:
        return {key: value for key, value in selected.items() if predicate(key)}

    def use(keys: set[tuple[str, str]]) -> None:
        used.update(keys)

    # Design extents are the one dimensional table in the design root.
    extents = table(sources.design.require("extents"))
    for field in ("min_x", "min_y", "max_x", "max_y"):
        location = "extents." + field
        key = ("design", location)
        policy = selected.get(key, default_quantization)
        if key in selected:
            used.add(key)
        change = convert_length(
            number(extents.require(field)),
            source,
            target,
            owner="design",
            field=location,
            quantization=policy,
        )
        report.append(change)
        extents = extents.with_field(field, change.emitted)
    design = (
        sources.design.with_field("extents", extents)
        .with_field("units", target.name)
        .with_field("accuracy", target.accuracy)
    )

    technology_policies = subset(lambda key: key[0].startswith("technology.stackup["))
    technology, changes = convert_technology_units(
        sources.technology,
        source,
        target,
        policies=technology_policies,
        default_quantization=default_quantization,
    )
    report.extend(changes)
    use(set(technology_policies))

    parameter_policies = subset(lambda key: key[0] == "parameters")
    settings, text_blocks, changes = convert_parameter_units(
        sources.settings,
        sources.text_blocks,
        source,
        target,
        policies=parameter_policies,
        default_quantization=default_quantization,
    )
    report.extend(changes)
    use(set(parameter_policies))

    contact_policies = subset(
        lambda key: key[0].startswith(("padstack[", "pin[", "via[", "pin:facts:", "via:facts:"))
    )
    padstacks, pins, vias, changes = convert_contact_units(
        sources.padstacks,
        sources.pins,
        sources.vias,
        source,
        target,
        policies=contact_policies,
        default_quantization=default_quantization,
    )
    report.extend(changes)
    use(set(contact_policies))

    text_policies: dict[tuple[int, str], QuantizationPolicy] = {}
    for (owner, field), policy in selected.items():
        match = re.fullmatch(r"text\[index=(\d+)\]", owner)
        if match:
            text_policies[(int(match.group(1)), field)] = policy
    texts, changes = convert_text_units(
        sources.texts,
        source,
        target,
        policies=text_policies,
        default_quantization=default_quantization,
    )
    report.extend(changes)
    use({key for key in selected if re.fullmatch(r"text\[index=\d+\]", key[0])})

    font_style_policies: dict[tuple[str, str], QuantizationPolicy] = {}
    font_style_policy_keys: dict[tuple[str, str], tuple[str, str]] = {}
    for (owner, field), policy in selected.items():
        match = re.fullmatch(r"font_style\[name=(.*)]", owner)
        if match:
            policy_key = (match.group(1), field)
            font_style_policies[policy_key] = policy
            font_style_policy_keys[policy_key] = (owner, field)
    font_styles, changes = convert_font_style_units(
        sources.font_styles,
        source,
        target,
        policies=font_style_policies,
        default_quantization=default_quantization,
    )
    report.extend(changes)
    use(set(font_style_policy_keys.values()))

    artwork_policies: dict[int, dict[tuple[str, str, str], QuantizationPolicy]] = {}
    artwork_property_policies: dict[int, dict[tuple[str, str, str], QuantizationPolicy]] = {}
    artwork_policy_keys: dict[tuple[int, tuple[str, str, str]], tuple[str, str]] = {}
    artwork_property_policy_keys: dict[tuple[int, tuple[str, str, str]], tuple[str, str]] = {}
    source_artworks = (*sources.artworks, *(master.artwork for master in sources.masters))
    for address, policy in selected.items():
        matches: list[tuple[int, tuple[str, str, str], bool]] = []
        for artwork_index, artwork in enumerate(source_artworks):
            if address[0] != f"artwork[{artwork.id}]":
                continue
            for entity_key, field_path in _artwork_length_fields(artwork, sources.definitions):
                if address[1] != f"entities[id={entity_key}].{field_path}":
                    continue
                matches.append(
                    (
                        artwork_index,
                        (artwork.id, entity_key, field_path),
                        field_path.startswith("properties["),
                    )
                )
        if len(matches) > 1:
            raise PlainEDAError(
                "AMBIGUOUS_QUANTIZATION_POLICY",
                "An Artwork quantization address identifies more than one dimensional field.",
                f"{address[0]}.{address[1]}",
            )
        if not matches:
            continue
        artwork_index, policy_key, is_property = matches[0]
        if is_property:
            artwork_property_policies.setdefault(artwork_index, {})[policy_key] = policy
            artwork_property_policy_keys[(artwork_index, policy_key)] = address
        else:
            artwork_policies.setdefault(artwork_index, {})[policy_key] = policy
            artwork_policy_keys[(artwork_index, policy_key)] = address
    converted_artworks: list[Artwork] = []
    for artwork_index, artwork in enumerate(sources.artworks):
        owner_policies = artwork_policies.get(artwork_index, {})
        converted, changes = convert_artwork_units(
            artwork,
            target,
            policies=owner_policies,
            default_quantization=default_quantization,
        )
        property_policies = artwork_property_policies.get(artwork_index, {})
        converted, property_changes, used_property_policies = _convert_artwork_properties(
            converted,
            sources.definitions,
            source,
            target,
            property_policies,
            default_quantization,
        )
        converted_artworks.append(converted)
        report.extend((*changes, *property_changes))
        use(
            {
                address
                for (index, key), address in artwork_policy_keys.items()
                if index == artwork_index and key in owner_policies
            }
        )
        use(
            {
                address
                for (index, key), address in artwork_property_policy_keys.items()
                if index == artwork_index and key in used_property_policies
            }
        )
    converted_masters: list[PadMaster] = []
    artwork_index = len(sources.artworks)
    for master_index, master in enumerate(sources.masters):
        artwork = master.artwork
        owner_policies = artwork_policies.get(artwork_index + master_index, {})
        converted, changes = convert_artwork_units(
            artwork,
            target,
            policies=owner_policies,
            default_quantization=default_quantization,
        )
        property_policies = artwork_property_policies.get(artwork_index + master_index, {})
        converted, property_changes, used_property_policies = _convert_artwork_properties(
            converted,
            sources.definitions,
            source,
            target,
            property_policies,
            default_quantization,
        )
        converted_masters.append(replace(master, artwork=converted))
        report.extend((*changes, *property_changes))
        use(
            {
                address
                for (index, key), address in artwork_policy_keys.items()
                if index == artwork_index + master_index and key in owner_policies
            }
        )
        use(
            {
                address
                for (index, key), address in artwork_property_policy_keys.items()
                if index == artwork_index + master_index and key in used_property_policies
            }
        )

    step_policies = subset(lambda key: key[0].startswith("step_model[id="))
    step_value, changes = convert_step_units(
        sources.step,
        source,
        target,
        policies=step_policies,
        default_quantization=default_quantization,
    )
    report.extend(changes)
    use(set(step_policies))

    material_policies = subset(lambda key: key[0].startswith("material[name="))
    materials, changes = convert_material_units(
        sources.materials,
        target,
        source_accuracy=source.accuracy,
        policies=material_policies,
        default_quantization=default_quantization,
    )
    report.extend(changes)
    use(set(material_policies))

    constraint_value, changes = _convert_constraints(
        sources.constraints, source, target, selected, default_quantization
    )
    report.extend(changes)
    use(_cset_policy_keys(selected))

    definitions, assignments, changes = _convert_properties(
        sources.definitions,
        sources.assignments,
        source,
        target,
        selected,
        default_quantization,
    )
    report.extend(changes)
    use({key for key in selected if key[0].startswith("property[")})

    target_remap: dict[str, str] = {}
    new_refs: set[str] = set()
    for old_pin, new_pin in zip(sources.pins, pins, strict=True):
        old_ref, new_ref = pin_source_reference(old_pin), pin_source_reference(new_pin)
        if new_ref in new_refs:
            raise PlainEDAError(
                "CONTACT_REFERENCE_COLLISION",
                "Quantized pin facts collide with another pin.",
                new_ref,
            )
        new_refs.add(new_ref)
        if old_ref != new_ref:
            target_remap[old_ref] = new_ref
    for old_via, new_via in zip(sources.vias, vias, strict=True):
        old_ref = via_source_reference(old_via, tuple(sources.padstacks))
        new_ref = via_source_reference(new_via, tuple(padstacks))
        if new_ref in new_refs:
            raise PlainEDAError(
                "CONTACT_REFERENCE_COLLISION",
                "Quantized via facts collide with another via.",
                new_ref,
            )
        new_refs.add(new_ref)
        if old_ref != new_ref:
            target_remap[old_ref] = new_ref
    old_blocks = {block.id: block.index + 1 for block in sources.text_blocks}
    new_blocks = {block.id: block.index + 1 for block in text_blocks}
    for old_text, new_text in zip(sources.texts, texts, strict=True):
        old_ref = TextReference.for_text(old_text, old_blocks).key
        new_ref = TextReference.for_text(new_text, new_blocks).key
        if new_ref in new_refs:
            raise PlainEDAError(
                "TEXT_REFERENCE_COLLISION",
                "Quantized text facts collide with another text.",
                new_ref,
            )
        new_refs.add(new_ref)
        if old_ref != new_ref:
            target_remap[old_ref] = new_ref
    if target_remap:
        assignments = tuple(
            replace(item, target=target_remap.get(item.target, item.target)) for item in assignments
        )
        constraint_value = replace(
            constraint_value,
            assignments=tuple(
                replace(item, target=target_remap.get(item.target, item.target))
                for item in constraint_value.assignments
            ),
        )

    unused = set(selected) - used
    if unused:
        owner, field = sorted(unused)[0]
        raise PlainEDAError(
            "UNUSED_QUANTIZATION_POLICY",
            "A quantization policy does not match a classified Footprint dimensional field.",
            f"{owner}.{field}",
        )

    converted_sources = replace(
        sources,
        design=design,
        technology=technology,
        padstacks=padstacks,
        pins=pins,
        texts=texts,
        artworks=tuple(converted_artworks),
        settings=settings,
        text_blocks=text_blocks,
        definitions=definitions,
        assignments=assignments,
        masters=tuple(converted_masters),
        constraints=constraint_value,
        materials=materials,
        step=step_value,
        vias=vias,
        font_styles=font_styles,
    )
    check_land_separation(sources, converted_sources)
    return ConvertedFootprint(converted_sources, tuple(report))


def _convert_artwork_properties(
    artwork: Artwork,
    definitions: tuple[Definition, ...],
    source: Units,
    target: Units,
    policies: Mapping[tuple[str, str, str], QuantizationPolicy],
    default_quantization: QuantizationPolicy | None,
) -> tuple[Artwork, tuple[LengthConversion, ...], frozenset[tuple[str, str, str]]]:
    """Convert direct Artwork values whose declared native type carries length.

    Geometry conversion deliberately treats properties as opaque. A Footprint
    source set has the typed dictionary needed to distinguish dimensional
    assignments such as PACKAGE_HEIGHT_MAX from ordinary numeric metadata, so
    convert those values here at the owner that actually stores them.
    """
    dimension_types = {"DESIGN_UNITS", "ALTITUDE", "DISTANCE", "LAYER_THICKNESS"}
    by_name = {item.name.casefold(): item for item in definitions}
    report: list[LengthConversion] = []
    used: set[tuple[str, str, str]] = set()
    entities: list[Entity] = []
    owner = f"artwork[{artwork.id}]"

    def property_units(definition: Definition) -> Units:
        if definition.data_type == "DESIGN_UNITS" or not definition.units:
            return source
        if definition.units not in {"mm", "mil", "in", "um"}:
            raise PlainEDAError(
                "UNKNOWN_PROPERTY_UNIT",
                "A dimensional artwork property uses a unit that cannot be converted safely.",
                f"property[name={definition.name}].units",
            )
        return Units(definition.units, source.accuracy)

    for occurrence, entity in enumerate(artwork.entities):
        values = entity.properties
        entity_key = entity.id.value if entity.id is not None else f"entities[{occurrence}]"
        for property_name, value in entity.properties.entries:
            definition = by_name.get(property_name.casefold())
            if definition is None or definition.data_type not in dimension_types:
                continue
            entity_location = entity.id.value if entity.id is not None else str(occurrence)
            location = f"entities[{entity_location}].properties[{property_name}]"
            if isinstance(value, bool) or not isinstance(value, int | Decimal):
                raise PlainEDAError(
                    "PROPERTY_TYPE_MISMATCH",
                    "A dimensional artwork property must have a numeric value.",
                    f"{owner}.{location}",
                )
            field_path = f"properties[{property_name}]"
            policy_key = (artwork.id, entity_key, field_path)
            policy = policies.get(policy_key)
            if policy_key in policies:
                used.add(policy_key)
            change = convert_length(
                number(value),
                property_units(definition),
                target,
                owner=owner,
                field=location,
                quantization=policy or default_quantization,
            )
            report.append(change)
            values = values.with_field(property_name, change.emitted)
        entities.append(replace(entity, properties=values))

    return artwork.with_entities(tuple(entities)), tuple(report), frozenset(used)


def _convert_constraints(
    constraints: Constraints,
    source: Units,
    target: Units,
    policies: Mapping[tuple[str, str], QuantizationPolicy],
    default_quantization: QuantizationPolicy | None,
) -> tuple[Constraints, tuple[LengthConversion, ...]]:
    if constraints.csets:
        catalog = cset_catalog()
        converted, report = convert_cset_lengths(
            constraints.csets,
            catalog,
            source,
            target,
            policies=_cset_policies(constraints, policies),
            default_quantization=default_quantization,
        )
        return replace(constraints, csets=converted), report

    catalog = cset_catalog()
    rules = {(item.family, item.name): item for item in catalog.rules}
    legacy_report: list[LengthConversion] = []
    definitions: list[LegacyConstraintDefinition] = []
    used: set[tuple[str, str]] = set()
    for definition in constraints.definitions:
        values: list[LegacyConstraintValue] = []
        owner = f"cset[{definition.family}:{definition.name}]"
        for value in definition.values:
            spec = rules.get((definition.family, value.name))
            if spec is None:
                if isinstance(value.value, int | Decimal) and not isinstance(value.value, bool):
                    raise PlainEDAError(
                        "UNCLASSIFIED_DIMENSIONAL_FIELD",
                        "A numeric legacy constraint has no catalog unit classification.",
                        f"{owner}.values.{value.name}",
                    )
                values.append(value)
                continue
            if spec.value_type is not RuleType.LENGTH:
                values.append(value)
                continue
            field = "rules." + value.name
            key = (owner, field)
            policy = policies.get(key)
            if key in policies:
                used.add(key)
            change = convert_length(
                number(value.value),
                source,
                target,
                owner=owner,
                field=field,
                quantization=policy or default_quantization,
            )
            legacy_report.append(change)
            values.append(replace(value, value=change.emitted))
        definitions.append(replace(definition, values=tuple(values)))
    selected = {key for key in policies if key[0].startswith("cset[")}
    unused = selected - used
    if unused:
        owner, field = sorted(unused)[0]
        raise PlainEDAError(
            "UNUSED_QUANTIZATION_POLICY",
            "A quantization policy does not match a classified legacy constraint length.",
            f"{owner}.{field}",
        )
    return replace(constraints, definitions=tuple(definitions)), tuple(legacy_report)


def _cset_policies(
    constraints: Constraints,
    policies: Mapping[tuple[str, str], QuantizationPolicy],
) -> dict[tuple[str, str, str, str], QuantizationPolicy]:
    result: dict[tuple[str, str, str, str], QuantizationPolicy] = {}
    for (owner, field), policy in policies.items():
        match = re.fullmatch(r"cset\[([^:]+):(.+)]", owner)
        if not match:
            continue
        rule = re.fullmatch(r"(?:rules|layers\[(\d+)])\.(.+)", field)
        if not rule:
            continue
        scope = "common" if field.startswith("rules.") else f"layer[{rule.group(1)}]"
        key = (match.group(1), match.group(2), scope, rule.group(2))
        if key in result:
            raise PlainEDAError(
                "DUPLICATE_QUANTIZATION_POLICY",
                "Duplicate quantization policy for one CSet rule.",
                f"{owner}.{field}",
            )
        result[key] = policy
    return result


def _cset_policy_keys(
    policies: Mapping[tuple[str, str], QuantizationPolicy],
) -> set[tuple[str, str]]:
    return {
        key
        for key in policies
        if re.fullmatch(r"cset\[[^:]+:.+]", key[0])
        and re.fullmatch(r"(?:rules|layers\[\d+])\..+", key[1])
    }


def _convert_properties(
    definitions: tuple[Definition, ...],
    assignments: tuple[Assignment, ...],
    source: Units,
    target: Units,
    policies: Mapping[tuple[str, str], QuantizationPolicy],
    default_quantization: QuantizationPolicy | None,
) -> tuple[tuple[Definition, ...], tuple[Assignment, ...], tuple[LengthConversion, ...]]:
    dimension_types = {"DESIGN_UNITS", "ALTITUDE", "DISTANCE", "LAYER_THICKNESS"}
    by_name: dict[str, Definition] = {item.name.casefold(): item for item in definitions}
    report: list[LengthConversion] = []
    used: set[tuple[str, str]] = set()
    converted_definitions: list[Definition] = []

    def property_units(definition: Definition) -> Units:
        if definition.data_type == "DESIGN_UNITS" or not definition.units:
            return source
        if definition.units not in {"mm", "mil", "in", "um"}:
            raise PlainEDAError(
                "UNKNOWN_PROPERTY_UNIT",
                "A dimensional property uses a unit that cannot be converted safely.",
                f"property[{definition.name}].units",
            )
        return Units(definition.units, source.accuracy)

    def convert_value(owner: str, field: str, value: object | None, units: Units) -> Decimal | None:
        if value is None:
            return None
        key = (owner, field)
        policy = policies.get(key)
        if key in policies:
            used.add(key)
        change = convert_length(
            number(value),
            units,
            target,
            owner=owner,
            field=field,
            quantization=policy or default_quantization,
        )
        report.append(change)
        return change.emitted

    for definition in definitions:
        if definition.data_type not in dimension_types:
            converted_definitions.append(definition)
            continue
        owner = f"property[name={definition.name}]"
        units = property_units(definition)
        minimum = convert_value(owner, "minimum", definition.minimum, units)
        maximum = convert_value(owner, "maximum", definition.maximum, units)
        converted_definitions.append(
            replace(
                definition,
                minimum=minimum,
                maximum=maximum,
                units=target.name if definition.units else definition.units,
            )
        )

    converted_assignments: list[Assignment] = []
    for assignment in assignments:
        definition = by_name.get(assignment.property.casefold())
        if definition is None or definition.data_type not in dimension_types:
            converted_assignments.append(assignment)
            continue
        owner = f"property[name={definition.name}]"
        field = f"assignments[target={assignment.target}].value"
        converted_assignments.append(
            replace(
                assignment,
                value=convert_value(owner, field, assignment.value, property_units(definition)),
            )
        )
    selected = {key for key in policies if key[0].startswith("property[")}
    unused = selected - used
    if unused:
        owner, field = sorted(unused)[0]
        raise PlainEDAError(
            "UNUSED_QUANTIZATION_POLICY",
            "A quantization policy does not match a dimensional property value.",
            f"{owner}.{field}",
        )
    return tuple(converted_definitions), tuple(converted_assignments), tuple(report)
