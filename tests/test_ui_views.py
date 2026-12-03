import re
import unittest
from pathlib import Path

PUBLIC = Path(__file__).resolve().parent.parent / "public"


class NavViewsTest(unittest.TestCase):
    """Every sidebar nav item needs a <section id="view-..."> and a render call, or go() falls back to Overview."""

    def test_every_nav_item_has_a_view_and_a_renderer(self):
        html = (PUBLIC / "index.html").read_text(encoding="utf-8")
        js = (PUBLIC / "app.js").read_text(encoding="utf-8")
        views = re.findall(r'class="nav-item" data-view="([a-z]+)"', html)
        self.assertIn("extras", views)
        for v in views:
            self.assertIn(f'id="view-{v}"', html, v)
            if v != "usage":            # usage renders from loadUsage()
                self.assertRegex(js, rf"view === '{v}'\) (\{{ )?render", v)

    def test_extras_page_has_both_tables(self):
        html = (PUBLIC / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="extras-skill"', html)
        self.assertIn('id="extras-connector"', html)


if __name__ == "__main__":
    unittest.main()
