"""Parked (backlog) tickets show on the board in a Later column, not only under Timeline.

They used to sit in no column at all, so a ticket the owner had just filed looked lost.
"""
import os
import re
import unittest

PUBLIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'public')


def read(name):
    with open(os.path.join(PUBLIC, name), encoding='utf-8') as f:
        return f.read()


class BoardLaterColumnTest(unittest.TestCase):
    def setUp(self):
        self.js = read('app.js')

    def test_every_status_has_a_column(self):
        """No ticket status may fall outside every board column."""
        cols = re.search(r'const COLS = \[(.*?)\];', self.js, re.S).group(1)
        shown = set(re.findall(r"'([a-z_]+)'", ''.join(re.findall(r'has: \[(.*?)\]', cols))))
        for status in ('backlog', 'todo', 'in_progress', 'review', 'reviewing', 'batched', 'awaiting_deploy',
                       'deploying', 'awaiting_hand_deploy', 'done', 'failed', 'delivered', 'blocked'):
            self.assertIn(status, shown, f'{status} tickets would not show on the board')

    def test_later_column_only_when_something_is_parked(self):
        self.assertIn("has: ['backlog'], optional: true", self.js)
        self.assertIn('.filter(g => !g.optional || g.ts.length)', self.js)
        self.assertIn("setProperty('--cols', groups.length)", self.js)
        self.assertIn('repeat(var(--cols, 5)', read('style.css'))

    def test_parked_card_can_be_moved_to_todo(self):
        card = re.search(r'function ticketCard\(t\)(.*?)\n}\n', self.js, re.S).group(1)
        self.assertIn("t.status === 'backlog'", card)
        self.assertIn('data-promote', card)
        self.assertIn("$$('#board [data-promote]')", self.js)
        # the Timeline list binds only its own buttons, so a board click promotes once
        self.assertIn("$$('#later-list [data-promote]')", self.js)


if __name__ == '__main__':
    unittest.main()
