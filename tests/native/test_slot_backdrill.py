"""Independent slot/backdrill reopen facts and relocated TOML-only reconstruction."""

import os
import shutil
import unittest
from collections.abc import Mapping, Sequence
from decimal import Decimal as D
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from plaineda.core.transactions import content_digest
from plaineda.footprint.package import read as read_package
from plaineda.footprint.sources import Sources
from plaineda.native.allegro.build import build
from plaineda.native.allegro.build import verify as verify_build
from plaineda.native.allegro.contacts import related
from plaineda.native.allegro.observation import Foreign, NativeValue, Observation, observe, program
from plaineda.native.allegro.profile import verify as verify_runtime
from plaineda.native.allegro.runtime import Runtime
from plaineda.native.allegro.source_comparator import verify
from plaineda.native.allegro.source_reader import read
from tests.fixtures.slot_backdrill import sources

FIELDS = (
    "holeType",
    "drillSizeWidth",
    "drillSizeHeight",
    "drillDiameter",
    "drillFigureName",
    "drillFigureWidth",
    "drillFigureHeight",
    "backdrillDiameter",
    "backdrillFigureName",
    "backdrillFigureChar",
    "backdrillFigureWidth",
    "backdrillFigureHeight",
)
EXPECTED = {
    "HDI_OVAL": (
        "oval slot",
        ".5",
        "1.4",
        ".5",
        "OBLONG_Y",
        ".5",
        "1.4",
        None,
        None,
        None,
        None,
        None,
    ),
    "HDI_RECT": (
        "rectangle slot",
        ".6",
        "1.7",
        ".6",
        "RECTANGLE",
        ".6",
        "1.7",
        None,
        None,
        None,
        None,
        None,
    ),
    "HDI_BACK": (
        "circle_drill",
        "0",
        "0",
        ".5",
        "NULL",
        "0",
        "0",
        ".8",
        "CIRCLE",
        "BD",
        ".9",
        ".9",
    ),
}
NUMERIC = {1, 2, 3, 5, 6, 7, 10, 11}


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def scalar(value: NativeValue) -> D:
    if not isinstance(value, D | int) or isinstance(value, bool):
        raise AssertionError(f"Expected native numeric value: {value}")
    return D(value)


def sequence(value: NativeValue) -> tuple[NativeValue, ...]:
    if not isinstance(value, tuple):
        raise AssertionError(f"Expected native sequence: {value}")
    return value


def reference(value: NativeValue) -> str:
    if not isinstance(value, Foreign):
        raise AssertionError(f"Expected native reference: {value}")
    return value.representation


def literal_fields(rows: Sequence[Sequence[NativeValue]]) -> Sequence[Sequence[NativeValue]]:
    """Judge literal native facts without deriving expectations from Product code."""
    require(len(rows) == 3, "Expected exactly three padstacks.")
    require({row[0] for row in rows} == set(EXPECTED), "Padstack names differ.")
    for row in rows:
        require(len(row) == len(FIELDS) + 1, "Incomplete manufacturing row.")
        name = row[0]
        if not isinstance(name, str):
            raise AssertionError("Expected native padstack name.")
        for index, (actual, wanted) in enumerate(zip(row[1:], EXPECTED[name], strict=True)):
            if index in NUMERIC and wanted is not None:
                require(
                    isinstance(actual, D | int) and not isinstance(actual, bool),
                    f"Non-numeric {row[0]}.{FIELDS[index]}",
                )
                require(
                    abs(scalar(actual) - D(wanted)) <= D("1e-12"),
                    f"Changed {row[0]}.{FIELDS[index]}: {actual}",
                )
            else:
                require(actual == wanted, f"Changed {row[0]}.{FIELDS[index]}: {actual}")
    return rows


def extracted_facts(value: Sources) -> tuple[Mapping[str, object], tuple[tuple[object, ...], ...]]:
    """Compare authored HDI semantics while excluding native installation defaults."""
    recipes = {
        recipe.name: (
            recipe.usage, recipe.drill.kind, recipe.drill.width, recipe.drill.height,
            recipe.drill.manufacturing.backdrill,
            tuple((pad.selector, pad.category, pad.shape, pad.width, pad.height, pad.offset)
                  for pad in recipe.pads),
        ) for recipe in value.padstacks
    }
    pins = tuple(sorted((pin.number, pin.padstack.value, pin.position, pin.rotation, pin.mirrored)
                        for pin in value.pins))
    return recipes, pins


