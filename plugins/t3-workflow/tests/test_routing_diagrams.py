"""Routing diagrams and their accompanying documentation."""

from pathlib import Path
import unittest
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[3]
PLUGIN = ROOT / "plugins/t3-workflow"
DIAGRAMS = ((ROOT / "docs/images", "yoyo-workflow-routing"),
            (PLUGIN / "docs/images", "t3-workflow-routing"))


class RoutingDiagrams(unittest.TestCase):
    def test_diagrams_show_peer_inquiry_in_both_languages(self):
        for directory, stem in DIAGRAMS:
            for suffix, terms in (("", ("对等询问", "1 跳")), ("-en", ("Peer inquiry", "1 hop"))):
                path = directory / f"{stem}{suffix}.svg"
                with self.subTest(path=path.relative_to(ROOT)):
                    root = ElementTree.parse(path).getroot()
                    labels = ["".join(element.itertext()) for element in root.iter()
                              if element.tag.rsplit("}", 1)[-1] == "text"]
                    self.assertTrue(any(all(term in label for term in terms) for label in labels), terms)

    def test_documents_name_the_feature(self):
        for path in (ROOT / "README.md", PLUGIN / "README.md", ROOT / "docs/agent-architecture.md",
                     ROOT / "README_CN.md", PLUGIN / "README_CN.md"):
            with self.subTest(path=path.relative_to(ROOT)):
                text = path.read_text()
                term = "对等询问" if path.stem.endswith("_CN") else "peer inquiry"
                self.assertTrue(term in text.lower(), f"Missing {term!r} in {path.name}")
                if path.parent == PLUGIN:
                    self.assertIn("(references/peer-inquiry.md)", text)

    def test_diagrams_are_well_formed_with_equal_structure(self):
        for directory, stem in DIAGRAMS:
            with self.subTest(stem=stem):
                chinese, english = [ElementTree.parse(directory / f"{stem}{suffix}.svg")
                                    for suffix in ("", "-en")]
                self.assertEqual([element.tag for element in chinese.iter()],
                                 [element.tag for element in english.iter()])

    def test_diagrams_show_the_hub_in_both_languages(self):
        for directory, stem in DIAGRAMS:
            structures = []
            for suffix, optional in (("", "可选"), ("-en", "optional")):
                path = directory / f"{stem}{suffix}.svg"
                with self.subTest(path=path.relative_to(ROOT)):
                    root = ElementTree.parse(path)
                    structures.append([element.tag for element in root.iter()])
                    labels = ["".join(element.itertext()) for element in root.iter()
                              if element.tag.rsplit("}", 1)[-1] == "text"]
                    self.assertTrue(any("Kerrigan" in label and optional in label.lower() for label in labels),
                                    f"Missing optional Kerrigan in {path.name}")
            self.assertEqual(*structures)

    def test_documents_name_the_hub(self):
        for path in (ROOT / "README.md", ROOT / "README_CN.md", PLUGIN / "README.md", PLUGIN / "README_CN.md",
                     ROOT / "docs/agent-architecture.md", ROOT / "CLAUDE.md"):
            with self.subTest(path=path.relative_to(ROOT)):
                text = path.read_text()
                self.assertIn("Kerrigan", text)
                if path.parent == PLUGIN:
                    self.assertIn("(references/kerrigan.md)", text)
