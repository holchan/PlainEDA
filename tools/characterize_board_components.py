"""Reproduce scoped real-device facts under move, rotation and mirror.

This development tool observes disposable native copies. It does not extract a
canonical Board or certify arbitrary logical-device support.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.transactions import content_digest  # noqa: E402
from plaineda.native.allegro.contacts import native_point, related  # noqa: E402
from plaineda.native.allegro.observation import Foreign, Observation, read  # noqa: E402
from plaineda.native.allegro.profile import BASE_FUNCTIONS  # noqa: E402
from plaineda.native.allegro.runtime import Runtime  # noqa: E402
from plaineda.native.allegro.skill import string  # noqa: E402
from plaineda.native.allegro.source_reader import read_units  # noqa: E402

GRAPH = r"""
(setq pedaSeen (makeTable "scoped_components" nil))
(defun scopedObject (object)
 (when object
  (let ((kind (lowerCase object->objType)) (key (sprintf nil "%L" object))
        (fields object->?) (props nil))
   (when (and (member kind '("component" "compdef" "function" "funcdef"
                "functionpin" "funcdefpin" "pindef" "symbol" "symdef" "pin" "net"))
              (or (not (equal kind "component")) (member object->name pedaSelected))
              (or (not (equal kind "symbol")) (member object->refdes pedaSelected))
              (not (arrayref pedaSeen key)))
    (setarray pedaSeen key t)
    (when (and (member 'prop fields) object->prop) (setq props (axlDBGetProperties object)))
    (pedaRecord "object" (list key object->?? props))
    (foreach field '(compdef symbol definition parent function funcdef pin net)
     (when (member field fields) (scopedObject (get object field))))
    (foreach field '(functions pins)
     (when (member field fields)
      (foreach child (get object field) (scopedObject child))))))))
(setq pedaObservation (outfile "observation.sexp"))
(fprintf pedaObservation "(\"plaineda/allegro-observation/1\"\n")
(setq design (axlDBGetDesign))
(pedaRecord "root" (list (sprintf nil "%L" design)))
(pedaRecord "type" (list (axlDesignType nil) (axlDesignType t)))
(pedaRecord "object" (list (sprintf nil "%L" design) (list 'objType "design") nil))
(pedaRecord "parameter" (list "paramDesign" (axlGetParam "paramDesign")->??))
(foreach component design->components
 (when (member component->name pedaSelected)
  (scopedObject component)
  (pedaRecord "inventory" (list (strcat "fixed:" component->name)
    (axlDBIsFixed component->symbol)))))
(pedaRecord "selected" (list nil))
(pedaRecord "complete" (list t))
(fprintf pedaObservation ")\n")
(close pedaObservation)
"""


def scoped_program(refdes):
    code = (ROOT / "src/plaineda/native/allegro/resources/observe.il").read_text(encoding="utf8")
    if code.count("(defun pedaObject") != 1:
        raise RuntimeError("Native serializer boundary changed")
    selected = "(setq pedaSelected (list " + " ".join(map(string, refdes)) + "))\n"
    return code.split("(defun pedaObject")[0] + selected + GRAPH


def indexed(observed: Observation):
    labels = {observed.root: "design"}
    for item in observed.objects:
        fields = dict(item.attributes.entries)
        prefix, field = {
            "component": ("component:", "name"),
            "compdef": ("device:", "deviceType"),
            "symdef": ("package:", "name"),
            "symbol": ("placement:", "refdes"),
            "net": ("net:", "name"),
        }.get(fields.get("objType"), (None, None))
        if prefix is not None:
            labels[item.locator] = prefix + fields[field]
    for kind in ("component", "compdef", "symdef", "symbol"):
        for item in observed.objects:
            fields = dict(item.attributes.entries)
            if fields.get("objType") != kind:
                continue
            for pin in related(fields.get("pins"), observed):
                labels[pin.locator] = labels[item.locator] + "/pin:" + pin.attributes.get("number")
            for function in related(fields.get("functions"), observed):
                label = labels[item.locator] + "/slot:" + function.attributes.get("slot")
                labels[function.locator] = label
                for pin in related(function.attributes.get("pins"), observed):
                    labels[pin.locator] = label + "/terminal:" + pin.attributes.get("name")
    if len(labels) != len(observed.objects) or len(set(labels.values())) != len(labels):
        raise RuntimeError("Unclassified or ambiguous scoped object ownership")
    external = set()

    def value(raw, context):
        if isinstance(raw, Foreign):
            if raw.representation not in labels:
                external.add(context)
                return ["outside-scope", context]
            return ["reference", labels[raw.representation]]
        if isinstance(raw, Decimal):
            return str(raw.normalize())
        if isinstance(raw, tuple):
            return [value(item, context) for item in raw]
        return raw

    values = {}
    for item in observed.objects:
        fields = dict(item.attributes.entries)
        values[labels[item.locator]] = {
            name: value(raw, fields["objType"] + "." + name)
            for name, raw in fields.items()
            if name not in {"prop", "readOnly"}
        }
        values[labels[item.locator]]["properties"] = value(
            item.properties, fields["objType"] + ".properties"
        )
    return values, sorted(external)


def physical(observed):
    result = {}
    units = read_units(observed)
    for item in observed.objects:
        if item.attributes.get("objType") != "component":
            continue
        symbol = observed.object(item.attributes.get("symbol").representation)
        center = native_point(symbol.attributes.get("xy"), units)
        for pin in related(item.attributes.get("pins"), observed):
            result[item.attributes.get("name") + "." + pin.attributes.get("number")] = (
                center,
                native_point(pin.attributes.get("xy"), units),
            )
    return result


def analyze(directory, baseline):
    initial = read(directory / baseline / "observation.sexp")
    base, external = indexed(initial)
    positions = physical(initial)
    transforms = {}
    for operation in ("move", "rotate", "mirror"):
        observation = read(directory / operation / "reopen/observation.sexp")
        actual, extra = indexed(observation)
        changes = [
            {
                "owner": owner,
                "field": field,
                "before": base.get(owner, {}).get(field),
                "after": actual.get(owner, {}).get(field),
            }
            for owner in sorted(base.keys() | actual.keys())
            for field in sorted(base.get(owner, {}).keys() | actual.get(owner, {}).keys())
            if field not in base.get(owner, {})
            or field not in actual.get(owner, {})
            or base[owner][field] != actual[owner][field]
        ]
        if any(
            row["owner"].startswith(("component:", "device:", "package:"))
            or (
                row["owner"].startswith("placement:")
                and "/pin:" in row["owner"]
                and row["field"] == "net"
            )
            for row in changes
        ):
            raise RuntimeError("A scoped logical, package or pin-membership fact changed")
        final = physical(observation)
        if positions.keys() != final.keys():
            raise RuntimeError("Physical terminal inventory changed")
        for selector, (center, point) in positions.items():
            dx, dy = point.x - center.x, point.y - center.y
            expected = (
                (point.x + 3, point.y + 2)
                if operation == "move"
                else (center.x - dy, center.y + dx)
                if operation == "rotate"
                else (center.x - dx, point.y)
            )
            if (final[selector][1].x, final[selector][1].y) != expected:
                raise RuntimeError("Incorrect physical transform: " + selector)
        transforms[operation] = {
            "changes": changes,
            "checked_terminals": len(positions),
            "outside_scope_relations": extra,
        }
    return {
        "object_counts": dict(Counter(item.attributes.get("objType") for item in initial.objects)),
        "facts": base,
        "transforms": transforms,
        "outside_scope_relations": external,
    }


def run(source, refdes, directory, unfix_copy=False):
    script_digest = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    source = source.resolve(strict=True)
    if directory.exists() or directory.resolve().is_relative_to(source):
        raise ValueError("Choose a new evidence directory outside the input file")
    if not refdes or len(refdes) != len(set(refdes)) or any(not item.strip() for item in refdes):
        raise ValueError("Choose distinct, nonempty component refdes")
    directory.mkdir(parents=True)
    guard = content_digest(source)
    runtime = Runtime.discover(timeout=240)
    code = scoped_program(refdes)
    required = (*BASE_FUNCTIONS, "axlDBIsFixed")
    try:
        runtime.run(directory / "original", code, source=source, required=required)
        original = read(directory / "original/observation.sexp")
        fixed = dict(original.inventory)
        if set(fixed) != {"fixed:" + item for item in refdes}:
            raise RuntimeError("Every selected component must exist exactly once and be placed")
        baseline, native = "original", source
        selection = "(list " + " ".join(map(string, refdes)) + ")"
        if any(fixed.values()):
            if not unfix_copy:
                raise RuntimeError(
                    "Selected components are fixed; --unfix-copy prepares a disposable baseline"
                )
            prepare = f"""(foreach component (axlDBGetDesign)->components
 (when (member component->name {selection})
  (setq owner (axlDBIsFixed component->symbol))
  (when owner (axlDBDeleteProp owner "FIXED"))
  (when (axlDBIsFixed component->symbol) (error "UNFIX_FAILED"))))
(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) (error "SAVE_FAILED"))"""
            runtime.run(
                directory / "unfixed/native",
                prepare,
                source=source,
                required=(*required, "axlDBDeleteProp"),
            )
            native, baseline = directory / "unfixed/native/result.brd", "unfixed/reopen"
            runtime.run(directory / baseline, code, source=native, required=required)
        for operation, transform in (
            ("move", "(axlTransformObject symbol ?move (list 3 2))"),
            ("rotate", "(axlTransformObject symbol ?angle 90)"),
            ("mirror", "(axlTransformObject symbol ?mirror t)"),
        ):
            edit = f"""(foreach component (axlDBGetDesign)->components
 (when (member component->name {selection})
  (setq symbol component->symbol)
  (when (axlDBIsFixed symbol) (error "SELECTED_COMPONENT_FIXED"))
  (unless {transform} (error "TRANSFORM_FAILED"))))
(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) (error "SAVE_FAILED"))"""
            runtime.run(
                directory / operation / "native",
                edit,
                source=native,
                required=(*required, "axlTransformObject"),
            )
            runtime.run(
                directory / operation / "reopen",
                code,
                source=directory / operation / "native/result.brd",
                required=required,
            )
        report = analyze(directory, baseline)
        report.update(
            {
                "schema": "plaineda/component-characterization/1",
                "source": str(source),
                "source_snapshot_digest": guard,
                "probe_script_sha256": script_digest,
                "source_file_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                "components": refdes,
                "baseline": baseline,
                "unfix_copy": unfix_copy,
                "scope": (
                    "Selected component graph only; unrelated Board state and "
                    "multifunction completeness are not certified."
                ),
            }
        )
        if content_digest(source) != guard:
            raise RuntimeError("Original Board changed during characterization")
        if hashlib.sha256(Path(__file__).read_bytes()).hexdigest() != script_digest:
            raise RuntimeError("Characterization tool changed during execution")
        (directory / "report.json").write_text(json.dumps(report, indent=2), encoding="utf8")
        return report
    finally:
        if content_digest(source) != guard:
            raise RuntimeError("Original Board changed during characterization")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--refdes", nargs="+", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--unfix-copy", action="store_true")
    args = parser.parse_args()
    report = run(args.source, args.refdes, args.output, args.unfix_copy)
    print(
        json.dumps(
            {
                "report": str(args.output / "report.json"),
                "components": report["components"],
                "transforms": {
                    key: value["checked_terminals"] for key, value in report["transforms"].items()
                },
            }
        )
    )


if __name__ == "__main__":
    main()