def independent_facts(observed: Observation) -> dict[str, object]:
    require(observed.design_type == ("SYMBOL", "PACKAGE"), "Wrong native design type.")
    parameters = dict(observed.parameters)["paramDesign"]
    require(
        parameters.get("units") == "millimeters" and parameters.get("accuracy") == 4,
        "Wrong native units/accuracy.",
    )
    design = observed.object(observed.root)
    recipes = related(design.attributes.get("padstacks"), observed)
    rows = tuple(
        (item.attributes.get("name"), *(item.attributes.get(field) for field in FIELDS))
        for item in recipes
    )
    literal_fields(rows)
    pins = related(design.attributes.get("pins"), observed)
    require(len(pins) == 3, "Physical pin inventory differs.")
    pin_facts: list[tuple[NativeValue, ...]] = []
    for number, recipe, x in (("1", "HDI_OVAL", 0), ("2", "HDI_RECT", 4), ("3", "HDI_BACK", 8)):
        matches = [pin for pin in pins if pin.attributes.get("number") == number]
        require(len(matches) == 1, "Missing or repeated physical terminal.")
        fields = matches[0].attributes
        require(fields.get("name") == recipe, "Pin recipe binding differs.")
        xy = sequence(fields.get("xy"))
        require(len(xy) == 2, "Missing pin position.")
        require(
            abs(scalar(xy[0]) - D(x)) <= D("1e-12") and abs(scalar(xy[1])) <= D("1e-12"),
            "Pin position differs.",
        )
        require(fields.get("net") is None, "Unexpected logical Net.")
        bounds = sequence(fields.get("bBox"))
        require(len(bounds) == 2, "Missing pin bounds.")
        expected_bounds = ((D(x) - D("1.5"), D("-1.5")),
                           (D(x) + D("1.5"), D("1.5")))
        observed_bounds = tuple(tuple(scalar(value) for value in sequence(point))
                                for point in bounds)
        require(observed_bounds == expected_bounds, "Physical pin bounds differ.")
        pin_facts.append((number, recipe, xy, observed_bounds))
    # These are native pad/pin geometry observations, not a machining-boundary proof.
    geometry: list[tuple[NativeValue, ...]] = []
    queries = sequence(dict(observed.inventory).get("pad_queries"))
    require(len(queries) == 3, "Missing pad geometry queries.")
    require(
        {reference(sequence(query)[0]) for query in queries} == {item.locator for item in recipes},
        "Pad geometry recipe inventory differs.",
    )
    for query in queries:
        recipe_ref, raw_views = sequence(query)
        views = tuple(sequence(view) for view in sequence(raw_views))
        recipe = observed.object(reference(recipe_ref)).attributes.get("name")
        for layer in ("ETCH/TOP", "ETCH/BOTTOM"):
            pad_matches = [
                ref
                for view_layer, category, ref in views
                if view_layer == layer and category == "REGULAR"
            ]
            require(len(pad_matches) == 1, "Missing conductor pad.")
            pad = observed.object(reference(pad_matches[0])).attributes
            require(pad.get("figureName") == "CIRCLE", "Conductor figure differs.")
            bounds = sequence(pad.get("bBox"))
            require(len(bounds) == 2, "Missing conductor bounds.")
            require(
                all(
                    abs(scalar(value) - D(wanted)) <= D("1e-12")
                    for point, target in zip(
                        bounds, (("-1.5", "-1.5"), ("1.5", "1.5")), strict=True
                    )
                    for value, wanted in zip(sequence(point), target, strict=True)
                ),
                "Conductor bounds differ.",
            )
            offset = pad.get("offset")
            require(offset == (0, 0), "Conductor offset differs.")
            geometry.append((recipe, layer, pad.get("figureName"), bounds, offset))
    return {
        "manufacturing": sorted(rows, key=lambda row: str(row[0])),
        "pins": sorted(pin_facts, key=lambda row: str(row[0])),
        "conductor_geometry": sorted(geometry, key=lambda row: (str(row[0]), str(row[1]))),
        "machining_boundary": "Not exposed by this observation; no envelope claim.",
    }


