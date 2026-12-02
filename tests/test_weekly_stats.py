import sqlite3
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import store  # noqa: E402


class WeeklyStatsTest(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store._conn.executescript(store.SCHEMA)

    def tearDown(self):
        store._conn.close()
        store._conn = self._orig

    def test_counts_and_costs_per_week(self):
        now = time.time()
        old = now - 14 * 86400
        aid = store.ex("INSERT INTO agents (name, role, floor_id) VALUES ('Dev 1','dev',1)")
        for status, attempts, ts in [("done", 2, now), ("failed", 3, now), ("todo", 0, now), ("done", 1, old)]:
            store.ex("INSERT INTO tickets (floor_id, text, status, attempts, created, updated) VALUES (1,'x',?,?,?,?)",
                     (status, attempts, ts, ts))
        for model, cost, ts in [("opus", 1.5, now), ("sonnet", 0.5, now), ("opus", 2.0, old)]:
            store.ex("INSERT INTO runs (agent_id, model, started, input_tokens, output_tokens, cost_usd) "
                     "VALUES (?,?,?,10,5,?)", (aid, model, ts, cost))

        weeks = store.weekly_stats()
        self.assertEqual(len(weeks), 2)
        cur, prev = weeks
        self.assertEqual((cur["added"], cur["shipped"], cur["failed"], cur["review_rounds"]), (3, 1, 1, 5))
        self.assertEqual((cur["runs"], cur["tokens"]), (2, 30))
        self.assertAlmostEqual(cur["cost"], 2.0)
        self.assertEqual(cur["by_model"], [{"model": "opus", "cost": 1.5}, {"model": "sonnet", "cost": 0.5}])
        self.assertEqual(cur["by_agent"], [{"agent": "Dev 1", "cost": 2.0}])
        self.assertEqual((prev["added"], prev["shipped"], prev["runs"]), (1, 1, 1))
        self.assertGreater(cur["week"], prev["week"])


if __name__ == "__main__":
    unittest.main()
