"""Acquire named XSection memberships and Zone closure alongside the full audit."""

from pathlib import Path

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.transactions import content_digest
from plaineda.native.allegro import observation as shared
from plaineda.native.allegro.runtime import Runtime


def program() -> tuple[str, tuple[str, ...]]:
    schedules = (
        '(pedaRecord "inventory" (list "board_schedules"\n'
        "  (let ((rows nil) (value nil))\n"
        "    (foreach net (axlDBGetDesign)->nets\n"
        "      (setq value (axlSchedule net t))\n"
        '      (when (and value net->name (not (equal net->name "")))\n'
        "        (setq rows (cons (list net->name value) rows))))\n"
        "    (reverse rows))))"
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
    class_pairs = (
        '(pedaRecord "inventory" (list "board_class_pairs"\n'
        "  (let ((rows nil) (table nil) (first nil) (second nil) (region nil) "
        "(physical nil) (spacing nil) (sameNet nil))\n"
        "    (foreach table (axlCnsClassTableFind 'classClass)\n"
        "      (setq first (if table->netclass1 table->netclass1->name nil))\n"
        "      (setq second (if table->netclass2 table->netclass2->name nil))\n"
        "      (setq region (if table->region table->region->name nil))\n"
        "      (setq physical (if table->physical table->physical->name nil))\n"
        "      (setq spacing table->spacing)\n"
        "      (setq sameNet table->sameNet)\n"
        "      (setq rows (cons (list first second region physical spacing sameNet) rows)))\n"
        "    (reverse rows))))"
    )
    class_class_region_pairs = (
        '(pedaRecord "inventory" (list "board_class_class_region_pairs"\n'
        "  (let ((rows nil) (table nil) (first nil) (second nil) (region nil) "
        "(physical nil) (spacing nil) (sameNet nil))\n"
        "    (foreach table (axlCnsClassTableFind 'classClassRegion)\n"
        "      (setq first (if table->netclass1 table->netclass1->name nil))\n"
        "      (setq second (if table->netclass2 table->netclass2->name nil))\n"
        "      (setq region (if table->region table->region->name nil))\n"
        "      (setq physical table->physical)\n"
        "      (setq spacing table->spacing)\n"
        "      (setq sameNet table->sameNet)\n"
        "      (setq rows (cons (list first second region physical spacing sameNet) rows)))\n"
        "    (reverse rows))))"
    )
    other_class_table_scopes = (
        '(pedaRecord "inventory" (list "board_other_class_table_scopes"\n'
        "  (let ((classRegions (axlCnsClassTableFind 'classRegion))\n"
        "        (classClassRegions (axlCnsClassTableFind 'classClassRegion)))\n"
        "    (list (if classRegions (length classRegions) 0)\n"
        "          (if classClassRegions (length classClassRegions) 0)))))"
    )
    regions = (
        '(pedaRecord "inventory" (list "board_regions"\n'
        "  (let ((names nil) (region nil))\n"
        "    (foreach region (axlDBGetDesign)->region\n"
        "      (pedaObject region)\n"
        "      (setq names (cons region->name names)))\n"
        "    (reverse names))))"
    )
    region_class_rules = (
        '(pedaRecord "inventory" (list "board_region_class_rules"\n'
        "  (let ((rows nil) (table nil) (first nil) (second nil) (region nil) "
        "(physical nil) (spacing nil) (sameNet nil))\n"
        "    (foreach table (axlCnsClassTableFind 'classRegion)\n"
        "      (setq first (if table->netclass1 table->netclass1->name nil))\n"
        "      (setq second (if table->netclass2 table->netclass2->name nil))\n"
        "      (setq region (if table->region table->region->name nil))\n"
        "      (setq physical table->physical)\n"
        "      (setq spacing table->spacing)\n"
        "      (setq sameNet table->sameNet)\n"
        "      (setq rows (cons (list first second region physical spacing sameNet) rows)))\n"
        "    (reverse rows))))"
    )
    resources = Path(__file__).parent / "resources"
    pad_geometry = shared.Read(
        "(pedaBoardPadGeometry pad)",
        (
            "axlPathGetWidth",
            "axlPathGetPathSegs",
            "axlPathSegGetEndPoint",
            "axlPathSegGetArcCenter",
            "axlPathSegGetArcClockwise",
            "axlPathSegGetWidth",
        ),
        (resources / "observe-pads.il").read_text(encoding="utf-8"),
    )
    technology = shared.Read(
        (resources / "observe-technology.il").read_text(encoding="utf-8"),
        ("axlXSectionGet", "axlMaterialGet"),
    )
    return shared.compose(
        single_relations=(*shared.SINGLE_RELATIONS, "compdef", "symbol"),
        collection_relations=(
            *shared.COLLECTION_RELATIONS,
            "region",
            "functions",
            "instances",
            "ratsnest",
            "netGroup",
            "pinpair",
        ),
        mixed_relations=("bus",),
        pad_reads=(pad_geometry,),
        final_inventories=(
            technology,
            shared.Read(schedules, ("axlSchedule",)),
            shared.Read(net_classes, ("axlNetClassGet",)),
            shared.Read(class_pairs, ("axlCnsClassTableFind",)),
            shared.Read(class_class_region_pairs, ("axlCnsClassTableFind",)),
            shared.Read(other_class_table_scopes, ("axlCnsClassTableFind",)),
            shared.Read(regions),
            shared.Read(region_class_rules, ("axlCnsClassTableFind",)),
        ),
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
