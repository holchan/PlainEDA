"""Render documentation reference from the maintained PlainEDA registries."""

from __future__ import annotations

import json
import sys
import tomllib
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGES = ROOT / "docs/modules/ROOT/pages/reference"
sys.path.insert(0, str(ROOT / "src"))

from plaineda.cli import command_interface  # noqa: E402
from plaineda.core.document import dumps, freeze, table  # noqa: E402


def read(name: str) -> dict:
    """Load one trusted repository registry."""
    return tomllib.loads((ROOT / name).read_text(encoding="utf-8"))


def cell(value: str) -> str:
    """Escape table separators without changing registry text."""
    return value.replace("|", "\\|")


def evidence_summary(row: dict, dimensions: tuple[tuple[str, str], ...]) -> str:
    """Group matching evidence states so readers can scan a capability at a glance."""
    states: dict[str, list[str]] = defaultdict(list)
    for key, label in dimensions:
        states[row[key]].append(label)
    order = ("verified", "characterized", "refused", "absent", "not-run", "not-applicable")
    return "; ".join(f"{state}: {', '.join(states[state])}" for state in order if states.get(state))


def heading(title: str, category: str = "Reference") -> list[str]:
    """Start one generated page with deterministic provenance."""
    return [
        f"= {title}",
        f":page-category: {category}",
        ":page-doc-type: Reference",
        "",
        "// Generated from authoritative code or registries by tools/generate_reference.py.",
        "",
    ]


def schema_rows(schema: dict, prefix: str = "") -> list[tuple[str, dict, bool]]:
    """Walk declared source fields without inventing a second validation model."""
    rows = []
    for name, field in schema.get("properties", {}).items():
        path = f"{prefix}.{name}" if prefix else name
        rows.append((path, field, name in schema.get("required", [])))
        rows.extend(schema_rows(field, path))
        items = field.get("items", {})
        if isinstance(items, dict) and items:
            if "properties" in items:
                rows.extend(schema_rows(items, path + "[]"))
            else:
                rows.append((path + "[]", items, True))
        dynamic = field.get("additionalProperties")
        if isinstance(dynamic, dict):
            rows.append((path + ".<key>", dynamic, False))
    return rows


