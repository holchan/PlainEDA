"""Native backing properties cannot conceal parameter edits or object overrides."""

import unittest
from dataclasses import replace
from pathlib import Path

from plaineda.native.allegro.board.audit import differences
from plaineda.native.allegro.observation import Fields, read
from tests.unit.test_board_native import observation


def parameter_board(enabled=False, conflict=False, **dictionary_changes):
    value = observation()
    fields = dict(
        read(
            Path(__file__).resolve().parents[1] / "fixtures/native/shape-parameters-blank.sexp"
        ).parameters
    )["shapeDynamic"]
    fields = Fields(
        tuple(
            (name, "Square" if enabled else "Round")
            if name == "padVoidCornerStyle"
            else (name, True if enabled else None)
            if name == "voidSuppressedPads"
            else (name, data)
            for name, data in fields.entries
        )
    )
    value = replace(value, parameters=(*value.parameters, ("shapeDynamic", fields)))
    names = ("SHAPE_SQUARECORNERS", "DYN_SHAPE_IGNORE_PAD_SUPPRESS")
    rows = tuple(
        tuple(
            part
            for key, data in sorted(
                {
                    "objType": "PropDict",
                    "name": name,
                    "dataType": "INTEGER",
                    "objects": ("designs", "layouts", "shapes")
                    if name == names[0]
                    else ("designs", "layouts"),
                    "range": (None, None),
                    "units": None,
                    "useCount": 0,
                    "readOnly": True,
                    "write": None,
                    **dictionary_changes,
                }.items()
            )
            for part in (key, data)
        )
        for name in names
    )
    root = value.objects[0]

    def with_dictionaries(document, definitions):
        return replace(
            document,
            inventory=tuple(
                (key, definitions if key == "property_definitions" else data)
                for key, data in document.inventory
            ),
        )

    backed = replace(
        value,
        objects=(
            replace(
                root,
                properties=(
                    *root.properties,
                    *((name, "1" if enabled != conflict else "0") for name in names),
                ),
            ),
        ),
        inventory=with_dictionaries(value, rows).inventory,
    )
    return with_dictionaries(value, ()), backed


class BoardParameterPropertyTests(unittest.TestCase):
    def test_materialized_backing_properties_equal_only_their_verified_parameter_owner(self):
        for enabled in (False, True):
            before, backed = parameter_board(enabled)
            self.assertEqual(differences(before, backed), ())
        _, initial = parameter_board(False)
        _, changed = parameter_board(True)
        self.assertTrue(differences(initial, changed))

    def test_conflicts_unknown_dictionary_fields_and_other_owners_stay_visible(self):
        for changes in (
            {"conflict": True},
            {"dataType": "STRING"},
            {"future": 3},
            {"useCount": 1},
            {"useCount": False},
        ):
            before, backed = parameter_board(**changes)
            unknowns = differences(before, backed)
            self.assertTrue(unknowns)
            self.assertTrue(
                all(item.category == "unclassified-native-state" for item in unknowns)
            )
            self.assertTrue(all(item.reason for item in unknowns))
        before, backed = parameter_board()
        root = backed.objects[0]
        other = replace(root, locator="other", properties=(("SHAPE_SQUARECORNERS", "0"),))
        self.assertTrue(differences(before, replace(backed, objects=(*backed.objects, other))))
        extra = replace(root, properties=(*root.properties, ("AUTHOR_INTENT", "changed")))
        self.assertTrue(differences(before, replace(backed, objects=(extra,))))
