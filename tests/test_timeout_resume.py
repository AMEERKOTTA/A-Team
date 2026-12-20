"""A dev run stopped by CLAUDE_TIMEOUT keeps its Claude session, so ↻ Retry resumes it.

T-176 (platform) ran 20 minutes, wrote ~2,000 changed lines into its worktree, and was stopped.
The session id was thrown away, so a retry would start a fresh Claude that remembers nothing
of the half-done edits it finds in the folder.
"""
import json
import sqlite3
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402
import store  # noqa: E402

SID = "c0ffee00-1111-2222-3333-444455556666"


class FakeClaude:
    """Prints its session id, then hangs until killed - like a run that is still going at the limit."""
    pid = 4242

    def __init__(self, *a, **kw):
        self.killed = threading.Event()
        self.stdin = mock.MagicMock()
        self.stdout = self._lines()

    def _lines(self):
        yield json.dumps({"type": "system", "subtype": "init", "session_id": SID, "model": "m"}) + "\n"
        self.killed.wait(5)

    def poll(self):
        return 0 if self.killed.is_set() else None

    def wait(self):
        return 0

    def kill(self):
        self.killed.set()


class TimeoutKeepsSessionTest(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store.init()
        self.fid = store.ex("INSERT INTO floors (name, path, main_branch) VALUES ('platform', '.', 'main')")
        self.dev = dict(store.one("SELECT * FROM agents WHERE id=?",
                                  (store.ex("INSERT INTO agents (floor_id, name, role) VALUES (?, 'Dev 1', 'dev')",
                                            (self.fid,)),)))
        self.tid = store.ex("INSERT INTO tickets (floor_id, text, status) VALUES (?, 'Foodics page', 'in_progress')",
                            (self.fid,))

    def tearDown(self):
        engine.busy.clear()
        store._conn.close()
        store._conn = self._orig

    def run_until_timeout(self, role=None):
        ticket = dict(store.one("SELECT * FROM tickets WHERE id=?", (self.tid,)))
        with mock.patch.object(engine.subprocess, "Popen", FakeClaude), \
                mock.patch.object(engine, "_kill_tree", side_effect=lambda p: p.kill()), \
                mock.patch.object(engine, "floor_claude", return_value="main"), \
                mock.patch.object(engine, "claude_env", return_value={}):
            with self.assertRaises(engine.StepError) as e:
                engine.run_claude(ticket, self.dev, "do it", ".", role=role, timeout=0.3)
        self.assertIn("ran longer than", str(e.exception))

    def test_dev_timeout_saves_the_session_for_retry(self):
        self.run_until_timeout()
        self.assertEqual(store.one("SELECT session_id FROM tickets WHERE id=?", (self.tid,))["session_id"], SID)
        run = store.one("SELECT session_id, ok FROM runs WHERE ticket_id=?", (self.tid,))
        self.assertEqual((run["session_id"], run["ok"]), (SID, 0))   # 💬 Sessions can still show it

    def test_reviewer_timeout_never_becomes_the_retry_session(self):
        self.run_until_timeout(role="reviewer")
        self.assertIsNone(store.one("SELECT session_id FROM tickets WHERE id=?", (self.tid,))["session_id"])
        self.assertEqual(store.one("SELECT session_id FROM runs WHERE ticket_id=?", (self.tid,))["session_id"], SID)


if __name__ == "__main__":
    unittest.main()