def schema_reference() -> str:
    """Render source fields and complete validated examples from the schemas."""
    contracts = {
        "footprint": "footprint/package-layout.adoc",
        "design": "footprint/units.adoc",
        "technology": "footprint/layers-xsection.adoc",
        "materials": "footprint/materials.adoc",
        "parameters": "footprint/parameter-families.adoc",
        "properties": "footprint/property-dictionary.adoc",
        "constraints": "footprint/constraint-model.adoc",
        "csets": "footprint/constraint-model.adoc",
        "electrical": "footprint/topology.adoc",
        "pins": "footprint/pins-text.adoc",
        "text": "footprint/pins-text.adoc",
        "artwork": "footprint/geometry-source.adoc",
        "drawing": "footprint/geometry-source.adoc",
        "padstack": "footprint/padstack-recipes.adoc",
        "step": "footprint/step-lifecycle.adoc",
        "composition": "footprint/value-states.adoc",
    }
    examples: dict[str, list[Path]] = defaultdict(list)
    for path in sorted((ROOT / "docs/examples").rglob("*.toml")):
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        examples[data["schema"]].append(path)
    lines = heading("Source-format reference")
    lines += [
        "Source schemas: `src/plaineda/footprint/schemas/v1/`.",
        "Use these keys to write structured Footprint sources. Symbol, Schematic and Board "
        "source fields follow in the typed source contracts below; "
        "their relationships are documented in "
        "xref:reference/capture-sources.adoc[Capture sources].",
        "Every source example below is a complete file checked by the repository validator.",
        "Semantic contracts define field meaning; "
        "backend profiles define native execution support.",
        "Required means required in the containing object. Conditional rules still apply.",
        "Array members use `[]`; `<key>` denotes a declared dynamic map key.",
        "Unknown fields are rejected in closed objects; TOML has no native null literal.",
        "See xref:footprint/value-states.adoc[value states] for reset and patch semantics.",
        "Field paths accept TOML double-quoted segments for literal property names with "
        "dots, spaces or brackets; see "
        "xref:footprint/value-states.adoc#quoted-field-paths[quoted field paths].",
        "",
    ]
    for path in sorted((ROOT / "src/plaineda/footprint/schemas/v1").glob("*.schema.json")):
        schema = json.loads(path.read_text(encoding="utf-8"))
        tag = schema["properties"]["schema"]["const"]
        name = path.name.removesuffix(".schema.json")
        lines += [
            f"== {name}",
            "",
            f"Schema: `{tag}`. Source: `src/plaineda/footprint/schemas/v1/{path.name}`.",
            f"Semantic contract: xref:{contracts[name]}[{name}].",
            "",
            '[cols="4,2,4",options="header"]',
            "|===",
            "|Source key |Type / presence |Allowed value and constraints",
        ]
        conditions: list[tuple[str, dict]] = []
        for key, field, required in schema_rows(schema):
            kind = field.get("type", "declared variant")
            if isinstance(kind, list):
                kind = " / ".join(kind)
            notes = []
            if "const" in field:
                notes.append("Exactly `" + json.dumps(field["const"]) + "`.")
            if "enum" in field:
                notes.append(
                    "Alternatives: " + ", ".join(f"`{json.dumps(v)}`" for v in field["enum"])
                )
            for constraint in (
                "minimum",
                "maximum",
                "exclusiveMinimum",
                "exclusiveMaximum",
                "minLength",
                "maxLength",
                "minItems",
                "maxItems",
                "minProperties",
                "pattern",
            ):
                if constraint in field:
                    notes.append(f"`{constraint}={field[constraint]}`")
            if field.get("uniqueItems"):
                notes.append("Unique members.")
            if field.get("additionalProperties") is False:
                notes.append("Closed object.")
            for rule in field.get("allOf", []):
                conditions.append((key, rule))
            items = field.get("items", {})
            if isinstance(items, dict):
                for rule in items.get("allOf", []):
                    conditions.append((key + "[]", rule))
                for rule in items.get("oneOf", []):
                    if "required" in rule:
                        notes.append("Exclusive action: `" + ", ".join(rule["required"]) + "`.")
            lines += [
                f"|`{key}`",
                f"|{kind} +\n{'Required' if required else 'Optional'}",
                f"|{cell(' '.join(notes) or 'Use the semantic contract for field meaning.')}",
            ]
        lines += ["|===", ""]
        if conditions:
            lines += ["=== Conditional shape rules", ""]
            for key, rule in conditions:
                lines += [f"Rule on `{key}`:", "", "[source,json]", "----"]
                lines += [json.dumps(rule, indent=2), "----", ""]
        choices = examples[tag]
        example = next((p for p in choices if "smd-pair" in p.parts), choices[0])
        lines += [
            "=== Complete source example",
            "",
            f"Repository path: `{example.relative_to(ROOT).as_posix()}`.",
            "",
            "[source,toml]",
            "----",
            example.read_text(encoding="utf-8").rstrip(),
            "----",
            "",
        ]
    from plaineda.application import registry
    from plaineda.board.contracts import CONTRACTS as board_contracts
    from plaineda.board.source import blank as board_blank
    from plaineda.schematic.authoring import blank as schematic_blank
    from plaineda.schematic.authoring import blank_page
    from plaineda.schematic.contracts import CONTRACTS as schematic_contracts
    from plaineda.symbol.authoring import blank as symbol_blank
    from plaineda.symbol.authoring import blank_unit
    from plaineda.symbol.contracts import CONTRACTS as symbol_contracts

    typed_contracts = (*symbol_contracts, *schematic_contracts, *board_contracts)
    by_tag = {contract.schema: contract for contract in typed_contracts}
    if len(by_tag) != len(typed_contracts):
        raise ValueError("Duplicate typed source-reference schema tag")
    # Ask each source's registered provider; new domains need no command switch.
    from plaineda.core.diagnostics import PlainEDAError
    from plaineda.core.source_reference import ReferenceRequest, source_tag

    for descriptor in registry().descriptors:
        for source_type in descriptor.sources:
            try:
                if descriptor.reference is None:
                    raise ValueError("Missing reference provider")
                exported = descriptor.reference(ReferenceRequest(schema=source_type.schema))
                if source_tag(exported) != source_type.schema:
                    raise ValueError("Wrong reference root")
            except (PlainEDAError, ValueError) as error:
                raise ValueError(
                    f"Missing machine source structure: {source_type.schema}"
                ) from error
    for blank_source in (
        symbol_blank(),
        blank_unit(),
        schematic_blank(),
        blank_page(),
        board_blank(),
    ):
        by_tag[str(blank_source.require("schema"))].check_fields(blank_source)

    lines += [
        "== Typed source contracts",
        "",
        "These fields and deterministic defaults are shared with the typed decoders.",
        "`reference DOMAIN --schema SECTION` for Symbol, Schematic or Board "
        "emit `plaineda/source-reference/1` descriptors. They describe source structure; "
        "typed validation still checks relationships, mappings and connectivity.",
        "",
    ]
    from plaineda.core.document import canonical_json

    for contract in typed_contracts:
        lines += [
            f"=== {contract.section.title()}",
            "",
            f"Source tag: `{contract.schema}`.",
            f"Semantic contract: xref:{contract.reference}[Source relationships].",
            "",
            '[cols="2,2,4",options="header"]',
            "|===",
            "|Field |Kind / presence |Default policy and relationships",
        ]
        for field in contract.fields:
            notes = "Required." if field.required else field.policy + "."
            if field.default is not None:
                notes += " Decoder default: `" + canonical_json(field.default) + "`."
            if field.items:
                notes += " Members: `" + field.items + "`."
            if field.relationships:
                notes += (
                    " Relationships: "
                    + ", ".join(f"`{name}`" for name in field.relationships)
                    + "."
                )
            if field.choices:
                notes += " Choices: " + ", ".join(f"`{name}`" for name in field.choices()) + "."
            lines += [
                f"|`{field.name}`",
                f"|{field.kind} / {'required' if field.required else 'optional'}",
                "|" + cell(notes),
            ]
        lines += ["|===", ""]
    lines += [
        "== Nested authored types",
        "",
        "The same descriptor-owned reference exports a finite `types` graph with "
        "`plaineda/type-reference/1` structure. Record references name another entry; "
        "arrays, tuples and unions retain their member shapes. "
        "A `point` is a pair of exact numbers.",
        "Typed models supply field types and defaults. Source projections describe the "
        "authored spelling where it differs from Python representation. Native semantic "
        "validation remains a separate gate.",
        "",
    ]
    from plaineda.core.document import Table, sequence, table, text
    from plaineda.core.source_reference import ReferenceRequest

    nested = {}
    for domain in ("symbol", "schematic", "board"):
        exported = registry().reference(domain, ReferenceRequest(schema=domain))
        for name, descriptor in table(exported.require("types")).entries:
            if name not in by_tag:
                if name in nested and nested[name] != table(descriptor):
                    raise ValueError(f"Conflicting authored reference type: {name}")
                nested[name] = table(descriptor)

    def type_label(shape):
        if shape.get("ref"):
            target = text(shape.require("ref"))
            external = nested.get(target, Table()).get("external_reference")
            result = (
                "xref:" + text(external) + "[" + target + "]"
                if external
                else "<<type-" + target + "," + target + ">>"
                if target not in by_tag
                else "`" + target + "`"
            )
        elif shape.get("const") is not None:
            result = "`" + canonical_json(shape.require("const")) + "`"
        elif shape.get("choices") is not None:
            result = " / ".join(
                "`" + canonical_json(choice) + "`" for choice in sequence(shape.require("choices"))
            )
        else:
            kind = text(shape.require("kind"))
            if kind == "array":
                result = "Array of " + type_label(table(shape.require("items")))
            elif kind in {"union", "tuple"}:
                selected = sequence(shape.require("variants" if kind == "union" else "items"))
                result = (" / " if kind == "union" else ", ").join(
                    type_label(table(item)) for item in selected
                )
                if kind == "tuple":
                    result = "(" + result + ")"
            elif kind == "map":
                result = "Named " + type_label(table(shape.require("values"))) + " values"
            else:
                result = kind.capitalize()
        if shape.get("relationships"):
            result += (
                " ("
                + ", ".join(
                    text(item).capitalize() for item in sequence(shape.require("relationships"))
                )
                + ")"
            )
        return result

    for name, descriptor in sorted(nested.items()):
        if descriptor.get("external_reference"):
            continue  # Shared codec fields already have their authoritative reference.
        lines += [f"[[type-{name}]]", f"=== `{name}`", ""]
        if descriptor.get("authored") is False:
            lines += [text(descriptor.require("policy")), ""]
        if descriptor.get("additional_keys"):
            lines += ["Named properties with text values.", ""]
            continue
        lines += [
            '[cols="3,4,3",options="header"]',
            "|===",
            "|Field |Authored structure |Presence and default",
        ]
        for raw in sequence(descriptor.require("fields")):
            field = table(raw)
            presence = (
                "Required."
                if field.get("required")
                else text(field.require("default_policy")) + "."
            )
            if field.get("default") is not None:
                default = field.require("default")
                shape = table(field.require("type"))
                target = nested.get(shape.get("ref"))
                baseline = (
                    Table(
                        tuple(
                            sorted(
                                (text(table(raw).require("name")), table(raw).require("default"))
                                for raw in sequence(target.require("fields"))
                                if table(raw).get("default") is not None
                            )
                        )
                    )
                    if target is not None
                    else None
                )
                if isinstance(default, Table) and default.entries and default == baseline:
                    presence += " Uses " + type_label(shape) + " defaults."
                else:
                    presence += " Default: `" + canonical_json(default) + "`."
            if field.get("key"):
                presence += " Key: " + text(field.require("key")) + "."
            lines += [
                "|`" + text(field.require("name")) + "`",
                "|" + cell(type_label(table(field.require("type")))),
                "|" + cell(presence),
            ]
        lines += ["|===", ""]
        if descriptor.get("compatibility_ignored_fields"):
            lines += [
                "Legacy `id` is accepted and discarded on decode. Canonical source "
                "has no replacement identity; template clone preserves the original text.",
                "",
            ]

    lines += [
        "== Source operation capabilities",
        "",
        '[cols="2,4,2",options="header"]',
        "|===",
        "|Source type |Operations |Native target",
    ]
    for descriptor in registry().descriptors:
        target = ", ".join(descriptor.native_outputs) or (
            "Requires " + descriptor.container if descriptor.container else "None"
        )
        lines += [
            f"|`{descriptor.id}`",
            "|" + ", ".join(f"`{name}`" for name in descriptor.operations),
            "|" + target,
        ]
    lines += ["|===", ""]
    return "\n".join(lines) + "\n"


