import json
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402
import store  # noqa: E402

TEMPLATE = """pull     git -C C:\\Users\\ameer\\dev\\platform pull --ff-only
migrate  ssh ioeats-root "sudo -u ioeats /opt/ioeats/platform/ops/run.sh ingest.migrate"   when: sql/
deploy   ssh ioeats-root "bash /opt/ioeats/platform/ops/deploy.sh {sha}"
"""


class DeployStepsTextTest(unittest.TestCase):
    def test_parse_and_format_round_trip(self):
        steps = engine.parse_deploy_steps(TEMPLATE)
        self.assertEqual([s["name"] for s in steps], ["pull", "migrate", "deploy"])
        self.assertEqual(steps[1]["when"], "sql/")
        self.assertNotIn("when", steps[0])
        self.assertEqual(steps[1]["cmd"], 'ssh ioeats-root "sudo -u ioeats /opt/ioeats/platform/ops/run.sh ingest.migrate"')
        self.assertEqual(engine.parse_deploy_steps(engine.format_deploy_steps(steps)), steps)

    def test_step_without_command_rejected(self):
        with self.assertRaises(ValueError):
            engine.parse_deploy_steps("pull")

    def test_render_substitutes_and_filters_by_when(self):
        steps = engine.parse_deploy_steps(TEMPLATE)
        out = engine.render_deploy_steps(steps, "o/r", "main", "abc123", ["app.py"])
        self.assertEqual([s["name"] for s in out], ["pull", "deploy"])
        self.assertTrue(out[1]["cmd"].endswith('deploy.sh abc123"'))
        out = engine.render_deploy_steps(steps, "o/r", "main", "abc123", ["ingest/sql/001.sql"])
        self.assertEqual([s["name"] for s in out], ["pull", "migrate", "deploy"])


class HandDeployTest(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store.init()
        self.fid = store.ex("INSERT INTO floors (name, path, deploy_steps) VALUES ('platform', '.', ?)",
                            (json.dumps(engine.parse_deploy_steps(TEMPLATE)),))
        self.tid = store.ex("INSERT INTO tickets (floor_id, text, status, branch) VALUES (?, 'x', 'awaiting_deploy', 'agent/t-1')",
                            (self.fid,))

    def tearDown(self):
        store._conn.close()
        store._conn = self._orig

    def fake_sh(self, args, *a, **k):
        if args[:3] == ["git", "diff", "--name-only"]:
            return "sql/002_add.sql\napp.py"
        if args[:2] == ["git", "rev-parse"]:
            return "deadbeef"
        return ""

    def test_deploy_stops_at_awaiting_hand_deploy_with_steps(self):
        with mock.patch.object(engine, "ensure_worktree", return_value=Path(".")), \
                mock.patch.object(engine, "rebase_on_main", return_value=None), \
                mock.patch.object(engine, "run_test_suite", return_value=(True, "PASSED")), \
                mock.patch.object(engine, "remove_worktree"), \
                mock.patch.object(engine, "is_self_floor", return_value=False), \
                mock.patch.object(engine, "sh", side_effect=self.fake_sh):
            engine.deploy(self.tid)
        t = store.one("SELECT * FROM tickets WHERE id=?", (self.tid,))
        self.assertEqual(t["status"], "awaiting_hand_deploy")
        steps = json.loads(t["deploy_steps"])
        self.assertEqual([s["name"] for s in steps], ["pull", "migrate", "deploy"])
        self.assertIn("deadbeef", steps[2]["cmd"])
        self.assertIsNone(t["shipped_at"])

    def test_seed_platform_floor_5(self):
        store.ex("DELETE FROM kv WHERE key='seeded_deploy_steps_5'")
        store.ex("INSERT INTO floors (id, name, path) VALUES (5, 'platform-repo', '.')")
        store.seed_platform_deploy_steps()
        steps = json.loads(store.one("SELECT deploy_steps FROM floors WHERE id=5")["deploy_steps"])
        self.assertEqual([s["name"] for s in steps], ["pull", "migrate", "deploy"])
        self.assertEqual(steps[1]["when"], "sql/")
        # cleared by the owner later: never seeded again
        store.ex("UPDATE floors SET deploy_steps=NULL WHERE id=5")
        store.seed_platform_deploy_steps()
        self.assertIsNone(store.one("SELECT deploy_steps FROM floors WHERE id=5")["deploy_steps"])


if __name__ == "__main__":
    unittest.main()
