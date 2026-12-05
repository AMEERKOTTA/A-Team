import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402
import store  # noqa: E402

OLD_FLOORS = """CREATE TABLE floors (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, path TEXT NOT NULL, github TEXT,
    main_branch TEXT NOT NULL DEFAULT 'main', deploy_cmd TEXT,
    state TEXT NOT NULL DEFAULT 'ready', state_msg TEXT, created REAL)"""


def memdb():
    conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


class MigrationTest(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = memdb()

    def tearDown(self):
        store._conn.close()
        store._conn = self._orig

    def test_backfill_from_deploy_cmd(self):
        store._conn.execute(OLD_FLOORS)
        store._conn.execute("INSERT INTO floors (name, path, deploy_cmd) VALUES ('a', '.', 'npm run deploy')")
        store._conn.execute("INSERT INTO floors (name, path) VALUES ('b', '.')")
        store.init()
        store.init()   # running it again is harmless
        rows = {r["name"]: r for r in store.q("SELECT name, deploy_mode, deploy_cmd, deploy_steps FROM floors")}
        self.assertEqual(rows["a"]["deploy_mode"], "command")
        self.assertEqual(rows["a"]["deploy_cmd"], "npm run deploy")   # deploy_cmd is kept
        self.assertEqual(rows["b"]["deploy_mode"], "manual")
        self.assertIsNone(rows["b"]["deploy_steps"])

    def test_new_db_defaults_to_manual(self):
        store.init()
        fid = store.ex("INSERT INTO floors (name, path) VALUES ('x', '.')")
        self.assertEqual(store.one("SELECT deploy_mode FROM floors WHERE id=?", (fid,))["deploy_mode"], "manual")

    def test_seed_keeps_self_floor_automatic_once(self):
        store._conn.execute(OLD_FLOORS)
        store._conn.execute("INSERT INTO floors (name, path, github) VALUES ('A-Team', '.', 'o/a-team')")
        store._conn.execute("INSERT INTO floors (name, path, github) VALUES ('other', '.', 'o/other')")
        store.init()
        with mock.patch.object(engine, "is_self_floor", lambda f: f["name"] == "A-Team"):
            engine.seed_deploy_modes()
            modes = {r["name"]: r["deploy_mode"] for r in store.q("SELECT name, deploy_mode FROM floors")}
            self.assertEqual(modes, {"A-Team": "none", "other": "manual"})
            store.ex("UPDATE floors SET deploy_mode='manual' WHERE name='A-Team'")   # the user's choice
            engine.seed_deploy_modes()
        self.assertEqual(store.one("SELECT deploy_mode FROM floors WHERE name='A-Team'")["deploy_mode"], "manual")

    def test_default_for_new_floor(self):
        with mock.patch.object(engine, "is_self_floor", return_value=True):
            self.assertEqual(engine.default_deploy_mode({"github": "o/a"}), "none")
        with mock.patch.object(engine, "is_self_floor", return_value=False):
            self.assertEqual(engine.default_deploy_mode({"github": "o/b"}), "manual")


class DeployTest(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = memdb()
        store.init()
        self.fid = store.ex("INSERT INTO floors (name, path) VALUES ('f', '.')")
        self.tid = store.ex("INSERT INTO tickets (floor_id, text, status, branch) "
                            "VALUES (?, 'x', 'awaiting_deploy', 'agent/t-1')", (self.fid,))

    def tearDown(self):
        store._conn.close()
        store._conn = self._orig

    def run_deploy(self, mode, cmd=None):
        store.ex("UPDATE floors SET deploy_mode=?, deploy_cmd=? WHERE id=?", (mode, cmd, self.fid))
        with mock.patch.object(engine, "ensure_worktree", return_value=Path(".")), \
                mock.patch.object(engine, "rebase_on_main", return_value=None), \
                mock.patch.object(engine, "send_back_reserved", return_value=False), \
                mock.patch.object(engine, "run_test_suite", return_value=(True, "PASSED")), \
                mock.patch.object(engine, "remove_worktree"), \
                mock.patch.object(engine, "is_self_floor", return_value=False), \
                mock.patch.object(engine, "sh", return_value="") as sh:
            engine.deploy(self.tid)
        ran_cmd = any(c.args[0][:1] == ["powershell"] for c in sh.call_args_list)
        merged = any(c.args[0][:2] == ["git", "merge"] for c in sh.call_args_list)
        return store.one("SELECT * FROM tickets WHERE id=?", (self.tid,)), ran_cmd, merged

    def test_manual_merges_and_stops(self):
        t, ran_cmd, merged = self.run_deploy("manual", "npm run deploy")
        self.assertTrue(merged)
        self.assertFalse(ran_cmd)
        self.assertEqual(t["status"], "awaiting_hand_deploy")
        self.assertIsNone(t["shipped_at"])

    def test_command_runs_it(self):
        t, ran_cmd, _ = self.run_deploy("command", "npm run deploy")
        self.assertTrue(ran_cmd)
        self.assertEqual(t["status"], "done")

    def test_none_goes_straight_to_done(self):
        t, ran_cmd, _ = self.run_deploy("none", "npm run deploy")
        self.assertFalse(ran_cmd)
        self.assertEqual(t["status"], "done")


if __name__ == "__main__":
    unittest.main()
