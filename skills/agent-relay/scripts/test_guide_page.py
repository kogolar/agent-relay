"""Tests for the dashboard Guide tab and the renderer of GUIDE.md."""
from __future__ import annotations

from http.client import HTTPConnection
from pathlib import Path
import re
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch

import dashboard
import guide_page

SCRIPTS = Path(guide_page.__file__).parent


class RenderTest(unittest.TestCase):
    def test_text_is_escaped_and_only_safe_links_become_links(self) -> None:
        html, _ = guide_page.render(
            "Text <script>alert(1)</script> and `<b>code</b>`.\n\n"
            "[inside](#a-heading) [outside](https://example.com/x) [bad](javascript:alert(1)) [file](README.md)")
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("<code>&lt;b&gt;code&lt;/b&gt;</code>", html)
        self.assertIn('<a href="#a-heading">inside</a>', html)
        self.assertIn('<a href="https://example.com/x" target="_blank" rel="noopener noreferrer">outside</a>', html)
        self.assertNotIn('href="javascript', html)
        self.assertNotIn('href="README.md"', html)

    def test_headings_use_github_anchors_and_fill_the_contents(self) -> None:
        html, toc = guide_page.render(
            "# Title\n\n## Start a job (VS Code)\n\n### `agentRelay.taskType`\n\n## Start a job (VS Code)")
        self.assertIn('<h2 id="start-a-job-vs-code">', html)
        self.assertIn('<h3 id="agentrelaytasktype"><code>agentRelay.taskType</code></h3>', html)
        self.assertIn('<h2 id="start-a-job-vs-code-1">', html)
        self.assertEqual([entry["id"] for entry in toc],
                         ["start-a-job-vs-code", "agentrelaytasktype", "start-a-job-vs-code-1"])
        self.assertEqual(toc[1]["title"], "agentRelay.taskType")

    def test_tables_lists_code_and_quotes(self) -> None:
        html, _ = guide_page.render(
            "| Setting | Default |\n| --- | --- |\n| `a` | **b** |\n\n"
            "- one\n  more\n- two\n\n1. first\n2. second\n\n"
            "```bash\npython3 run <x>\n```\n\n> **Note:** keep this.\n> Second line.")
        self.assertIn('<th scope="col">Setting</th>', html)
        self.assertIn("<td><code>a</code></td><td><strong>b</strong></td>", html)
        self.assertIn("<ul><li>one more</li><li>two</li></ul>", html)
        self.assertIn("<ol><li>first</li><li>second</li></ol>", html)
        self.assertIn("<code>python3 run &lt;x&gt;</code>", html)
        self.assertIn("<blockquote><p><strong>Note:</strong> keep this. Second line.</p></blockquote>", html)


class GuideFileTest(unittest.TestCase):
    def test_the_guide_is_found_next_to_the_scripts_or_one_folder_up(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            skill = Path(folder)
            scripts = skill / "scripts"
            scripts.mkdir()
            self.assertIsNone(guide_page.guide_path(scripts))
            self.assertIn("has no user guide", guide_page.page_html(scripts))
            (skill / "GUIDE.md").write_text("## Up\n", encoding="utf-8")
            self.assertEqual(guide_page.guide_path(scripts), skill / "GUIDE.md")
            (scripts / "GUIDE.md").write_text("## Bundled\n", encoding="utf-8")
            self.assertEqual(guide_page.guide_path(scripts), scripts / "GUIDE.md")
            self.assertIn('href="#bundled"', guide_page.page_html(scripts))

    def test_every_link_inside_the_real_guide_names_a_heading(self) -> None:
        path = guide_page.guide_path(SCRIPTS)
        self.assertIsNotNone(path, "skills/agent-relay/GUIDE.md is missing")
        html, toc = guide_page.render(path.read_text(encoding="utf-8"))
        anchors = set(re.findall(r' id="([^"]+)"', html))
        links = set(re.findall(r'<a href="#([^"]+)"', html))
        self.assertGreater(len(toc), 10)
        self.assertEqual(links - anchors, set())

    def test_the_live_dashboard_page_holds_the_guide(self) -> None:
        fixture = "<article>fixture guide __DASHBOARD_REQUEST_TOKEN__</article>"
        with patch("guide_page.page_html", return_value=fixture), dashboard.live_server(5, dict) as server:
            serving = Thread(target=server.serve_forever)
            serving.start()
            try:
                connection = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                connection.request("GET", "/")
                page = connection.getresponse().read().decode()
                connection.close()
            finally:
                server.shutdown()
                serving.join()
        self.assertIn('id="show-guide"', page)
        self.assertIn('<div class="guide-view" id="guide-view" hidden>', page)
        # The token is filled in first, so guide text cannot receive it.
        self.assertIn(fixture, page)
        self.assertNotIn("__GUIDE_HTML__", page)


if __name__ == "__main__":
    unittest.main()
