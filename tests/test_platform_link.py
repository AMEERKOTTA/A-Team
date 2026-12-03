import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402
import store  # noqa: E402


class PlatformLinkTest(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store.init()
        self.src_floor = store.ex("INSERT INTO floors (name, path) VALUES ('mbal', 'x')")
        self.own_floor = store.ex("INSERT INTO floors (name, path) VALUES ('A-Team', 'y')")
        self.src = store.ex("INSERT INTO tickets (floor_id, text, status) VALUES (?, 'broken', 'failed')",
                            (self.src_floor,))
        self.new = store.ex("INSERT INTO tickets (floor_id, text, status) VALUES (?, 'fix it', 'todo')",
                            (self.own_floor,))

    def tearDown(self):
        store._conn.close()
        store._conn = self._orig

    def test_migration_adds_integer_column(self):
        cols = {r[1]: r[2] for r in store._conn.execute("PRAGMA table_info(tickets)")}
        self.assertEqual(cols.get("platform_ticket"), "INTEGER")
        store.init()   # running it again must not fail

    def test_link_stores_id_and_logs_on_both(self):
        engine.link_platform(self.src, self.new)
        self.assertEqual(store.one("SELECT platform_ticket FROM tickets WHERE id=?", (self.src,))["platform_ticket"],
                         self.new)
        src_logs = [r["text"] for r in store.q("SELECT text FROM logs WHERE ticket_id=?", (self.src,))]
        new_logs = [r["text"] for r in store.q("SELECT text FROM logs WHERE ticket_id=?", (self.new,))]
        self.assertTrue(any(f"T-{self.new}" in s and "A-Team" in s for s in src_logs), src_logs)
        self.assertTrue(any(f"T-{self.src}" in s and "mbal" in s for s in new_logs), new_logs)

    def test_unknown_ticket_rejected(self):
        with self.assertRaises(ValueError):
            engine.link_platform(self.src, 99999)


if __name__ == "__main__":
    unittest.main()
