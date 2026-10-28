"""Generated Common membership is derived; every authored CIS deviation refuses."""

import copy
import unittest
import xml.etree.ElementTree as ET

from plaineda.core.diagnostics import PlainEDAError
from plaineda.native.capture.cis import verify_default


def container(parent, tag):
    node = ET.SubElement(parent, tag)
    ET.SubElement(node, "Defn")
    return node


def fixture():
    root = ET.Element("Design")
    occurrences = container(root, "Occurrences")
    cis = container(root, "CIS")
    common = container(container(cis, "Groups"), "Common")
    container(cis, "BOMVariants")
    references = {"100": "U1", "101": "U2"}
    for index, (dbid, reference) in enumerate(references.items(), 1):
        occurrence = container(occurrences, "InstOccurrence")
        occurrence.find("Defn").set("refInstId", dbid)
        prop = container(occurrence, "OccUserProp")
        prop.find("Defn").attrib.update(name="ID", val=str(index))
        ET.SubElement(
            common, "CommonCorePart", OccId=str(index), PartNumber="", Reference=reference
        )
    return cis, occurrences, references


class GeneratedCISTests(unittest.TestCase):
    def test_default_membership_contains_primitive_occurrences_and_excludes_hierarchy_blocks(self):
        from plaineda.core.geometry import Point
        from plaineda.native.capture.schematics import read_design, write_design
        from plaineda.schematic.model import Instance, Page, Scene, Schematic
        from plaineda.symbol.model import Symbol
        from tests.support import temporary_directory

        leaf, block = Symbol("leaf", "Leaf"), Symbol("block", "Block")
        parent = Page(
            "parent",
            "Parent",
            tuple(
                Instance(
                    name, "block", "main", Point(n * 100, 0), contents="child", primitive=False
                )
                for n, name in enumerate(("X1", "X2"))
            ),
        )
        child = Page("child-page", "Child", (Instance("R1", "leaf", "main", Point(0, 0)),))
        design = Schematic(
            "design",
            "Design",
            (parent, child),
            (leaf, block),
            scenes=(Scene("main", ("parent",)), Scene("child", ("child-page",))),
        )
        with temporary_directory() as folder:
            path = folder / "design.xml"
            write_design(design, path)
            baseline = read_design(path)
            root = ET.parse(path).getroot()
            references = {
                part.find("Defn").get("dbId"): part.find("Reference/Defn").get("name")
                for part in root.findall(".//PartInst")
            }
            cis = container(root, "CIS")
            common = container(container(cis, "Groups"), "Common")
            container(cis, "BOMVariants")
            for index, occurrence in enumerate(root.find("Occurrences").iter("InstOccurrence")):
                dbid = occurrence.find("Defn").get("refInstId")
                if dbid == "-1":
                    continue
                prop = container(occurrence, "OccUserProp")
                prop.find("Defn").attrib.update(name="ID", val=str(index))
                if references[dbid] == "R1":
                    ET.SubElement(
                        common, "CommonCorePart", OccId=str(index), PartNumber="", Reference="R1"
                    )
            ET.ElementTree(root).write(path, encoding="utf8")
            self.assertEqual(read_design(path), baseline)
            self.assertEqual(len(common.findall("CommonCorePart")), 2)
            ET.SubElement(common, "CommonCorePart", OccId="999", PartNumber="", Reference="X1")
            ET.ElementTree(root).write(path, encoding="utf8")
            with self.assertRaises(PlainEDAError):
                read_design(path)

    def test_only_exact_generated_membership_is_derived_from_native_occurrence_ownership(self):
        cis, occurrences, references = fixture()
        verify_default(cis, occurrences, references)
        verify_default(None, occurrences, references)
        common = cis.find("Groups/Common")
        common[:] = [common[0], *reversed(common[1:])]
        verify_default(cis, occurrences, references)

    def test_part_numbers_unknown_policy_duplicates_and_stale_membership_refuse(self):
        for mutation in (
            "part-number",
            "reference",
            "occurrence",
            "attribute",
            "child",
            "duplicate",
            "missing",
            "variant",
            "group",
            "root",
            "duplicate-id",
            "swap-owners",
            "missing-occurrence",
        ):
            with self.subTest(mutation=mutation):
                cis, occurrences, references = fixture()
                common = cis.find("Groups/Common")
                member = common.find("CommonCorePart")
                if mutation == "part-number":
                    member.set("PartNumber", "AUTHORIAL")
                elif mutation == "reference":
                    member.set("Reference", "U3")
                elif mutation == "occurrence":
                    member.set("OccId", "99")
                elif mutation == "attribute":
                    member.set("Fitted", "0")
                elif mutation == "child":
                    ET.SubElement(member, "Extra")
                elif mutation == "duplicate":
                    common.append(copy.deepcopy(member))
                elif mutation == "missing":
                    common.remove(member)
                elif mutation == "variant":
                    container(cis.find("BOMVariants"), "Variant")
                elif mutation == "group":
                    container(cis.find("Groups"), "AuthorialGroup")
                elif mutation == "root":
                    cis.find("Defn").set("authorial", "yes")
                elif mutation == "duplicate-id":
                    occurrences[2].find("OccUserProp/Defn").set("val", "1")
                elif mutation == "swap-owners":
                    members = common.findall("CommonCorePart")
                    members[0].set("OccId", "2")
                    members[1].set("OccId", "1")
                elif mutation == "missing-occurrence":
                    common.remove(member)
                    occurrences.remove(occurrences[1])
                with self.assertRaises(PlainEDAError):
                    verify_default(cis, occurrences, references)
