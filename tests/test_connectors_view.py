"""Connectors have their own sidebar view, not a section inside Settings (T-131)."""
import os
import re
import unittest

PUBLIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'public')


def read(name):
    with open(os.path.join(PUBLIC, name), encoding='utf-8') as f:
        return f.read()


class ConnectorsViewTest(unittest.TestCase):
    def test_nav_item_and_view_exist(self):
        html = read('index.html')
        self.assertIn('data-view="connectors"', html)
        self.assertIn('id="view-connectors"', html)

    def test_rendered_by_its_own_view_not_settings(self):
        js = read('app.js')
        self.assertIn("if (view === 'connectors') renderConnectors();", js)
        settings = re.search(r'function renderSettings\(\)(.*?)\n}\n', js, re.S).group(1)
        self.assertNotIn('data-testconn', settings)
        connectors = re.search(r'function renderConnectors\(\)(.*?)\n}\n', js, re.S).group(1)
        self.assertIn('data-testconn', connectors)


if __name__ == '__main__':
    unittest.main()
