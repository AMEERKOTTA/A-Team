import json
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


class FloorExtrasCrudTest(unittest.TestCase):
    """Each workspace manages only its own skills / connectors (T-132)."""
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store.init()

    def tearDown(self):
        store._conn.close()
        store._conn = self._orig

    def test_extras_are_per_floor(self):
        store.add_extra(1, "connector", "slack")
        store.add_extra(1, "skill", "pdf")
        store.add_extra(2, "connector", "notion")
        self.assertEqual([(x["kind"], x["name"]) for x in store.extras(1)], [("skill", "pdf"), ("connector", "slack")])
        self.assertEqual([x["name"] for x in store.extras(2)], ["notion"])

    def test_add_validates(self):
        with self.assertRaises(ValueError):
            store.add_extra(1, "plugin", "x")
        with self.assertRaises(ValueError):
            store.add_extra(1, "skill", "  ")
        store.add_extra(1, "skill", "pdf")
        with self.assertRaises(ValueError):
            store.add_extra(1, "skill", "pdf")
        with self.assertRaises(ValueError):
            store.add_extra(1, "skill", "docx", "[1, 2]")

    def test_update_and_remove(self):
        xid = store.add_extra(1, "connector", "slack")
        store.update_extra(xid, enabled=False)
        self.assertEqual(store.extras(1)[0]["enabled"], 0)
        store.update_extra(xid, overrides='{"channel": "dev"}')
        x = store.extras(1)[0]
        self.assertEqual((x["enabled"], json.loads(x["overrides_json"])), (0, {"channel": "dev"}))
        store.update_extra(xid, enabled=True)          # settings untouched when not given
        self.assertEqual(json.loads(store.extras(1)[0]["overrides_json"]), {"channel": "dev"})
        store.update_extra(xid, overrides="")
        self.assertIsNone(store.extras(1)[0]["overrides_json"])
        with self.assertRaises(ValueError):
            store.update_extra(xid, overrides="not json")
        store.remove_extra(xid)
        self.assertEqual(store.extras(1), [])


if __name__ == "__main__":
    unittest.main()
