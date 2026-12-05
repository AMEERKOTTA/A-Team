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

    def test_over_token_limit_not_picked_up_again(self):
        store.ex("INSERT INTO runs (ticket_id, input_tokens, output_tokens) VALUES (?, ?, ?)",
                 (self.tid, 1000, engine.MAX_TICKET_TOKENS))
        with mock.patch.object(engine, "run_claude", side_effect=AssertionError("must not run")), \
                mock.patch.object(engine, "ensure_worktree", side_effect=AssertionError("must not run")):
            engine.dev_job(self.dev, store.claim(self.fid, "todo", "in_progress", 1))
        t = self.ticket()
        self.assertEqual(t["status"], "failed")
        self.assertIn("token limit", t["feedback"])
        self.assertEqual(t["attempts"], 0)
        self.assertIsNone(store.claim(self.fid, "todo", "in_progress", 1))
        self.assertIsNone(store.claim(self.fid, "review", "reviewing", 2))

    def test_cache_reads_count_at_a_tenth(self):
        # T-132: one normal dev run, mostly cache reads. Counted in full it was 2,196,351 tokens
        # and the ticket was failed; weighted it is ~0.3M, well under the limit.
        store.ex("INSERT INTO runs (ticket_id, input_tokens, output_tokens, cache_read, cache_write) "
                 "VALUES (?, 56, 12258, 2112889, 71148)", (self.tid,))
        self.assertEqual(engine.ticket_tokens(self.tid), 56 + 12258 + 71148 + 211288)
        self.assertFalse(engine.stop_if_over_tokens(self.ticket()))
        self.assertEqual(self.ticket()["status"], "todo")


if __name__ == "__main__":
    unittest.main()
