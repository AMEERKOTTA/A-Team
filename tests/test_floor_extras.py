import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import store  # noqa: E402


class FloorExtrasMigrationTest(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row

    def tearDown(self):
        store._conn.close()
        store._conn = self._orig

    def cols(self):
        return [r[1] for r in store._conn.execute("PRAGMA table_info(floor_extras)")]

    def test_init_creates_table(self):
        store.init()
        self.assertEqual(self.cols(), ["id", "floor_id", "kind", "name", "enabled", "overrides_json"])

    def test_init_is_idempotent_and_keeps_rows(self):
        store.init()
        store.ex("INSERT INTO floor_extras (floor_id, kind, name, overrides_json) VALUES (1, 'skill', 'pdf', '{\"a\": 1}')")
        store.init()   # running the migration again must not fail or touch existing data
        store.init()
        rows = store.q("SELECT floor_id, kind, name, enabled, overrides_json FROM floor_extras")
        self.assertEqual(rows, [{"floor_id": 1, "kind": "skill", "name": "pdf", "enabled": 1,
                                 "overrides_json": '{"a": 1}'}])

    def test_kind_and_uniqueness_enforced(self):
        store.init()
        with self.assertRaises(sqlite3.IntegrityError):
            store.ex("INSERT INTO floor_extras (floor_id, kind, name) VALUES (1, 'plugin', 'x')")
        store.ex("INSERT INTO floor_extras (floor_id, kind, name) VALUES (1, 'connector', 'slack')")
        with self.assertRaises(sqlite3.IntegrityError):
            store.ex("INSERT INTO floor_extras (floor_id, kind, name) VALUES (1, 'connector', 'slack')")


if __name__ == "__main__":
    unittest.main()
