"""Acquire named XSection memberships and Zone closure alongside the full audit."""

from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.transactions import content_digest
from plaineda.native.allegro import observation as shared
from plaineda.native.allegro.runtime import Runtime


def program() -> tuple[str, tuple[str, ...]]:
    code, required = shared.program()
    singles = "(foreach field '(net branch definition autoObject)"
    collections = (
        "(foreach field '(children segments voids pins padstacks symdefs symbols nets "
        "branches ecsets groups components compdefs parentGroups groupMembers)"
    )
    if code.count(singles) != 1 or code.count(collections) != 1:
        raise RuntimeError("Invalid Board relation-acquisition template.")
    code = code.replace(
        singles, "(foreach field '(net branch definition autoObject compdef symbol)"
    )
    code = code.replace(
        collections,
        collections[:-1] + " functions instances ratsnest netGroup pinpair)",
    )
    parent = "(when (member 'parent attributes) (pedaObject object->parent))"
    if code.count(parent) != 1:
        raise RuntimeError("Invalid Board parent-relation observation template.")
    code = code.replace(
        parent,
        "(when (member 'bus attributes)\n"
        "          (setq value (get object 'bus))\n"
        "          (if (listp value)\n"
        "              (foreach child value (pedaObject child))\n"
        "            (pedaObject value)))\n"
        + parent,
    )
    marker = '(pedaRecord "complete" (list t))'
    if code.count(marker) != 1:
        raise RuntimeError("Invalid Board observation completion template.")
    pad_marker = '(pedaRecord "object" (list key pad->?? nil))'
    if code.count(pad_marker) != 1:
        raise RuntimeError("Invalid Board pad acquisition template.")
    pad_code = (Path(__file__).parent / "resources/observe-pads.il").read_text(encoding="utf-8")
    code = pad_code + "\n" + code.replace(pad_marker, pad_marker + "\n(pedaBoardPadGeometry pad)")
    extra = (Path(__file__).parent / "resources/observe-technology.il").read_text(encoding="utf-8")
    schedules = (
        '(pedaRecord "inventory" (list "board_schedules"\n'
        '  (let ((rows nil) (value nil))\n'
        '    (foreach net (axlDBGetDesign)->nets\n'
        '      (setq value (axlSchedule net t))\n'
        '      (when (and value net->name (not (equal net->name "")))\n'
        '        (setq rows (cons (list net->name value) rows))))\n'
        '    (reverse rows))))'
    )
    net_classes = (
        '(pedaRecord "inventory" (list "board_net_classes"\n'
        "  (let ((rows nil) (domains '(physical spacing electrical)) (domain nil) "
        "(netClass nil) (net nil) (domainMembers nil) (netNames nil))\n"
        "    (foreach netClass (axlDBGetDesign)->netclass\n"
        "      (pedaObject netClass)\n"
        "      (setq domainMembers nil)\n"
        "      (foreach domain domains\n"
        "        (setq netNames nil)\n"
        "        (foreach net (axlDBGetDesign)->nets\n"
        "          (when (equal (axlNetClassGet net domain nil) netClass)\n"
        "            (setq netNames (cons net->name netNames))))\n"
        "        (setq domainMembers (cons (list domain (reverse netNames) ) domainMembers)))\n"
        "      (setq rows (cons (list netClass->name (reverse domainMembers)) rows)))\n"
        "    (reverse rows))))"
    )
    return code.replace(marker, extra + "\n" + schedules + "\n" + net_classes + "\n" + marker), (
        *required,
        "axlSchedule",
        "axlNetClassGet",
    )


def observe(source: Path, directory: Path, runtime: Runtime) -> shared.Observation:
    fingerprint = content_digest(source)
    code, required = program()
    runtime.run(directory, code, source=source, required=required)
    result = shared.read(directory / "observation.sexp")
    if content_digest(source) != fingerprint:
        raise PlainEDAError(
            "INPUT_CHANGED", "The native Board changed during observation.", str(source)
        )
    return result
