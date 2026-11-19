"""One bounded Allegro probe for native equality-preserving Net overrides."""

import os
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from plaineda.board import engine
from plaineda.board import model as m
from plaineda.board.comparison import compare
from plaineda.board.source import blank, from_data, load, write_source
from plaineda.core.constraints import ConstraintRule, CSet
from plaineda.core.transactions import content_digest
from plaineda.native.allegro.board import connections
from plaineda.native.allegro.board.observation import observe
from plaineda.native.allegro.board.port import AllegroBoardPort
from plaineda.native.allegro.profile import BASE_FUNCTIONS
from plaineda.native.allegro.runtime import Runtime
from tests.native.test_board import retire

ROOT = Path(__file__).resolve().parents[2]


def net_observation(observed, name: str):
    matches = [
        item
        for item in observed.objects
        if item.attributes.get("objType") == "net" and item.attributes.get("name") == name
    ]
    if len(matches) != 1:
        raise AssertionError(f"Expected one observed net {name!r}, got {len(matches)}")
    return matches[0]


def property_rows(item, name: str):
    raw = item.properties
    if raw is None:
        return ()
    if not isinstance(raw, tuple):
        raise AssertionError(f"Native properties for {item.locator} are not an observed tuple")
    return tuple(row for row in raw if isinstance(row, tuple) and row and row[0] == name)


def design_value(row) -> Decimal:
    value = row[1]
    if not isinstance(value, str):
        raise AssertionError(f"Expected a unit-bearing native property, got {value!r}")
    fields = value.split()
    if len(fields) != 2 or fields[1].upper() != "MM":
        raise AssertionError(f"Expected millimeter design units, got {value!r}")
    return Decimal(fields[0])


