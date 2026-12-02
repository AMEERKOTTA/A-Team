import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import store  # noqa: E402


class DependsOnTest(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store._conn.executescript(store.SCHEMA)
        store._conn.execute("ALTER TABLE tickets ADD COLUMN kind TEXT NOT NULL DEFAULT 'task'")  # added by init()

    def tearDown(self):
        store._conn.close()
        store._conn = self._orig

    def test_add_tasks_chains_dependencies(self):
        a, b, c = store.add_tasks(1, ["a", "b", "c"])
        deps = {r["id"]: r["depends_on"] for r in store.q("SELECT id, depends_on FROM tickets")}
        self.assertEqual(deps, {a: None, b: a, c: b})

    def test_claim_waits_for_dependency_done(self):
        a, b = store.add_tasks(1, ["a", "b"])
        self.assertEqual(store.claim(1, "todo", "in_progress", 1)["id"], a)
        self.assertIsNone(store.claim(1, "todo", "in_progress", 2))   # b waits on a
        store.update_ticket(a, status="done")
        self.assertEqual(store.claim(1, "todo", "in_progress", 2)["id"], b)


if __name__ == "__main__":
    unittest.main()
