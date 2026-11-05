"""Authored nets and pin relations have independent identities and native limits."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from plaineda.core.diagnostics import PlainEDAError
from plaineda.core.document import dumps, load
from plaineda.core.values import EntityId
from plaineda.footprint.electrical import Electrical, Net, Relation
from plaineda.native.allegro import electrical as native_electrical
from plaineda.native.allegro.electrical import assignments_plan
from plaineda.native.allegro.observation import Fields, Foreign, NativeObject, Observation
from tests.support import temporary_directory


class ElectricalTests(unittest.TestCase):
    def test_natural_net_keys_accept_native_punctuation_and_maximum_name_length(self):
        def observed_net(name):
            root = NativeObject(
                "root", Fields((("nets", (Foreign("net"),)),)), None
            )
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

        self.assertNotIn("PLAINEDA_ENTITY_ID", program)
        self.assertIn('(setarray pedaEntities "net:authored-alias" pedaNet)', program)

    def test_independent_net_readback_matches_name_and_native_membership(self):
        entity_id = EntityId("entity:gnd-shape")

        def item(locator, *, properties=None, **values):
            return NativeObject(locator, Fields(tuple(sorted(values.items()))), properties)

        root = item("root", nets=(Foreign("net"),), objType="design")
        net = item(
            "net",
            properties=(("PLAINEDA_ENTITY_ID", "legacy-net-uuid"),),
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
        observed = Observation(
            "root", ("SYMBOL", "PACKAGE"), (root, net, branch, shape), (), ()
        )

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