@unittest.skipUnless(os.environ.get("PLAINEDA_NATIVE_TESTS") == "1", "Opt-in Allegro Board test.")
class Task179Rel1017ProbeTests(unittest.TestCase):
    def test_three_net_minimum_width_overrides_reopen_extract_source_only_generation_two(self):
        """Exercise per-Net width ownership beyond the former two-owner cap."""
        configured_root = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = configured_root / f"task179-three-net-width-overrides-{uuid4()}"
        root.mkdir(parents=True)
        names_and_values = (
            ("NET_A", Decimal("0.2")),
            ("NET_B", Decimal("0.35")),
            ("NET_C", Decimal("0.4")),
        )
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            logical=m.BoardLogical(
                nets=tuple(
                    m.Net(name, classes=m.NetClassMemberships(physical="POWER_RAILS"))
                    for name, _ in names_and_values
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "CLASS_POWER",
                        "physical",
                        (ConstraintRule("width_min", Decimal("0.2")),),
                    ),
                ),
                net_classes=(
                    m.NetClass("POWER_RAILS", m.NetClassDomain.PHYSICAL, "CLASS_POWER"),
                ),
                overrides=tuple(
                    m.ConstraintOverride(
                        m.Target(net=name),
                        m.ConstraintValues(minimum_width=value),
                        m.ConstraintFamily.PHYSICAL,
                    )
                    for name, value in names_and_values
                ),
            ),
        )
        source = write_source(authored, root / "authored" / "board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        self.assertEqual(runtime.release, "25.1")
        print(
            f"Task179 three-Net local minimum-width overrides: Allegro {runtime.release} S010; "
            f"{runtime.product}; {root}",
            flush=True,
        )
        port = AllegroBoardPort(runtime)

        def assert_native_widths(board_path: Path, label: str) -> None:
            observed = observe(board_path, root / label, runtime)
            for name, expected in names_and_values:
                net = net_observation(observed, name)
                rows = property_rows(net, "MIN_LINE_WIDTH")
                self.assertEqual(len(rows), 1, name)
                self.assertEqual(design_value(rows[0]), expected, name)

        first = engine.build(source, root / "first.brd", root / "first-state", port)
        assert_native_widths(first, "first-independent-reopen")
        generation_one = engine.extract(
            first, root / "generation-one", root / "first-state", port
        )
        first_source = load(generation_one).value
        self.assertEqual(first_source.constraints.overrides, authored.constraints.overrides)
        self.assertEqual(compare(authored, first_source), ())
        self.assertEqual(content_digest(source.parent), source_guard)

        retire(root, first, "retired-first.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(
            generation_one, root / "second.brd", root / "second-state", port
        )
        assert_native_widths(second, "second-independent-reopen")
        generation_two = engine.extract(
            second, root / "generation-two", root / "second-state", port
        )
        second_source = load(generation_two).value
        self.assertEqual(second_source.constraints.overrides, authored.constraints.overrides)
        self.assertEqual(compare(authored, second_source), ())

    def test_two_net_width_overrides_reopen_extract_and_source_only_generation_two(self):
        """Keep equal inherited presence and a distinct value on separate Net owners."""
        configured_root = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = configured_root / f"task179-two-net-width-overrides-{uuid4()}"
        root.mkdir(parents=True)
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "NET_A",
                        classes=m.NetClassMemberships(physical="POWER_RAILS"),
                    ),
                    m.Net(
                        "NET_B",
                        classes=m.NetClassMemberships(physical="POWER_RAILS"),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "CLASS_POWER",
                        "physical",
                        (ConstraintRule("width_min", Decimal("0.2")),),
                    ),
                ),
                net_classes=(
                    m.NetClass("POWER_RAILS", m.NetClassDomain.PHYSICAL, "CLASS_POWER"),
                ),
                overrides=(
                    m.ConstraintOverride(
                        m.Target(net="NET_A"),
                        m.ConstraintValues(minimum_width=Decimal("0.2")),
                        m.ConstraintFamily.PHYSICAL,
                    ),
                    m.ConstraintOverride(
                        m.Target(net="NET_B"),
                        m.ConstraintValues(minimum_width=Decimal("0.35")),
                        m.ConstraintFamily.PHYSICAL,
                    ),
                ),
            ),
        )
        source = write_source(authored, root / "authored" / "board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        self.assertEqual(runtime.release, "25.1")
        print(
            f"Task179 two-Net local width overrides: Allegro {runtime.release} S010; "
            f"{runtime.product}; {root}",
            flush=True,
        )
        port = AllegroBoardPort(runtime)

        def assert_native_widths(board_path: Path, label: str) -> None:
            observed = observe(board_path, root / label, runtime)
            for name, expected in (("NET_A", Decimal("0.2")), ("NET_B", Decimal("0.35"))):
                net = net_observation(observed, name)
                rows = property_rows(net, "MIN_LINE_WIDTH")
                self.assertEqual(len(rows), 1, name)
                self.assertEqual(design_value(rows[0]), expected, name)

        first = engine.build(source, root / "first.brd", root / "first-state", port)
        assert_native_widths(first, "first-independent-reopen")
        generation_one = engine.extract(
            first, root / "generation-one", root / "first-state", port
        )
        first_source = load(generation_one).value
        self.assertEqual(first_source.constraints.overrides, authored.constraints.overrides)
        self.assertEqual(compare(authored, first_source), ())
        self.assertEqual(content_digest(source.parent), source_guard)

        retire(root, first, "retired-first.brd")
        retire(root, source.parent, "retired-authored")
        second = engine.build(
            generation_one, root / "second.brd", root / "second-state", port
        )
        assert_native_widths(second, "second-independent-reopen")
        generation_two = engine.extract(
            second, root / "generation-two", root / "second-state", port
        )
        second_source = load(generation_two).value
        self.assertEqual(second_source.constraints.overrides, authored.constraints.overrides)
        self.assertEqual(compare(authored, second_source), ())

    def test_product_source_build_extract_and_source_only_generation_two(self):
        configured_root = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = configured_root / f"task179-rel1-017-product-{uuid4()}"
        root.mkdir(parents=True)
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "NET_A",
                        classes=m.NetClassMemberships(physical="POWER_RAILS"),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "CLASS_POWER",
                        "physical",
                        (ConstraintRule("width_min", Decimal("0.2")),),
                    ),
                ),
                net_classes=(
                    m.NetClass("POWER_RAILS", m.NetClassDomain.PHYSICAL, "CLASS_POWER"),
                ),
                overrides=(
                    m.ConstraintOverride(
                        m.Target(net="NET_A"),
                        m.ConstraintValues(minimum_width=Decimal("0.2")),
                        m.ConstraintFamily.PHYSICAL,
                    ),
                ),
            ),
        )
        source = write_source(authored, root / "authored" / "board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        print(
            f"Task179 REL1-017 Product roundtrip: Allegro {runtime.release}; "
            f"{runtime.product}; {root}",
            flush=True,
        )
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "first-state", port)
        extracted = engine.extract(first, root / "generation-one", root / "first-state", port)
        first_source = load(extracted).value
        self.assertEqual(first_source.constraints.overrides, authored.constraints.overrides)
        self.assertEqual(compare(authored, first_source), ())
        self.assertEqual(content_digest(source.parent), source_guard)

        second = engine.build(extracted, root / "second.brd", root / "second-state", port)
        repeated = engine.extract(second, root / "generation-two", root / "second-state", port)
        second_source = load(repeated).value
        self.assertEqual(second_source.constraints.overrides, authored.constraints.overrides)
        self.assertEqual(compare(authored, second_source), ())

    def test_min_line_width_presence_is_independent_of_inherited_equal_value(self):
        configured_root = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = configured_root / f"task179-rel1-017-{uuid4()}"
        root.mkdir(parents=True)
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "NET_A",
                        classes=m.NetClassMemberships(physical="POWER_RAILS"),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "CLASS_POWER",
                        "physical",
                        (ConstraintRule("width_min", Decimal("0.2")),),
                    ),
                ),
                net_classes=(
                    m.NetClass("POWER_RAILS", m.NetClassDomain.PHYSICAL, "CLASS_POWER"),
                ),
            ),
        )
        source = write_source(authored, root / "authored" / "board.toml")
        runtime = Runtime.discover(timeout=240)
        print(
            f"Task179 REL1-017 Allegro probe: version={runtime.release}; "
            f"product={runtime.product}; root={runtime.root}; directory={root}",
            flush=True,
        )
        port = AllegroBoardPort(runtime)
        inherited = engine.build(source, root / "inherited-only.brd", root / "state", port)
        inherited_observation = observe(inherited, root / "inherited-reopen", runtime)
        inherited_net = net_observation(inherited_observation, "NET_A")
        self.assertEqual(property_rows(inherited_net, "MIN_LINE_WIDTH"), ())

        add_template = "\n".join(
            (
                "(setq selected nil)",
                "(foreach net (axlDBGetDesign)->nets "
                '(when (equal net->name "NET_A") (setq selected net)))',
                '(unless selected (error "NET_A_MISSING"))',
                '(unless (axlDBAddProp (list selected) '
                '(list (list "MIN_LINE_WIDTH" {value}))) '
                '(error "MIN_LINE_WIDTH_ADD_FAILED"))',
                '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
                '(error "SAVE_FAILED"))',
            )
        )

        def save_override(label: str, value: str, input_board: Path):
            directory = root / label
            runtime.run(
                directory,
                add_template.format(value=value),
                source=input_board,
                required=(*BASE_FUNCTIONS, "axlDBAddProp"),
            )
            result = directory / "result.brd"
            return result, observe(result, root / f"{label}-independent-reopen", runtime)

        equal, equal_observation = save_override("equal-override", "0.2", inherited)
        equal_net = net_observation(equal_observation, "NET_A")
        equal_rows = property_rows(equal_net, "MIN_LINE_WIDTH")
        self.assertEqual(len(equal_rows), 1)
        self.assertEqual(design_value(equal_rows[0]), Decimal("0.2"))

        different, different_observation = save_override("different-override", "0.35", inherited)
        different_net = net_observation(different_observation, "NET_A")
        different_rows = property_rows(different_net, "MIN_LINE_WIDTH")
        self.assertEqual(len(different_rows), 1)
        self.assertEqual(design_value(different_rows[0]), Decimal("0.35"))

        removal_dir = root / "remove-override"
        runtime.run(
            removal_dir,
            "\n".join(
                (
                    "(setq selected nil)",
                    "(foreach net (axlDBGetDesign)->nets "
                    '(when (equal net->name "NET_A") (setq selected net)))',
                    '(unless selected (error "NET_A_MISSING"))',
                    '(unless (axlDBDeleteProp selected "MIN_LINE_WIDTH") '
                    '(error "MIN_LINE_WIDTH_DELETE_FAILED"))',
                    '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
                    '(error "SAVE_FAILED"))',
                )
            ),
            source=equal,
            required=(*BASE_FUNCTIONS, "axlDBDeleteProp"),
        )
        removed = removal_dir / "result.brd"
        removed_observation = observe(removed, root / "removed-independent-reopen", runtime)
        removed_net = net_observation(removed_observation, "NET_A")
        self.assertEqual(property_rows(removed_net, "MIN_LINE_WIDTH"), ())

        observations = (
            inherited_observation,
            equal_observation,
            different_observation,
            removed_observation,
        )
        expected_class = m.NetClass("POWER_RAILS", m.NetClassDomain.PHYSICAL, "CLASS_POWER")
        for observed in observations:
            classes, memberships = connections.read_net_classes(observed)
            self.assertIn(expected_class, classes)
            self.assertEqual(memberships["NET_A"].physical, "POWER_RAILS")
        repeated = observe(inherited, root / "inherited-repeat", runtime)
        repeated_net = net_observation(repeated, "NET_A")
        self.assertEqual(property_rows(repeated_net, "MIN_LINE_WIDTH"), ())
        self.assertTrue(all(path.is_file() for path in (inherited, equal, different, removed)))


    def test_max_line_width_builtin_net_property_survives_independent_reopen(self):
        configured_root = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = configured_root / f"task179-max-line-width-probe-{uuid4()}"
        root.mkdir(parents=True)
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "NET_A",
                        classes=m.NetClassMemberships(physical="POWER_RAILS"),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "CLASS_POWER",
                        "physical",
                        (ConstraintRule("width_min", Decimal("0.2")),),
                    ),
                ),
                net_classes=(
                    m.NetClass("POWER_RAILS", m.NetClassDomain.PHYSICAL, "CLASS_POWER"),
                ),
            ),
        )
        source = write_source(authored, root / "authored" / "board.toml")
        self.assertNotIn("MAX_LINE_WIDTH", source.read_text(encoding="utf-8"))
        runtime = Runtime.discover(timeout=240)
        base = engine.build(
            source, root / "base.brd", root / "base-state", AllegroBoardPort(runtime)
        )
        print(
            f"Task179 MAX_LINE_WIDTH probe: version={runtime.release}; "
            f"product={runtime.product}; root={runtime.root}; directory={root}",
            flush=True,
        )
        add_directory = root / "add-max-width"
        runtime.run(
            add_directory,
            "\n".join(
                (
                    "(setq selected nil)",
                    "(foreach net (axlDBGetDesign)->nets "
                    '(when (equal net->name "NET_A") (setq selected net)))',
                    '(unless selected (error "NET_A_MISSING"))',
                    '(setq affected (axlDBAddProp (list selected) '
                    '(list (list "MAX_LINE_WIDTH" 0.45))))',
                    '(printf "MAX_LINE_WIDTH_ADD_RESULT=%L\\n" affected)',
                    '(unless affected (error "MAX_LINE_WIDTH_ADD_FAILED"))',
                    '(unless (axlSaveDesign ?design "result.brd" ?noMru t ?noConfirm t) '
                    '(error "SAVE_FAILED"))',
                )
            ),
            source=base,
            required=(*BASE_FUNCTIONS, "axlDBAddProp"),
        )
        result = add_directory / "result.brd"
        observed = observe(result, root / "independent-reopen", runtime)
        net = net_observation(observed, "NET_A")
        rows = property_rows(net, "MAX_LINE_WIDTH")
        self.assertEqual(len(rows), 1)
        self.assertEqual(design_value(rows[0]), Decimal("0.45"))
        classes, memberships = connections.read_net_classes(observed)
        self.assertIn(
            m.NetClass("POWER_RAILS", m.NetClassDomain.PHYSICAL, "CLASS_POWER"), classes
        )
        self.assertEqual(memberships["NET_A"].physical, "POWER_RAILS")
        self.assertTrue(result.is_file())

    def test_maximum_width_typed_source_build_reopen_extract_source_only_generation_two(self):
        configured_root = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = configured_root / f"task179-maximum-width-source-roundtrip-{uuid4()}"
        root.mkdir(parents=True)
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "NET_A",
                        classes=m.NetClassMemberships(physical="POWER_RAILS"),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "CLASS_POWER",
                        "physical",
                        (ConstraintRule("width_min", Decimal("0.2")),),
                    ),
                ),
                net_classes=(
                    m.NetClass("POWER_RAILS", m.NetClassDomain.PHYSICAL, "CLASS_POWER"),
                ),
                overrides=(
                    m.ConstraintOverride(
                        m.Target(net="NET_A"),
                        m.ConstraintValues(maximum_width=Decimal("0.45")),
                        m.ConstraintFamily.PHYSICAL,
                    ),
                ),
            ),
        )
        source = write_source(authored, root / "authored" / "board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        print(
            f"Task179 typed MAX_LINE_WIDTH roundtrip: version={runtime.release}; "
            f"product={runtime.product}; root={runtime.root}; directory={root}",
            flush=True,
        )
        port = AllegroBoardPort(runtime)
        first = engine.build(source, root / "first.brd", root / "first-state", port)
        first_observation = observe(first, root / "first-independent-reopen", runtime)
        first_net = net_observation(first_observation, "NET_A")
        first_rows = property_rows(first_net, "MAX_LINE_WIDTH")
        self.assertEqual(len(first_rows), 1)
        self.assertEqual(design_value(first_rows[0]), Decimal("0.45"))
        generation_one = engine.extract(
            first, root / "generation-one", root / "first-state", port
        )
        first_source = load(generation_one).value
        self.assertEqual(first_source.constraints.overrides, authored.constraints.overrides)
        self.assertEqual(compare(authored, first_source), ())

        second = engine.build(
            generation_one, root / "second.brd", root / "second-state", port
        )
        second_observation = observe(second, root / "second-independent-reopen", runtime)
        second_net = net_observation(second_observation, "NET_A")
        second_rows = property_rows(second_net, "MAX_LINE_WIDTH")
        self.assertEqual(len(second_rows), 1)
        self.assertEqual(design_value(second_rows[0]), Decimal("0.45"))
        generation_two = engine.extract(
            second, root / "generation-two", root / "second-state", port
        )
        second_source = load(generation_two).value
        self.assertEqual(second_source.constraints.overrides, authored.constraints.overrides)
        self.assertEqual(compare(authored, second_source), ())
        self.assertEqual(content_digest(source.parent), source_guard)

    def test_combined_local_widths_survive_reopen_extract_and_source_only_generation_two(self):
        configured_root = Path(
            os.environ.get("PLAINEDA_NATIVE_TEST_ROOT", str(ROOT / ".plaineda/native-tests"))
        )
        root = configured_root / f"task179-combined-width-source-roundtrip-{uuid4()}"
        root.mkdir(parents=True)
        authored = replace(
            from_data(blank(unit="mm", accuracy=4)),
            logical=m.BoardLogical(
                nets=(
                    m.Net(
                        "NET_A",
                        classes=m.NetClassMemberships(physical="POWER_RAILS"),
                    ),
                )
            ),
            constraints=m.BoardConstraints(
                csets=(
                    CSet(
                        "CLASS_POWER",
                        "physical",
                        (ConstraintRule("width_min", Decimal("0.2")),),
                    ),
                ),
                net_classes=(
                    m.NetClass("POWER_RAILS", m.NetClassDomain.PHYSICAL, "CLASS_POWER"),
                ),
                overrides=(
                    m.ConstraintOverride(
                        m.Target(net="NET_A"),
                        m.ConstraintValues(
                            minimum_width=Decimal("0.25"),
                            maximum_width=Decimal("0.45"),
                        ),
                        m.ConstraintFamily.PHYSICAL,
                    ),
                ),
            ),
        )
        source = write_source(authored, root / "authored" / "board.toml")
        source_guard = content_digest(source.parent)
        runtime = Runtime.discover(timeout=240)
        port = AllegroBoardPort(runtime)

        def assert_widths(path: Path, label: str) -> None:
            observed = observe(path, root / f"{label}-independent-reopen", runtime)
            net = net_observation(observed, "NET_A")
            minimum = property_rows(net, "MIN_LINE_WIDTH")
            maximum = property_rows(net, "MAX_LINE_WIDTH")
            self.assertEqual(len(minimum), 1)
            self.assertEqual(len(maximum), 1)
            self.assertEqual(design_value(minimum[0]), Decimal("0.25"))
            self.assertEqual(design_value(maximum[0]), Decimal("0.45"))

        print(
            f"Task179 combined local width roundtrip: version={runtime.release}; "
            f"product={runtime.product}; root={runtime.root}; directory={root}",
            flush=True,
        )
        first = engine.build(source, root / "first.brd", root / "first-state", port)
        assert_widths(first, "generation-one")
        generation_one = engine.extract(first, root / "generation-one", root / "first-state", port)
        source_one = load(generation_one).value
        self.assertEqual(source_one.constraints.overrides, authored.constraints.overrides)
        self.assertEqual(compare(authored, source_one), ())

        retired_first = root / "retired-first.brd"
        first.rename(retired_first)
        retired_authored = root / "retired-authored"
        source.parent.rename(retired_authored)
        self.assertEqual(content_digest(retired_authored), source_guard)
        second = engine.build(generation_one, root / "second.brd", root / "second-state", port)
        assert_widths(second, "generation-two")
        generation_two = engine.extract(
            second, root / "generation-two", root / "second-state", port
        )
        source_two = load(generation_two).value
        self.assertEqual(source_two.constraints.overrides, authored.constraints.overrides)
        self.assertEqual(compare(authored, source_two), ())

if __name__ == "__main__":
    unittest.main()