def rendered_outputs() -> dict[str, str]:
    """Return every generated page without modifying the filesystem."""
    fields = read("src/plaineda/footprint/catalog/fields.toml")["fields"]
    rules = read("src/plaineda/native/allegro/profiles/footprint-25.1.toml")["rules"]
    requirements = read("tests/contracts/requirements.toml")["requirements"]
    implementation = read("tools/catalog/implementation.toml")
    areas = implementation["areas"]
    output: dict[str, str] = {}
    support = {
        "schema": "plaineda/allegro-support/1",
        "implementation": next(area["status"] for area in areas if area["id"] == "allegro-adapter"),
        **implementation["execution"]["allegro"],
    }
    output["../../../../../src/plaineda/native/allegro/support.toml"] = (
        "# Generated from tools/catalog/implementation.toml; do not edit.\n"
        + dumps(table(freeze(support)))
    )
    lines = heading("Footprint field catalog")
    lines += [
        f"The catalog contains {len(fields)} known field concepts.",
        "It records semantic ownership and field meaning. Native execution coverage "
        "is maintained separately in xref:developer/support.adoc[Implementation support].",
        "Use xref:reference/full-footprint.adoc[the expanded lookup] "
        "for copyable examples and alternatives.",
        "",
    ]
    groups: dict[str, list[dict]] = defaultdict(list)
    for field in fields:
        groups[field["owner"]].append(field)
    for owner, entries in groups.items():
        lines += [
            f"== {owner}",
            "",
            '[cols="2,2,4",options="header"]',
            "|===",
            "|Field |Type / state |Meaning",
        ]
        for field in entries:
            lines += [
                f"|`{field['id']}`",
                f"|{cell(field['type'])} +\n{cell(field['states'])}",
                f"|{cell(field['description'])} xref:{field['doc']}[Contract]",
            ]
        lines += ["|===", ""]
    output["fields.adoc"] = "\n".join(lines) + "\n"
    lines = heading("Expanded Footprint lookup")
    lines += [
        "This is the verbose reference for all currently catalogued concepts.",
        "It is not an executable Footprint artifact or a dump of arbitrary native defaults.",
        "Examples show one field at a time; enclosing tables and resource schemas "
        "are omitted deliberately.",
        "Use the source-format reference and domain validation for complete executable files.",
        "",
    ]
    for field in fields:
        key = field["id"].rsplit(".", 1)[-1]
        lines += [
            f"== {field['id']}",
            "",
            field["description"],
            "",
            f"Owner: `{field['owner']}`. Type: `{field['type']}`. State: `{field['states']}`.",
            "",
            "[source,toml]",
            "----",
            f"{key} = {field['example']}",
        ]
        for choice in field["choices"]:
            encoded = json.dumps(choice)
            if encoded != field["example"]:
                lines.append(f"# {key} = {encoded}")
        lines += ["----", "", f"See xref:{field['doc']}[the semantic contract].", ""]
    output["full-footprint.adoc"] = "\n".join(lines) + "\n"
    lines = heading("Allegro backend rules")
    lines += [
        "These rules target the characterized `25.1-2025 S010` profile.",
        "Rules define the backend contract; execution support is listed in "
        "xref:developer/support.adoc[Implementation support].",
        "Unknown required state fails closed; these entries do not imply complete "
        "coverage of every runtime field.",
        "",
        '[cols="2,2,4",options="header"]',
        "|===",
        "|Rule |Classification |Contract",
    ]
    for rule in rules:
        lines += [
            f"|`{rule['id']}`",
            f"|`{rule['status']}`",
            f"|{cell(rule['description'])} +\nFailure: `{rule['error']}`. "
            f"xref:{rule['doc']}[Details]",
        ]
    lines += ["|===", ""]
    output["backend-rules.adoc"] = "\n".join(lines) + "\n"
    lines = heading("Required conformance contracts")
    lines += [
        "Gate names identify the intended regression responsibility.",
        "`planned` means the production regression is not yet implemented; "
        "it is not a passing test result.",
        "`partial` links existing tests for implemented surfaces; the complete production "
        "gate remains open. A valid reference does not establish execution or native conformance.",
        "",
        '[cols="2,4,4",options="header"]',
        "|===",
        "|ID |Requirement |Gate / implementation",
    ]
    for req in requirements:
        lines += [
            f"|`{req['id']}`",
            f"|{cell(req['text'])} xref:{req['doc']}[Specification]"
            + (" +\n" + cell(req["applicability"]) if "applicability" in req else ""),
            f"|`{req['gate']}` +\n{req['implementation_test']}"
            + "".join(f" +\n`{reference}`" for reference in req.get("tests", []))
            + "".join(f" +\nWitness `{case}`" for case in req.get("witnesses", [])),
        ]
    lines += ["|===", ""]
    output["requirements.adoc"] = "\n".join(lines) + "\n"
    lines = heading("Implementation status and evidence", "Development")
    lines += [
        "Use the domain pages for product behavior. "
        "This page summarizes implementation availability and its verified scope.",
        "A status applies only to the summary listed for that area; "
        "it does not imply full native-format coverage.",
        "",
        "Available:: The listed behavior is implemented.",
        "Partial:: Some behavior is implemented; the summary identifies important limits.",
        "Boundary:: The page defines an integration boundary, not an implemented feature surface.",
        "Outside scope:: This implementation adds no behavior in that area.",
        "Planned:: The listed audit or feature is not implemented.",
        "",
        '[cols="2,1,2,5",options="header"]',
        "|===",
        "|Area |Status |Source |Summary",
    ]
    for area in areas:
        lines += [
            f"|`{area['id']}`",
            f"|{area['status']}",
            f"|`{area['path']}`",
            f"|{cell(area['description'])}",
        ]
    lines += ["|===", ""]
    if implementation.get("verification"):
        lines += [
            "== Capability evidence",
            "",
            "Each row names the exact fixture scope. "
            "*Characterized* means observed, not supported. "
            "*Not-run* means the gate has not executed.",
            "",
            '[cols="2,3,4,5",options="header"]',
            "|===",
            "|Capability |Fixture scope |Source checks |Native checks",
        ]
        source_dimensions = (
            ("model", "model"),
            ("source_read", "source read"),
            ("source_write", "source write"),
            ("validate", "validation"),
        )
        native_dimensions = (
            ("native_read", "native read"),
            ("native_build", "native build"),
            ("fresh_reopen", "fresh reopen"),
            ("causal_edit", "causal edit"),
            ("gen2", "generation 2"),
            ("source_isolation", "source isolation"),
            ("corpus", "corpus"),
        )
        for row in implementation["verification"]:
            source = evidence_summary(row, source_dimensions)
            native = evidence_summary(row, native_dimensions)
            lines += [
                f"|`{row['id']}`",
                f"|{cell(row['scope'])}",
                f"|{source}",
                f"|{native}",
            ]
        lines += ["|===", ""]
    output["../developer/implementation-status.adoc"] = "\n".join(lines) + "\n"
    lines = heading("Semantic failure conditions")
    lines += [
        "These profile conditions describe required backend failures; individual execution "
        "routes report their implemented diagnostic codes.",
        "Codes identify backend semantic failures independently of the command interface.",
        "",
    ]
    errors: dict[str, list[dict]] = defaultdict(list)
    for rule in rules:
        errors[rule["error"]].append(rule)
    for code in sorted(errors):
        lines += [f"== `{code}`", ""]
        for rule in errors[code]:
            lines += [f"* `{rule['id']}`: {rule['description']} xref:{rule['doc']}[Contract]"]
        if code == "NATIVE_CAPABILITY_UNAVAILABLE":
            lines += [
                "",
                "Implementation-specific behavior:",
                "",
                "* `constraints.via_list`: Allegro 25.1 S010 removes repeated identical Physical "
                "Via List entries. CSet/1 source with a repeated padstack name fails before "
                "native execution instead of silently changing the authored list; the source "
                "remains unchanged. xref:footprint/properties-constraints.adoc[Contract]",
            ]
        lines += [""]
    output["errors.adoc"] = "\n".join(lines) + "\n"
    output["source-format.adoc"] = schema_reference()
    interface = command_interface()
    lines = heading("Commands")
    lines += [
        "The installed `plaineda` command and the checkout entries use the same parser.",
        "In a source checkout, substitute `python plaineda.py` for `plaineda` on every platform.",
        "An interactive invocation without arguments opens the terminal menu.",
        "Place the global `--workspace PATH` option before the command.",
        "",
        "== Command interface",
        "",
        "[source,text]",
        "----",
        interface.root.format_help().rstrip(),
        "----",
        "",
    ]
    for parser in interface.commands:
        if parser.get_default("compatibility_alias") or parser.get_default("internal_transport"):
            continue
        lines += [
            f"== {parser.prog.removeprefix('plaineda ')}",
            "",
            "[source,text]",
            "----",
            parser.format_help().rstrip(),
            "----",
            "",
        ]
    lines += [
        "== Operation scope",
        "",
        "`init` preserves an existing valid workspace and refuses unrelated files.",
        "`status` validates workspace configuration; it does not inspect CAD state.",
        "`docs` serves the bundled manual on loopback and prints its exact URL.",
        "",
        "== CAD interface",
        "",
        "Domain operation syntax is specified separately in "
        "xref:architecture/command-contract.adoc[CAD command contract].",
        "See xref:developer/support.adoc[Implementation support] for execution coverage.",
        "",
    ]
    output["cli.adoc"] = "\n".join(lines) + "\n"
    return output


def generate(check_only: bool = False) -> list[str]:
    """Write reference pages or return stale-generation diagnostics."""
    errors: list[str] = []
    for name, text in rendered_outputs().items():
        p = PAGES / name
        if check_only:
            if not p.is_file() or p.read_text(encoding="utf-8") != text:
                errors.append(
                    f"Stale generated page: reference/{name}; run python tools/repo.py generate"
                )
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8", newline="\n")
    return errors


if __name__ == "__main__":
    generate()
