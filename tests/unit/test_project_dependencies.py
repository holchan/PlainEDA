"""Project traversal follows declared sources without asserting assembly agreement."""

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from plaineda.application import Context, capture_project, registry
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.project import load_project
from plaineda.core.resolution import Provider, Resolver
from plaineda.core.source_graph import Edge, SourceGraph
from plaineda.project.sources import load, read

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests/fixtures/analysis/occurrence-contact"


@pytest.fixture
def assembly(tmp_path):
    destination = tmp_path / "design"
    shutil.copytree(FIXTURE, destination)
    return destination / "assembly/project.toml"


def command(path, action, cwd, *, machine=True, portable=False, expected_status=0):
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            str(ROOT / "plaineda.py"),
            "--_run",
            *(["--json"] if machine else []),
            action,
            str(path),
            *(["--portable"] if portable else []),
        ],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert result.returncode == expected_status, result.stdout + result.stderr
    return json.loads(result.stdout) if machine else result.stdout


def paths(snapshot):
    return {item.path for item in snapshot.inputs}


def test_commands_trace_exact_closure_from_another_directory(assembly, tmp_path):
    unrelated = assembly.with_name("unrelated.toml")
    unrelated.write_text("not valid TOML [", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    graph = command(assembly, "graph", outside)
    refs = command(assembly, "refs", outside)
    assert graph == refs
    assert graph["domain"] == "project"
    assert not {"components", "nets", "valid"} & graph.keys()
    expected = {
        assembly,
        *(
            assembly.parent / name
            for name in (
                "schematic.toml",
                "board.toml",
                "top.toml",
                "channel.toml",
                "resistor.toml",
            )
        ),
    }
    for name in ("connector-2", "r0402"):
        footprint = assembly.parent.parent / "footprints" / name
        expected.update(footprint.rglob("*.toml"))
    inputs = graph["inputs"]
    assert {Path(item["path"]) for item in inputs} == expected
    assert len(inputs) == len(expected)
    for item in inputs:
        payload = Path(item["path"]).read_bytes()
        framed = (0).to_bytes(8, "big") + len(payload).to_bytes(8, "big") + payload
        assert item["digest"] == hashlib.sha256(framed).hexdigest()
    for name in ("schematic.toml", "board.toml"):
        assert {
            "owner": str(assembly),
            "target": str(assembly.with_name(name)),
            "relationship": "ref",
        } in graph["edges"]
    loaded = registry().dependencies(assembly, Context(Resolver(())))
    assert graph["snapshot_digest"] == loaded.snapshot.digest == load(assembly).snapshot.digest
    human_graph = command(assembly, "graph", outside, machine=False)
    human_refs = command(assembly, "refs", outside, machine=False)
    assert "Project: Repeated channel loads" in human_graph
    for name in ("schematic.toml", "board.toml"):
        assert f"{assembly} --ref--> {assembly.with_name(name)}" in human_graph
        assert f"Shared reference: {assembly.with_name(name)}" in human_refs
    validated = command(assembly, "validate", outside, portable=True)
    assert (validated["components"], validated["nets"], validated["valid"]) == (3, 2, True)


@pytest.mark.parametrize("child", [None, "board", "schematic"])
def test_optional_designs_are_traversed_but_assembly_requires_both(assembly, child):
    assembly.write_text(
        'schema = "plaineda/project/1"\nname = "Preferences"\nunits = "mil"\n'
        + (f'{child} = "{child}.toml"\n' if child else ""),
        encoding="utf-8",
    )
    captured = load(assembly)
    assert captured.project.units == "mil"
    assert (captured.board is not None) == (child == "board")
    assert (captured.schematic is not None) == (child == "schematic")
    if child is None:
        assert paths(captured.snapshot) == {assembly}
    else:
        assert assembly.with_name(f"{child}.toml") in paths(captured.snapshot)
        other = "schematic" if child == "board" else "board"
        assert assembly.with_name(f"{other}.toml") not in paths(captured.snapshot)
        assert len(captured.snapshot.inputs) > 2
    with pytest.raises(PlainEDAError) as caught:
        capture_project(assembly, SourceGraph())
    assert caught.value.diagnostic.code == "PROJECT_CROSS_DOMAIN_INCOMPLETE"
    assert caught.value.diagnostic.location == str(assembly)
    report = command(assembly, "graph", assembly.parent)
    assert len(report["inputs"]) == len(captured.snapshot.inputs)


def test_valid_designs_with_component_disagreement_still_expose_dependencies(assembly, tmp_path):
    board = assembly.with_name("board.toml")
    board.write_text(board.read_text(encoding="utf-8").replace("R201", "R202"), encoding="utf-8")
    for action in ("graph", "refs"):
        report = command(assembly, action, tmp_path)
        assert str(board) in {item["path"] for item in report["inputs"]}
        assert "valid" not in report
    captured = load(assembly)
    assert captured.board is not None
    assert "R202" in {component.refdes for component in captured.board.placement.components}
    with pytest.raises(PlainEDAError) as caught:
        capture_project(assembly, SourceGraph())
    assert caught.value.diagnostic.code == "PROJECT_COMPONENT_MISMATCH"


@pytest.mark.parametrize("broken", ["missing", "malformed"])
@pytest.mark.parametrize("child", ["board", "schematic"])
def test_forwarded_project_keeps_child_owners_and_located_failures(
    assembly, tmp_path, broken, child
):
    entry = tmp_path / "selection/project.toml"
    entry.parent.mkdir()
    entry.write_text('ref = "../design/assembly/project.toml"\n', encoding="utf-8")
    captured = load(entry)
    assert captured.project.path == assembly
    assert captured.board_path == assembly.with_name("board.toml")
    assert captured.schematic_path == assembly.with_name("schematic.toml")
    assert paths(captured.snapshot) == paths(load(assembly).snapshot) | {entry}
    assert Edge(str(entry), str(assembly), "ref") in captured.snapshot.edges
    assert capture_project(entry, SourceGraph(portable=True)).report.require("components") == 3
    assert load_project(entry).snapshot.inputs != captured.snapshot.inputs
    command(entry, "graph", tmp_path)
    selected = assembly.with_name(f"{child}.toml")
    if broken == "missing":
        selected.unlink()
    else:
        selected.write_text("schema = [", encoding="utf-8")
    for operation in (load, lambda path: registry().dependencies(path, Context(Resolver(())))):
        with pytest.raises(PlainEDAError) as caught:
            operation(entry)
        assert caught.value.diagnostic.code == (
            "SOURCE_NOT_FOUND" if broken == "missing" else "INVALID_TOML"
        )
        assert caught.value.diagnostic.location == str(selected)
    # Preference selection remains independent of the broken child.
    preferences = load_project(entry)
    assert paths(preferences.snapshot) == {entry, assembly}
    preferences.snapshot.verify()
    with pytest.raises(PlainEDAError) as caught:
        captured.snapshot.verify()
    assert caught.value.diagnostic.code == "INPUT_CHANGED"
    assert caught.value.diagnostic.location == str(selected)
    diagnostic = command(entry, "refs", tmp_path, expected_status=1)
    assert diagnostic["error"] == ("SOURCE_NOT_FOUND" if broken == "missing" else "INVALID_TOML")
    assert diagnostic["location"] == str(selected)


@pytest.mark.parametrize("selected", ["board.toml", "resistor.toml", "project.toml"])
def test_captured_inputs_are_guarded_while_unrelated_edits_are_ignored(assembly, selected):
    captured = load(assembly)
    unrelated = assembly.with_name("unrelated.toml")
    unrelated.write_text("invalid [", encoding="utf-8")
    captured.snapshot.verify()
    changed = assembly.with_name(selected)
    changed.write_text(changed.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(PlainEDAError) as caught:
        captured.snapshot.verify()
    assert caught.value.diagnostic.code == "INPUT_CHANGED"
    assert caught.value.diagnostic.location == str(changed)
    assert load(assembly).snapshot.digest != captured.snapshot.digest


def test_cached_reads_retain_their_own_closure_on_a_shared_graph(assembly):
    graph = SourceGraph()
    first = load(assembly, graph)
    unrelated = assembly.with_name("unrelated.toml")
    unrelated.write_text('name = "Outside"\n', encoding="utf-8")
    graph.document(unrelated)
    second = load(assembly, graph)
    assert first.snapshot == second.snapshot
    assert unrelated not in paths(second.snapshot)
    assert unrelated in paths(graph.snapshot())
    assert read(first.project, SourceGraph()).snapshot == first.snapshot


def test_consulted_library_indexes_are_guarded_for_forwarder_and_children(assembly, tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    index = library / "plaineda-library.toml"
    index.write_text(
        'schema = "plaineda/library-index/1"\nartifacts = [\n'
        '  {id = "project:assembly", path = "../design/assembly/project.toml"},\n'
        '  {id = "board:assembly", path = "../design/assembly/board.toml"},\n]\n',
        encoding="utf-8",
    )
    entry = tmp_path / "selected.toml"
    entry.write_text('ref = "project:assembly"\n', encoding="utf-8")
    assembly.write_text(
        assembly.read_text(encoding="utf-8").replace("board.toml", "board:assembly"),
        encoding="utf-8",
    )
    resolver = Resolver((Provider("local", library), Provider("empty", tmp_path / "empty")))
    captured = load(entry, resolver.source_graph(portable=True))
    assert paths(captured.snapshot) >= {entry, assembly, index}
    assert [item.path for item in captured.snapshot.inputs].count(index) == 1
    assert (
        Edge(str(index), str(assembly.with_name("board.toml")), "library")
        in captured.snapshot.edges
    )
    loaded = registry().dependencies(entry, Context(resolver), portable=True)
    assert loaded.snapshot == captured.snapshot
    # A Project selected directly by library locator also retains that selection's index.
    direct = registry().dependencies(Path("project:assembly"), Context(resolver))
    assert index in paths(direct.snapshot)
    index.write_text(index.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    for snapshot in (captured.snapshot, loaded.snapshot, direct.snapshot):
        with pytest.raises(PlainEDAError) as caught:
            snapshot.verify()
        assert caught.value.diagnostic.code == "INPUT_CHANGED"
        assert caught.value.diagnostic.location == str(index)


def test_project_composition_is_refused(assembly, tmp_path):
    composed = tmp_path / "project.toml"
    composed.write_text('compose = [{source = "design/assembly/project.toml"}]\n', encoding="utf-8")
    with pytest.raises(PlainEDAError) as caught:
        load(composed)
    assert caught.value.diagnostic.code == "COMPOSITION_SCOPE_UNSUPPORTED"
    with pytest.raises(PlainEDAError) as caught:
        registry().dependencies(composed, Context(Resolver(())))
    assert caught.value.diagnostic.code == "COMPOSITION_SCOPE_UNSUPPORTED"


def test_forwarder_edits_invalidate_the_captured_selection(assembly, tmp_path):
    entry = tmp_path / "selected.toml"
    entry.write_text('ref = "design/assembly/project.toml"\n', encoding="utf-8")
    captured = load(entry)
    entry.write_text(entry.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(PlainEDAError) as caught:
        captured.snapshot.verify()
    assert caught.value.diagnostic.code == "INPUT_CHANGED"
    assert caught.value.diagnostic.location == str(entry)


def test_absolute_child_can_be_read_but_is_refused_in_portable_mode(assembly):
    assembly.write_text(
        assembly.read_text(encoding="utf-8").replace(
            'board = "board.toml"', f'board = "{assembly.with_name("board.toml").as_posix()}"'
        ),
        encoding="utf-8",
    )
    assert load(assembly).board is not None
    with pytest.raises(PlainEDAError) as caught:
        load(assembly, SourceGraph(portable=True))
    assert caught.value.diagnostic.code == "PROJECT_PATH_NOT_PORTABLE"
    assert caught.value.diagnostic.location == str(assembly)


def test_nonproject_dependency_dispatch_keeps_domain_codec_behavior(assembly):
    context = Context(Resolver(()))
    for source in (assembly.with_name("resistor.toml"), assembly.parent.parent / "study.toml"):
        expected = registry().load(source, context)
        actual = registry().dependencies(source, context)
        assert actual.domain == expected.domain
        assert actual.document == expected.document
        assert actual.snapshot == expected.snapshot