def tree_digest(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): content_digest(path)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


class Checkpoint(Protocol):
    def __call__(self, stage: str, **facts: object) -> None: ...


def _checkpoint(stage: str, **facts: object) -> None:
    pass


def generations(
    root: Path, runtime: Runtime, checkpoint: Checkpoint = _checkpoint
) -> dict[str, object]:
    expected = sources()
    active = root / "active-g1"
    package = expected.write(active / "source", active / "writer-state")
    source_manifest = package.manifest_path
    if source_manifest is None:
        raise AssertionError("Missing authored manifest.")
    require(
        verify(expected, Sources.resolved(read_package(source_manifest))) == (),
        "Authored package differs after disk read.",
    )
    checkpoint("g1_build", source=str(source_manifest))
    native = build(
        read_package(source_manifest), active / "result.dra", active / "build-state", runtime
    )
    checkpoint("g1_reopen", output=str(native.output))
    observed = observe(native.output, active / "independent", runtime)
    version = verify_runtime(active / "independent/runtime.sexp", program()[1])
    facts1 = independent_facts(observed)
    checkpoint("g1_verify_build", facts=facts1, version=version)
    verify_build(read_package(source_manifest), observed)
    checkpoint("g1_extract")
    actual = read(observed, expected.id, expected.name).sources
    require(extracted_facts(expected) == extracted_facts(actual),
            "G1 extracted HDI semantics differ from authored source.")
    extracted = actual.write(active / "extracted", active / "extract-state")
    extracted_manifest = extracted.manifest_path
    if extracted_manifest is None:
        raise AssertionError("Missing extracted manifest.")
    relocated = root / "relocated/nested/source"
    shutil.copytree(extracted.root, relocated)
    manifest = relocated / extracted_manifest.relative_to(extracted.root)
    require(
        all(path.suffix == ".toml" for path in relocated.rglob("*") if path.is_file()),
        "Relocated source must contain TOML only.",
    )
    before = tree_digest(relocated)
    fixed = Sources.resolved(read_package(manifest)).write(active / "fixed", active / "fixed-state")
    require(tree_digest(fixed.root) == before, "Canonical writer is not a fixed point.")
    retired = root / "retired-g1"
    active.rename(retired)
    require(not active.exists(), "G1 remains reachable at its original paths.")
    checkpoint("g2_build", source=str(manifest), retired=str(retired), source_hashes=before)
    g2 = root / "g2"
    native2 = build(read_package(manifest), g2 / "result.dra", g2 / "fresh-state", runtime)
    checkpoint("g2_reopen", output=str(native2.output))
    observed2 = observe(native2.output, g2 / "independent", runtime)
    version2 = verify_runtime(g2 / "independent/runtime.sexp", program()[1])
    facts2 = independent_facts(observed2)
    checkpoint("g2_verify_build", facts=facts2, version=version2)
    verify_build(read_package(manifest), observed2)
    checkpoint("g2_extract")
    actual2 = read(observed2, expected.id, expected.name).sources
    require(extracted_facts(expected) == extracted_facts(actual2)
            and extracted_facts(actual) == extracted_facts(actual2),
            "G2 extracted HDI semantics differ from G1 source.")
    require(facts1 == facts2, "Independent native facts differ between generations.")
    require(tree_digest(relocated) == before, "Relocated source changed.")
    checkpoint("complete", facts=facts2, source_hashes=before)
    return facts2


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro test.")
class SlotBackdrillTests(unittest.TestCase):
    def test_unequal_slots_and_explicit_backdrill_survive_source_only_rebuild(self) -> None:
        parent = Path(
            os.environ.get(
                "PLAINEDA_NATIVE_TEST_ROOT",
                str(Path(__file__).resolve().parents[2] / ".plaineda/native-tests"),
            )
        )
        root = parent / "slot-backdrill" / str(uuid4())
        root.mkdir(parents=True)
        print(f"Slot/backdrill evidence: {root}", flush=True)
        generations(root, Runtime.discover(timeout=120))
