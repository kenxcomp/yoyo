"""Routing diagrams and their accompanying documentation."""

from pathlib import Path
import os
import shutil
import subprocess
import tempfile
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

    def test_diagrams_show_the_visual_gate_in_both_languages(self):
        for directory, stem in DIAGRAMS:
            for suffix, terms in (("", ("视觉评审", "PR 前")), ("-en", ("Visual Judge", "pre-PR"))):
                path = directory / f"{stem}{suffix}.svg"
                with self.subTest(path=path.relative_to(ROOT)):
                    diagram = ElementTree.parse(path)
                    labels = [element for element in diagram.iter()
                              if element.tag.rsplit("}", 1)[-1] == "text"
                              and all(term in "".join(element.itertext()) for term in terms)]
                    self.assertTrue(labels, terms)
                    left, top, width, height = map(float, diagram.getroot().attrib["viewBox"].split())
                    for element in labels:
                        # The baseline and anchor are SVG coordinates. Glyph
                        # metrics depend on the font selected by the renderer.
                        x = float(element.attrib["x"])
                        y = float(element.attrib["y"])
                        self.assertLessEqual(left, x)
                        self.assertLess(x, left + width)
                        self.assertLessEqual(top, y)
                        self.assertLess(y, top + height)

    def test_documents_name_the_visual_gate(self):
        cr = ROOT / "plugins/t3-cr-loop"
        for directory in (ROOT, PLUGIN, cr):
            for file, term in (("README.md", "visual fidelity gate"), ("README_CN.md", "视觉还原门禁")):
                path = directory / file
                with self.subTest(path=path.relative_to(ROOT)):
                    content = path.read_text().lower()
                    self.assertTrue(term in content, f"Missing {term!r} in {path.name}")
                    if directory == PLUGIN:
                        self.assertIn("(references/visual-gate.md)", content)
        architecture = ROOT / "docs/agent-architecture.md"
        with self.subTest(path=architecture.relative_to(ROOT)):
            self.assertTrue("visual fidelity gate" in architecture.read_text().lower(),
                            "Missing visual fidelity gate in architecture documentation")
        for path in (PLUGIN / "references/delivery.md", PLUGIN / "references/coordinator-templates.md",
                     PLUGIN / "references/tdd-recovery-and-edge-cases.md",
                     PLUGIN / "skills/t3-tdd-adversarial/SKILL.md",
                     cr / "skills/t3-cr-loop-pr/SKILL.md", cr / "references/pr-fallback-and-recovery.md"):
            with self.subTest(path=path.relative_to(ROOT)):
                self.assertTrue("t3-visual-gate.py push" in path.read_text(),
                                f"Missing gated push command in {path.name}")


        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary)
            source = home / "t3-workflow"
            shutil.copytree(PLUGIN, source, ignore=shutil.ignore_patterns("__pycache__"))
            target = home / "skills"
            env = {name: value for name, value in os.environ.items()
                   if not name.startswith(("T3_", "GIT_"))}
            env.update(HOME=temporary, XDG_CONFIG_HOME=str(home / ".config"),
                       PYTHONDONTWRITEBYTECODE="1", GIT_ALLOW_PROTOCOL="file")
            installer = source / "scripts/install-skills.sh"

            def install(*args):
                return subprocess.run(["bash", installer, "--target", target, *args],
                                      cwd=home, env=env, capture_output=True, text=True, timeout=20)

            for flags in ((), ("--check",)):
                result = install(*flags)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for resource in ("scripts/t3-visual-gate.py", "visualgate/gate.py", "policy/push_guard.py"):
                with self.subTest(installer_resource=resource):
                    original = source / resource
                    self.assertTrue(original.is_file(), resource)
                    moved = original.with_suffix(".test-hidden")
                    original.rename(moved)
                    try:
                        result = install("--check")
                        self.assertNotEqual(result.returncode, 0, result.stdout)
                        self.assertIn(resource, result.stdout + result.stderr)
                    finally:
                        moved.rename(original)
            result = install("--uninstall")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(list(target.iterdir()), [])
