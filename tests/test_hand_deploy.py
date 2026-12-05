import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import store  # noqa: E402


class HandDeployTest(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store.init()

    def tearDown(self):
        store._conn.close()
        store._conn = self._orig

    def ticket(self, status):
        return store.ex("INSERT INTO tickets (floor_id, text, status) VALUES (1, 'x', ?)", (status,))

    def row(self, tid):
        return store.one("SELECT * FROM tickets WHERE id=?", (tid,))

    def test_restart_leaves_awaiting_hand_deploy_alone(self):
        hand, mid = self.ticket("awaiting_hand_deploy"), self.ticket("deploying")
        store.init()
        self.assertEqual(self.row(hand)["status"], "awaiting_hand_deploy")
        self.assertEqual(self.row(mid)["status"], "awaiting_deploy")

    def test_mark_shipped_moves_to_done_and_sets_shipped_at(self):
        tid = self.ticket("awaiting_hand_deploy")
        self.assertTrue(store.mark_shipped(tid))
        t = self.row(tid)
        self.assertEqual(t["status"], "done")
        self.assertIsNotNone(t["shipped_at"])

    def test_mark_shipped_only_from_awaiting_hand_deploy(self):
        for status in ("awaiting_deploy", "review", "todo", "done"):
            tid = self.ticket(status)
            self.assertFalse(store.mark_shipped(tid))
            self.assertEqual(self.row(tid)["status"], status)
            self.assertIsNone(self.row(tid)["shipped_at"])

    def test_didnt_ship_keeps_waiting_with_a_note(self):
        tid = self.ticket("awaiting_hand_deploy")
        self.assertTrue(store.mark_not_shipped(tid, "deploy.sh rolled back"))
        t = self.row(tid)
        self.assertEqual((t["status"], t["feedback"]), ("awaiting_hand_deploy", "deploy.sh rolled back"))
        self.assertIsNone(t["shipped_at"])
        self.assertFalse(store.mark_not_shipped(self.ticket("todo"), "nope"))


if __name__ == "__main__":
    unittest.main()
