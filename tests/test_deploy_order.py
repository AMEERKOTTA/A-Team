"""The platform's deploy steps: the new code reaches the server before migrate runs (T-187 showed zero cancelled
because migrate ran first and could not see the new sql/ file)."""
import json
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402
import store  # noqa: E402

PULL, DEPLOY, MIGRATE, RESTART = engine.PLATFORM_DEPLOY["steps"]
OLD = [PULL, MIGRATE, DEPLOY]   # the order seeded before the fix


class DeployOrderTest(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store.init()

    def tearDown(self):
        store._conn.close()
        store._conn = self._orig

    def floor(self, steps):
        fid = store.ex("INSERT INTO floors (name, path, main_branch, github, deploy_steps) VALUES (?,?,?,?,?)",
                       (f"platform {len(store.q('SELECT id FROM floors'))}", ".", "main", "IOKitchens/platform", steps))
        engine.seed_deploy_settings()
        return store.one("SELECT * FROM floors WHERE id=?", (fid,))

    def names(self, floor, files):
        return [s["name"] for s in engine.deploy_steps(floor, files)]

    def test_new_workspace_deploys_then_migrates_then_restarts(self):
        f = self.floor(None)
        self.assertEqual(self.names(f, ["app/dsr.py", "sql/038_x.sql"]), ["pull", "deploy", "migrate", "restart"])
        self.assertEqual(self.names(f, ["app/dsr.py"]), ["pull", "deploy"])

    def test_the_old_seeded_order_is_upgraded(self):
        f = self.floor(json.dumps(OLD, indent=2))
        self.assertEqual(self.names(f, ["sql/038_x.sql"]), ["pull", "deploy", "migrate", "restart"])

    def test_steps_the_owner_changed_are_left_alone(self):
        for mine in (json.dumps(OLD + [{"name": "rollup", "cmd": "x"}]), json.dumps([DEPLOY]), "", "{not json"):
            self.assertEqual(self.floor(mine)["deploy_steps"], mine)


if __name__ == "__main__":
    unittest.main()
