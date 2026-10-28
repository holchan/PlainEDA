"""Cadence technology XML comparison preserves meaning, not writer order."""

import unittest

from tests.fixtures.techfile_xml import TechfileXmlError, stable_snapshot, structural_diff


class TechfileXmlTests(unittest.TestCase):
    def test_named_object_attributes_ignore_order_but_keep_exact_values(self):
        first = '''<cft:root xmlns:cft="urn:cadence">
          <cft:dir-objects><cft:xml-objects><cft:root>
            <cft:object Name="U1">
              <cft:attribute Name="WIDTH"><cft:value Value="0.25"/></cft:attribute>
              <cft:attribute Name="HEIGHT"><cft:value Value="0.50"/></cft:attribute>
            </cft:object>
          </cft:root></cft:xml-objects></cft:dir-objects>
        </cft:root>'''
        reordered = '''<cft:root xmlns:cft="urn:cadence">
          <cft:dir-objects><cft:xml-objects><cft:root>
            <cft:object Name="U1">
              <cft:attribute Name="HEIGHT"><cft:value Value="0.50"/></cft:attribute>
              <cft:attribute Name="WIDTH"><cft:value Value="0.25"/></cft:attribute>
            </cft:object>
          </cft:root></cft:xml-objects></cft:dir-objects>
        </cft:root>'''
        changed = reordered.replace('Value="0.25"', 'Value="0.26"')

        self.assertEqual(structural_diff(first, reordered), ())
        self.assertEqual(stable_snapshot(first), stable_snapshot(reordered))
        differences = structural_diff(first, changed)
        self.assertEqual(len(differences), 1)
        self.assertIn('attribute[@Name="WIDTH"]', differences[0])
        self.assertIn("value[0]", differences[0])

    def test_design_names_and_other_semantic_nodes_are_not_suppressed(self):
        first = '<root><object Name="first"><value Value="1"/></object></root>'
        renamed = '<root><object Name="second"><value Value="1"/></object></root>'

        differences = structural_diff(first, renamed)

        self.assertTrue(any('object[@Name=' in path for path in differences))

    def test_namespace_changes_are_not_suppressed(self):
        first = '<cft:root xmlns:cft="urn:cadence:one"><cft:value Value="1"/></cft:root>'
        changed_namespace = (
            '<cft:root xmlns:cft="urn:cadence:two"><cft:value Value="1"/></cft:root>'
        )

        self.assertTrue(structural_diff(first, changed_namespace))

    def test_duplicate_object_attribute_names_are_rejected(self):
        duplicate = (
            '<root><object Name="U1"><attribute Name="WIDTH"/>'
            '<attribute Name="width"/></object></root>'
        )

        with self.assertRaises(TechfileXmlError):
            stable_snapshot(duplicate)

    def test_malformed_xml_is_rejected(self):
        with self.assertRaises(TechfileXmlError):
            structural_diff("<root>", "<root/>")


if __name__ == "__main__":
    unittest.main()
