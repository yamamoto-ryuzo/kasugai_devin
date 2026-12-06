from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"


class ResourceLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag in {"a", "link"} and values.get("href"):
            self.links.append(values["href"])
        if tag == "script" and values.get("src"):
            self.links.append(values["src"])


class DocsTest(unittest.TestCase):
    def test_local_html_links_exist(self):
        for page in DOCS.rglob("*.html"):
            parser = ResourceLinks()
            parser.feed(page.read_text(encoding="utf-8"))
            for link in parser.links:
                if link.startswith(("http:", "https:", "mailto:", "#", "data:")):
                    continue
                target = (page.parent / link.split("#", 1)[0].split("?", 1)[0]).resolve()
                with self.subTest(page=page, link=link):
                    self.assertTrue(target.exists(), f"broken local link: {page} -> {link}")

    def test_nav_paths_exist(self):
        source = (DOCS / "nav.js").read_text(encoding="utf-8")
        for href in re.findall(r"href: '([^']+)'", source):
            with self.subTest(href=href):
                self.assertTrue((DOCS / href).exists())

    def test_css_font_sizes_never_below_12px(self):
        css = (DOCS / "style.css").read_text(encoding="utf-8")
        declarations = re.findall(r"font(?:-size)?\s*:[^;}]+", css)
        pixel_sizes = []
        for declaration in declarations:
            pixel_sizes.extend(float(value) for value in re.findall(r"(?<![\w.])(\d+(?:\.\d+)?)px", declaration))
        self.assertTrue(pixel_sizes)
        self.assertGreaterEqual(min(pixel_sizes), 12.0)
        self.assertRegex(css, r"body\s*\{[^}]*background:\s*#fff")
        self.assertRegex(css, r"#doc-nav\s*\{[^}]*background:\s*#fff")

    def test_removed_flow_external_features_are_not_documented_as_available(self):
        combined = "\n".join(
            path.read_text(encoding="utf-8")
            for path in [
                ROOT / "README.md",
                ROOT / "docs" / "architecture.md",
                ROOT / "docs" / "configuration.md",
                ROOT / "docs" / "skills-integration.md",
            ]
        )
        for removed in ("run-one", "prepare-next", "resume-due", "install-auto-resume"):
            with self.subTest(removed=removed):
                self.assertNotIn(f"python -m task_queue {removed}", combined)
        self.assertIn("Tauri", combined)
        self.assertIn("削除", combined)

    def test_orchestrator_mermaid_keeps_core_flow_and_main_route(self):
        source = (ROOT / ".devin" / "skills" / "kasugai-orchestrator" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn('subgraph CAPTURE["capture-task"]', source)
        self.assertIn('subgraph RUNNEXT["run-next-task"]', source)
        self.assertIn('subgraph VERIFY_SCOPE["verify-completion"]', source)
        self.assertIn("1課題1セッション", source)
        self.assertIn("--parent-task-id", source)
        self.assertIn("lineage / scoped claim / 親完了判定は実装済み", source)
        self.assertNotIn("unimplemented", source)
        self.assertRegex(source, r"linkStyle .*stroke:#2563eb,stroke-width:4px")
        self.assertNotIn("rotate-parent", source)
        self.assertFalse((ROOT / ".devin" / "skills" / "run-all-tasks" / "SKILL.md").exists())


if __name__ == "__main__":
    unittest.main()
