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
        self.assertGreaterEqual(min(pixel_sizes), 12.0, f"font size below 12px: {declarations}")
        self.assertRegex(css, r"body\s*\{[^}]*background:\s*#fff")
        self.assertRegex(css, r"#doc-nav\s*\{[^}]*background:\s*#fff")

    def test_tauri_ui_avoids_browser_prompt_dialogs(self):
        source = (ROOT / "src" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("prompt(", source)

    def test_tauri_controls_have_stable_ids(self):
        source = (ROOT / "src" / "index.html").read_text(encoding="utf-8")
        controls = re.findall(r"<(?:button|input|textarea|select)\b[^>]*>", source)
        self.assertTrue(controls)
        for control in controls:
            with self.subTest(control=control):
                self.assertRegex(control, r"\bid=")

    def test_main_tabs_have_accessible_panels_and_keyboard_support(self):
        html = (ROOT / "src" / "index.html").read_text(encoding="utf-8")
        js = (ROOT / "src" / "app.js").read_text(encoding="utf-8")
        tabs = re.findall(r'<button\b(?=[^>]*\brole="tab")[^>]*>', html)
        self.assertEqual(len(tabs), 5)
        for tab in tabs:
            panel_id = re.search(r'\baria-controls="([^"]+)"', tab)
            with self.subTest(tab=tab):
                self.assertIsNotNone(panel_id)
                self.assertRegex(html, rf'<section\b[^>]*\bid="{panel_id.group(1)}"[^>]*\brole="tabpanel"')
        self.assertIn('role="tablist"', html)
        self.assertIn('class="nav-group-label" role="presentation">確認待ち</div>', html)
        self.assertIn('aria-controls="panel-notifications"', html)
        self.assertIn('aria-controls="panel-needs-user"', html)
        self.assertIn('aria-controls="panel-help"', html)
        self.assertIn('id="github-docs-status"', html)
        self.assertIn('id="github-docs-link"', html)
        self.assertIn('href="https://yamamoto-ryuzo.github.io/kasugai_devin/"', html)
        self.assertIn('data-open-manual', html)
        self.assertIn('id="tab-help"', html)
        self.assertIn('id="overview-state-title"', html)
        self.assertIn('id="overview-open-waiting"', html)
        self.assertIn('id="overview-open-queue"', html)
        self.assertIn('id="overview-blocked"', html)
        self.assertIn('id="repo-select"', html)
        self.assertIn('id="repo-enabled"', html)
        self.assertIn('id="repo-dialog"', html)
        self.assertIn('id="queue-state-explainer"', html)
        self.assertIn("未読メッセージ数", html)
        self.assertIn("loadRepositories", js)
        self.assertIn('invoke("import_repository_results"', js)
        self.assertIn('invoke("set_repository_enabled"', js)
        self.assertIn('invoke("open_manual")', js)
        self.assertIn("判断待ちにする", js)
        self.assertIn("RESULTS記載", js)
        self.assertIn("refreshGeneration", js)
        self.assertIn("waitingTasks.length", js)
        self.assertIn("処理許可", html)
        self.assertIn("list_task_conversation", js)
        self.assertIn("send_task_reply", js)
        self.assertIn("history-disclaimer", js)
        self.assertIn("overview-open-waiting", js)
        self.assertIn("overview-open-queue", js)
        self.assertIn('running: "実行中"', js)
        self.assertIn("syncResultsSilently", js)
        self.assertIn("setInterval(syncResultsSilently, 5000)", js)
        self.assertNotIn('invoke("claim_next")', js)
        for key in ("ArrowDown", "ArrowUp", "Home", "End"):
            with self.subTest(key=key):
                self.assertIn(key, js)
        self.assertIn("selectTab(tabs[0])", js)
        sidebar = re.search(r'<aside class="app-sidebar">(.*?)</aside>', html, re.S)
        self.assertIsNotNone(sidebar)
        self.assertIn('id="dev-badge"', sidebar.group(1))
        self.assertIn('id="refresh"', sidebar.group(1))

    def test_manual_link_uses_fixed_backend_opener(self):
        rust = (ROOT / "src-tauri" / "src" / "app.rs").read_text(encoding="utf-8")
        self.assertIn('const MANUAL_URL: &str = "https://yamamoto-ryuzo.github.io/kasugai_devin/";', rust)
        self.assertIn("fn open_manual(app: tauri::AppHandle)", rust)
        self.assertIn("tauri_plugin_opener::init()", rust)
        self.assertIn("open_url(MANUAL_URL, None::<&str>)", rust)

    def test_left_tabs_use_a_gray_framed_rail(self):
        css = (ROOT / "src" / "app.css").read_text(encoding="utf-8")
        self.assertRegex(css, r"\.app-layout\{[^}]*width:100%;max-width:none")
        self.assertRegex(css, r"th:nth-child\(5\)\{width:37%\}")
        self.assertRegex(css, r"--rail:\s*#f0f2f3")
        self.assertRegex(css, r"\.app-sidebar\s*\{[^}]*background:\s*var\(--rail\)")
        self.assertRegex(css, r"\.side-tabs button\[aria-selected=\"true\"\][^}]*background:\s*#e5f2f7")
        self.assertRegex(css, r"\.tab-panel\[hidden\]\s*\{\s*display:\s*none")

    def test_dev_badge_is_hidden_in_normal_mode(self):
        source = (ROOT / "src" / "app.css").read_text(encoding="utf-8")
        self.assertRegex(source, r"\.dev-badge\[hidden\]\s*\{\s*display:\s*none")
        self.assertRegex(source, r"\.dev-badge\s*\{[^}]*background:\s*#c7362f")


if __name__ == "__main__":
    unittest.main()
