import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402
import store  # noqa: E402


class LimitsTest(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store._conn.executescript(store.SCHEMA)
        store._conn.execute("ALTER TABLE tickets ADD COLUMN kind TEXT NOT NULL DEFAULT 'task'")
        store._conn.execute("ALTER TABLE tickets ADD COLUMN session_id TEXT")
        self.fid = store.ex("INSERT INTO floors (name, path) VALUES ('f', '.')")
        self.tid = store.ex("INSERT INTO tickets (floor_id, text) VALUES (?, 'do a thing')", (self.fid,))
        self.dev = {"id": 1, "name": "Dev 1", "role": "dev"}
        self.reviewer = {"id": 2, "name": "Reviewer", "role": "reviewer"}

    def tearDown(self):
        store._conn.close()
        store._conn = self._orig

    def ticket(self):
        return store.one("SELECT * FROM tickets WHERE id=?", (self.tid,))

    def test_conflict_every_review_ends_failed(self):
        def fake_rebase(floor, ticket, wt, agent_id=None, keep_conflict=False):
            return None if keep_conflict else "CONFLICT (content): Merge conflict in app.py"

        with mock.patch.object(engine, "ensure_worktree", return_value=Path(".")), \
                mock.patch.object(engine, "rebase_on_main", side_effect=fake_rebase), \
                mock.patch.object(engine, "run_claude", return_value="done"), \
                mock.patch.object(engine, "sh", return_value="M app.py"), \
                mock.patch.object(engine, "run_test_suite", return_value=(True, "PASSED")):
            for _ in range(10):   # far more rounds than MAX_ATTEMPTS: must stop on its own
                t = store.claim(self.fid, "todo", "in_progress", 1)
                if not t:
                    break
                engine.dev_job(self.dev, t)
                t = store.claim(self.fid, "review", "reviewing", 2)
                self.assertIsNotNone(t)
                engine.review_job(self.reviewer, t)
        t = self.ticket()
        self.assertEqual(t["status"], "failed")
        self.assertEqual(t["attempts"], engine.MAX_ATTEMPTS)
        self.assertTrue(t["feedback"].startswith(engine.CONFLICT_PREFIX))

    def test_a_big_ticket_is_never_stopped_for_its_token_use(self):
        # T-173: 12.5M tokens (1.58M weighted) of finished, pushed work was failed by a 1.5M cap before
        # review, and Retry could never get past it. There is no per-ticket cap now: it goes on to review.
        store.ex("INSERT INTO runs (ticket_id, input_tokens, output_tokens, cache_read) VALUES (?, ?, ?, ?)",
                 (self.tid, 2_000_000, 500_000, 10_000_000))
        self.assertFalse(hasattr(engine, "MAX_TICKET_TOKENS"))
        with mock.patch.object(engine, "ensure_worktree", return_value=Path(".")), \
                mock.patch.object(engine, "rebase_on_main", return_value=None), \
                mock.patch.object(engine, "run_claude", return_value="done"), \
                mock.patch.object(engine, "sh", return_value="M app.py"), \
                mock.patch.object(engine, "run_test_suite", return_value=(True, "PASSED")):
            engine.dev_job(self.dev, store.claim(self.fid, "todo", "in_progress", 1))
        self.assertEqual(self.ticket()["status"], "review")


if __name__ == "__main__":
    unittest.main()
