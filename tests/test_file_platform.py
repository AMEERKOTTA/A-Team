import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402
import store  # noqa: E402


class FilePlatformTest(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store._conn.executescript(store.SCHEMA)
        store._conn.execute("ALTER TABLE tickets ADD COLUMN kind TEXT NOT NULL DEFAULT 'task'")
        self.own = store.ex("INSERT INTO floors (name, path, github) VALUES ('A-Team', '.', 'ameerkotta/a-team')")
        self.proj = store.ex("INSERT INTO floors (name, path) VALUES ('platform', '.')")
        self.tid = store.ex("INSERT INTO tickets (floor_id, text) VALUES (?, 'Review crashed on cp1252')", (self.proj,))
        self.t1 = store.ex("INSERT INTO tickets (floor_id, text) VALUES (?, 'other')", (self.proj,))
        self.patch = mock.patch.object(engine, "is_self_floor", lambda f: f["id"] == self.own)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        store._conn.close()
        store._conn = self._orig

    def test_files_a_copy_on_a_teams_workspace(self):
        new = engine.file_platform(self.tid)
        t = store.one("SELECT * FROM tickets WHERE id=?", (new,))
        self.assertEqual(t["floor_id"], self.own)
        self.assertEqual(t["status"], "todo")
        self.assertEqual(t["text"], f"[From T-{self.tid} on platform] Review crashed on cp1252")

    def test_filing_twice_returns_the_first_copy(self):
        self.assertEqual(engine.file_platform(self.tid), engine.file_platform(self.tid))
        self.assertEqual(store.one("SELECT COUNT(*) AS n FROM tickets WHERE floor_id=?", (self.own,))["n"], 1)

    def test_errors(self):
        with self.assertRaises(engine.StepError):
            engine.file_platform(9999)
        own_ticket = store.ex("INSERT INTO tickets (floor_id, text) VALUES (?, 'x')", (self.own,))
        with self.assertRaises(engine.StepError):
            engine.file_platform(own_ticket)
        with mock.patch.object(engine, "is_self_floor", lambda f: False):
            with self.assertRaises(engine.StepError):
                engine.file_platform(self.tid)


if __name__ == "__main__":
    unittest.main()
