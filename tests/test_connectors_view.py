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

    def test_only_selected_workspace_with_its_extras(self):
        """T-132: the view shows the sidebar's workspace only, with add / update / remove."""
        js = read('app.js')
        connectors = re.search(r'function renderConnectors\(\)(.*?)\n}\n', js, re.S).group(1)
        self.assertNotIn('S.floors.map', connectors)
        self.assertIn('x.id === floorId', connectors)
        for hook in ('data-addextra', 'data-xtoggle', 'data-xsave', 'data-xrm'):
            self.assertIn(hook, connectors)
        pick = re.search(r'function pickFloor\(id\)(.*?)\n}\n', js, re.S).group(1)
        self.assertIn("'connectors'", pick)   # switching workspace stays on this view


if __name__ == '__main__':
    unittest.main()
