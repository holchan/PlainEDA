"""Legacy transport keys intentionally differ from both native recipe names."""

from dataclasses import replace
from decimal import Decimal as D

from plaineda.core.document import freeze, table
from plaineda.core.values import EntityId, Units
from plaineda.footprint.artwork import Point
from plaineda.footprint.contacts import Padstack, Pin, Via
from plaineda.footprint.electrical import Electrical, Net
from plaineda.footprint.parameters import Settings
from plaineda.footprint.sources import Sources
from plaineda.footprint.test_preparation import PadstackChoice, TestPreparation, TestProbes


def sources(name="PAD_A"):
    a = Padstack.read(
        table(
            freeze(
                {
                    "schema": "plaineda/footprint-padstack/1",
                    "id": "legacy:a",
                    "name": name,
                    "usage": "SMD",
                    "drill": {"kind": "NONE"},
                    "pads": [
                        {
                            "selector": "TOP",
                            "category": "REGULAR",
                            "shape": "CIRCLE",
                            "diameter": 1,
                            "offset_x": 0,
                            "offset_y": 0,
                        },
                    ],
                }
            )
        )
    )
    b = Padstack.read(
        table(
            freeze(
                {
                    "schema": "plaineda/footprint-padstack/1",
                    "id": "legacy:b",
                    "name": "PAD_B",
                    "usage": "THROUGH",
                    "drill": {"kind": "CIRCLE_DRILL", "diameter": D(".5"), "plating": "PLATED"},
                    "pads": [
                        {
                            "selector": side,
                            "category": "REGULAR",
                            "shape": "CIRCLE",
                            "diameter": 1,
                            "offset_x": 0,
                            "offset_y": 0,
                        }
                        for side in ("TOP", "BOTTOM")
                    ],
                }
            )
        )
    )
    pin = Pin.read_all(
        table(
            freeze(
                {
                    "schema": "plaineda/footprint-pins/1",
                    "pins": [
                        {
                            "id": "pin",
                            "index": 0,
                            "kind": "MECHANICAL",
                            "padstack": a.id.value,
                            "x": -3,
                            "y": 0,
                            "rotation": 0,
                            "mirrored": False,
                        },
                    ],
                }
            )
        )
    )
    settings = Settings(
        test_preparation=TestPreparation(
            side="TOP",
            probes=TestProbes(
                pad_type="SMD",
                padstack=PadstackChoice(a.id),
            ),
        )
    )
    return replace(
        Sources.empty(EntityId("padstack-names"), "Padstack names", Units("mm", 4)),
        padstacks=(a, b),
        pins=pin,
        vias=(Via(EntityId("via"), 0, b.id, Point(3, 0), net="SIGNAL"),),
        settings=settings,
        electrical=Electrical((Net(EntityId("net"), "SIGNAL"),)),
    )
