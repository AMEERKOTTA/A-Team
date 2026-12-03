import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402
import store  # noqa: E402


class DeployTestGateTest(unittest.TestCase):
    """deploy() runs the workspace's test_cmd before merging, and only then."""

    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store._conn.executescript(store.SCHEMA)
        for sql in ("ALTER TABLE floors ADD COLUMN gh_account TEXT",
                    "ALTER TABLE floors ADD COLUMN test_cmd TEXT",
                    "ALTER TABLE tickets ADD COLUMN kind TEXT NOT NULL DEFAULT 'task'",
                    "ALTER TABLE tickets ADD COLUMN tests TEXT",
                    "ALTER TABLE tickets ADD COLUMN shipped_at REAL"):
            store._conn.execute(sql)
        self.fid = store.ex("INSERT INTO floors (name, path) VALUES ('f', '.')")
        self.tid = store.ex("INSERT INTO tickets (floor_id, text, status, branch) "
                            "VALUES (?, 'do a thing', 'awaiting_deploy', 'agent/t-1')", (self.fid,))
        self.sh_calls = []

    def tearDown(self):
        store._conn.close()
        store._conn = self._orig

    def deploy(self, test_cmd, result=(True, "PASSED: OK")):
        store.ex("UPDATE floors SET test_cmd=? WHERE id=?", (test_cmd, self.fid))
        with mock.patch.object(engine, "ensure_worktree", return_value=Path(".")), \
                mock.patch.object(engine, "rebase_on_main", return_value=None), \
                mock.patch.object(engine, "remove_worktree"), \
                mock.patch.object(engine, "is_self_floor", return_value=False), \
                mock.patch.object(engine, "run_test_suite", side_effect=AssertionError("must not guess")), \
                mock.patch.object(engine, "sh", side_effect=lambda cmd, *a, **k: self.sh_calls.append(cmd) or ""), \
                mock.patch.object(engine, "run_test_cmd", return_value=result) as gate:
            engine.deploy(self.tid)
        return gate, store.one("SELECT * FROM tickets WHERE id=?", (self.tid,))

    def merged(self):
        return any(c[:2] == ["git", "merge"] for c in self.sh_calls)

    def test_gate_passes_then_merges(self):
        gate, t = self.deploy("python -m unittest")
        gate.assert_called_once_with("python -m unittest", Path("."))
        self.assertTrue(self.merged())
        self.assertEqual(t["status"], "done")
        self.assertEqual(t["tests"], "passed")

    def test_gate_fails_blocks_merge(self):
        gate, t = self.deploy("python -m unittest", (False, "FAILED: `python -m unittest` (exit 1):\nboom"))
        gate.assert_called_once()
        self.assertFalse(self.merged())
        self.assertEqual(t["status"], "todo")
        self.assertEqual(t["tests"], "failed")
        self.assertIn("boom", t["feedback"])

    def test_no_test_cmd_skips_gate(self):
        gate, t = self.deploy(None)
        gate.assert_not_called()
        self.assertTrue(self.merged())
        self.assertEqual(t["status"], "done")
        self.assertIsNone(t["tests"])

    def test_run_test_cmd_reports_exit_code(self):
        ok, out = engine.run_test_cmd("exit 0", ".")
        bad, out2 = engine.run_test_cmd("Write-Output nope; exit 3", ".")
        self.assertTrue(ok, out)
        self.assertFalse(bad)
        self.assertIn("exit 3", out2)
        self.assertIn("nope", out2)


if __name__ == "__main__":
    unittest.main()
