"""Authored nets and pin relations have independent identities and native limits."""

import contextlib
import io
import json
import shutil
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.cli import main
from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, freeze, load, sequence, table
from plaineda.core.values import EntityId
from plaineda.footprint.electrical import Electrical, Net, Relation
from plaineda.footprint.operations import compare
from plaineda.footprint.package import read
from plaineda.footprint.sources import Sources
from plaineda.native.allegro import electrical as native_electrical
from plaineda.native.allegro.electrical import assignments_plan
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from tests.support import temporary_directory


class ElectricalTests(unittest.TestCase):
    def _package(self, root, relations, *, referenced=False):
        package = Path(root)
        shutil.copytree(ROOT / "docs/examples/footprint/smd-pair", package)
        pins_path = package / "footprint.sources" / "pins.toml"
        pins = load(pins_path)
        rows = sequence(pins.require("pins"))
        pins_path.write_text(
            dumps(
                pins.with_field(
                    "pins",
                    tuple(
                        table(row).with_field("id", "pin:legacy-one")
                        if table(row).get("number") == "1"
                        else row
                        for row in rows
                    ),
                )
            ),
            encoding="utf-8",
        )
        electrical_path = (
            package / "shared" / "claims.toml"
            if referenced
            else package / "footprint.sources" / "electrical.toml"
        )
        electrical_path.parent.mkdir(parents=True, exist_ok=True)
        electrical_path.write_text(
            dumps(
                table(
                    freeze(
                        {
                            "schema": "plaineda/footprint-electrical/1",
                            "nets": [
                                {"id": "net:sig", "name": "SIG"},
                                {"id": "net:gnd", "name": "GND"},
                            ],
                            "relations": relations,
                        }
                    )
                )
            ),
            encoding="utf-8",
        )
        manifest_path = package / "footprint.toml"
        manifest = load(manifest_path)
        domains = table(manifest.require("domains"))
        selected = (
            table(freeze({"ref": "shared/claims.toml"}))
            if referenced
            else "footprint.sources/electrical.toml"
        )
        manifest_path.write_text(
            dumps(manifest.with_field("domains", domains.with_field("electrical", selected))),
            encoding="utf-8",
        )
        return package, manifest_path, electrical_path.resolve()

    @staticmethod
    def _cli(arguments):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = main([*arguments, "--json"], checkout=ROOT)
        return status, json.loads(output.getvalue())

    @staticmethod
    def _two_net_relations(first, second):
        return [
            {
                "id": "relation:sig",
                "kind": "NET_MEMBERS",
                "net": "net:sig",
                "members": [first],
            },
            {
                "id": "relation:gnd",
                "kind": "NET_MEMBERS",
                "net": "net:gnd",
                "members": [second],
            },
        ]

    def test_real_package_commands_locate_cross_net_alias_conflicts_in_authored_order(self):
        for case, relations, later_relation, later_selector in (
            (
                "signal-first",
                self._two_net_relations("pin:legacy-one", "pin:number:1"),
                "relation:gnd",
                "pin:number:1",
            ),
            (
                "ground-first",
                list(reversed(self._two_net_relations("pin:legacy-one", "pin:number:1"))),
                "relation:sig",
                "pin:legacy-one",
            ),
        ):
            with self.subTest(order=case), temporary_directory() as root:
                package, manifest, electrical = self._package(root / "footprint", relations)
                for command in (
                    ["validate", str(manifest), "--portable"],
                    ["inspect", str(manifest)],
                    [
                        "convert",
                        str(manifest),
                        "--unit",
                        "um",
                        "--output",
                        str(package.parent / "converted"),
                    ],
                ):
                    status, result = self._cli(command)
                    self.assertEqual(status, 1)
                    self.assertEqual(result["error"], "ELECTRICAL_RELATION_CONFLICT")
                    self.assertIn(str(electrical), result["location"])
                    self.assertIn("relations[index=1].members[0]", result["location"])
                    self.assertIn(later_relation, result["location"])
                    self.assertIn(later_selector, result["location"])
                    self.assertIn("SIG", result["message"])
                    self.assertIn("GND", result["message"])
                    self.assertIn("Remove", result["remedy"])
                with self.assertRaises(PlainEDAError) as caught:
                    read(package, portable=True)
                self.assertEqual(caught.exception.diagnostic.code, "ELECTRICAL_RELATION_CONFLICT")

    def test_same_relation_aliases_and_literal_duplicates_report_the_later_member_through_ref(self):
        cases = (
            ("aliases", ["pin:legacy-one", "pin:number:1"], False),
            ("literal", ["pin:legacy-one", "pin:legacy-one"], True),
        )
        for name, members, referenced in cases:
            with self.subTest(case=name), temporary_directory() as root:
                relation = {
                    "id": "relation:sig",
                    "kind": "NET_MEMBERS",
                    "net": "net:sig",
                    "members": members,
                }
                package, manifest, electrical = self._package(
                    root / "footprint", [relation], referenced=referenced
                )
                status, result = self._cli(["validate", str(manifest), "--portable"])
                self.assertEqual(status, 1)
                self.assertEqual(result["error"], "INVALID_ELECTRICAL_RELATION")
                self.assertIn(str(electrical), result["location"])
                self.assertIn("relations[index=0].members[1]", result["location"])
                self.assertIn("relation:sig", result["location"])
                self.assertIn("pin:legacy-one", result["message"])
                self.assertIn("change", result["remedy"])

    def test_missing_pin_is_preserved_and_semantic_aliases_compare_and_convert(self):
        with temporary_directory() as root:
            package, _, electrical = self._package(
                root / "missing",
                [
                    {
                        "id": "relation:gnd",
                        "kind": "NET_MEMBERS",
                        "net": "net:gnd",
                        "members": ["pin:number:99"],
                    }
                ],
            )
            with self.assertRaises(PlainEDAError) as caught:
                read(package)
            self.assertEqual(caught.exception.diagnostic.code, "RELATION_TARGET_NOT_FOUND")
            self.assertIn(str(electrical), caught.exception.diagnostic.location)
            self.assertIn("relation:gnd", caught.exception.diagnostic.location)
            self.assertIn("pin:number:99", caught.exception.diagnostic.location)

        for name, selector in (("legacy", "pin:legacy-one"), ("number", "pin:number:1")):
            with self.subTest(selector=selector), temporary_directory() as root:
                package, manifest, _ = self._package(
                    root / name,
                    [
                        {
                            "id": "relation:sig",
                            "kind": "NET_MEMBERS",
                            "net": "net:sig",
                            "members": [selector],
                        },
                        {
                            "id": "relation:gnd",
                            "kind": "NET_MEMBERS",
                            "net": "net:gnd",
                            "members": ["pin:number:2"],
                        },
                    ],
                )
                for operation in (
                    ["validate", str(manifest), "--portable"],
                    ["inspect", str(manifest)],
                ):
                    status, result = self._cli(operation)
                    self.assertEqual(status, 0, result)
                value = read(package)
                assignments = value.net_members.members
                self.assertEqual(len(assignments), 2)
                self.assertEqual(assignments[0].pin.id, EntityId("pin:legacy-one"))
                self.assertEqual(assignments[0].pin.number, "1")
                self.assertEqual(assignments[0].net.name, "SIG")
                self.assertEqual(assignments[1].pin.number, "2")
                self.assertEqual(assignments[1].net.name, "GND")
                status, result = self._cli(
                    [
                        "convert",
                        str(manifest),
                        "--unit",
                        "um",
                        "--output",
                        str(root / "converted"),
                    ]
                )
                self.assertEqual(status, 0, result)
                reopened = read(root / "converted")
                reopened_members = Sources.resolved(reopened).net_members.members
                self.assertEqual(len(reopened_members), 2)
                reopened_by_net = {item.net.name: item for item in reopened_members}
                self.assertEqual(reopened_by_net["SIG"].pin.number, "1")
                self.assertEqual(reopened_by_net["GND"].pin.number, "2")
                self.assertEqual(reopened.units.name, "um")
                self.assertEqual(reopened_by_net["SIG"].source_reference, "pin:number:1")
                self.assertEqual(reopened.manifest_path.parent.name, "converted")

        with temporary_directory() as root:
            legacy, _, _ = self._package(
                root / "legacy",
                [
                    {
                        "id": "relation:sig",
                        "kind": "NET_MEMBERS",
                        "net": "net:sig",
                        "members": ["pin:legacy-one"],
                    },
                    {
                        "id": "relation:gnd",
                        "kind": "NET_MEMBERS",
                        "net": "net:gnd",
                        "members": ["pin:number:2"],
                    }
                ],
            )
            numbered, _, _ = self._package(
                root / "numbered",
                [
                    {
                        "id": "relation:sig",
                        "kind": "NET_MEMBERS",
                        "net": "net:sig",
                        "members": ["pin:number:1"],
                    },
                    {
                        "id": "relation:gnd",
                        "kind": "NET_MEMBERS",
                        "net": "net:gnd",
                        "members": ["pin:number:2"],
                    }
                ],
            )
            differences = compare(read(legacy).semantic_state, read(numbered).semantic_state)
            self.assertEqual(differences, ())

    def test_natural_net_keys_accept_native_punctuation_and_maximum_name_length(self):
        def observed_net(name):
            root = NativeObject("root", Fields((("nets", (Foreign("net"),)),)), None)
            net = NativeObject(
                "net",
                Fields(
                    tuple(
                        sorted(
                            {
                                "branches": (),
                                "isBundled": None,
                                "nBranches": 0,
                                "name": name,
                                "objType": "net",
                                "parentGroups": None,
                                "pinpair": None,
                                "prop": None,
                                "ratT": None,
                                "ratsnest": None,
                                "ratsnestOn": True,
                                "readOnly": True,
                                "rpd": None,
                                "scheduleLocked": None,
                                "unconnected": 0,
                                "unplaced": 0,
                                "xnet": Foreign("net"),
                            }.items()
                        )
                    )
                ),
                None,
            )
            return Observation("root", ("SYMBOL", "PACKAGE"), (root, net), (), ())

        for name in ("VDD/CORE", "VDD:CORE", "N" * 255):
            with self.subTest(name=name[:24], length=len(name)):
                decoded = native_electrical.read(observed_net(name), ())
                self.assertEqual(decoded.state.nets, (Net(EntityId("net:" + name), name),))

    def test_named_net_uses_its_name_without_persisting_an_entity_id(self):
        authored = Electrical((Net(EntityId("net:authored-alias"), "GND"),))
        program = "\n".join(native_electrical.plan(authored))

        self.assertIn('(setarray pedaEntities "net:authored-alias" pedaNet)', program)

    def test_independent_net_readback_matches_name_and_native_membership(self):
        entity_id = EntityId("entity:gnd-shape")

        def item(locator, *, properties=None, **values):
            return NativeObject(locator, Fields(tuple(sorted(values.items()))), properties)

        root = item("root", nets=(Foreign("net"),), objType="design")
        net = item(
            "net",
            branches=(Foreign("branch"),),
            isBundled=None,
            nBranches=1,
            name="GND",
            objType="net",
            parentGroups=None,
            pinpair=None,
            prop=None,
            ratT=None,
            ratsnest=None,
            ratsnestOn=True,
            readOnly=True,
            rpd=None,
            scheduleLocked=None,
            unconnected=0,
            unplaced=0,
            xnet=Foreign("net"),
        )
        branch = item(
            "branch",
            children=(Foreign("shape"),),
            net=Foreign("net"),
            objType="branch",
            parent=None,
            prop=None,
        )
        shape = item(
            "shape",
            branch=Foreign("branch"),
            fill=True,
            layer="ETCH/TOP",
            net=Foreign("net"),
            objType="shape",
        )
        observed = Observation("root", ("SYMBOL", "PACKAGE"), (root, net, branch, shape), (), ())

        decoded = native_electrical.verify(
            Electrical((Net(EntityId("net:authored-alias"), "GND"),)),
            observed,
            ((entity_id, "shape"),),
            (("GND", entity_id),),
        )

        self.assertEqual(decoded.state.nets, (Net(EntityId("net:GND"), "GND"),))
        with self.assertRaises(PlainEDAError):
            native_electrical.verify(
                Electrical((Net(EntityId("net:authored-alias"), "GND"),)),
                observed,
                ((entity_id, "branch"),),
                (("GND", entity_id),),
            )

    def test_pin_relations_roundtrip_as_authored_intent_but_unproved_native_write_is_refused(self):
        net = Net(EntityId("net:supply"), "SUPPLY")
        relation = Relation(
            EntityId("relation:pins"), "NET_MEMBERS", (EntityId("pin:2"), EntityId("pin:1")), net.id
        )
        state = Electrical((net,), (relation,))
        with temporary_directory() as root:
            path = root / "electrical.toml"
            path.write_text(dumps(state.document()), encoding="utf-8")
            self.assertEqual(Electrical.read(load(path)), state)
        with self.assertRaises(PlainEDAError) as caught:
            assignments_plan(state)
        self.assertEqual(caught.exception.diagnostic.code, "NATIVE_CAPABILITY_UNAVAILABLE")

    def test_unknown_duplicate_net_or_pin_ownership_never_becomes_derived_membership(self):
        net = Net(EntityId("net:supply"), "SUPPLY")
        with self.assertRaises(PlainEDAError):
            Net(net.id, "Supply")
        with self.assertRaises(PlainEDAError):
            Electrical((net, net))
        with self.assertRaises(PlainEDAError):
            Electrical(
                (),
                (Relation(EntityId("relation:pins"), "NET_MEMBERS", (EntityId("pin:1"),), net.id),),
            )
        other = Net(EntityId("net:other"), "OTHER")
        first = Relation(EntityId("relation:first"), "NET_MEMBERS", (EntityId("pin:1"),), net.id)
        second = Relation(EntityId("relation:second"), "NET_MEMBERS", first.members, other.id)
        with self.assertRaises(PlainEDAError):
            Electrical((net, other), (first, second))

        duplicate_members = table(
            freeze(
                {
                    "schema": "plaineda/footprint-electrical/1",
                    "nets": [{"id": net.id.value, "name": net.name}],
                    "relations": [
                        {
                            "id": "relation:pins",
                            "kind": "NET_MEMBERS",
                            "net": net.id.value,
                            "members": ["pin:1", "pin:1"],
                        }
                    ],
                }
            )
        )
        with self.assertRaises(PlainEDAError) as caught:
            Electrical.read(duplicate_members)
        self.assertEqual(caught.exception.diagnostic.code, "INVALID_ELECTRICAL_RELATION")
