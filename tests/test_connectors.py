import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402
import store  # noqa: E402

LIST_OUT = """Checking MCP server health...

github: npx -y @modelcontextprotocol/server-github - ✓ Connected
db: https://db.example/mcp (HTTP) - ✗ Failed to connect
claude.ai Gmail: https://gmail.mcp.claude.com/mcp - ! Needs authentication
"""


class ConnectorsTest(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store._conn.executescript(store.SCHEMA)
        store._conn.execute("ALTER TABLE floors ADD COLUMN claude_account TEXT")
        store.ex("INSERT INTO claude_accounts (id, label, config_dir, created) VALUES ('max', 'Max', 'C:/cfg/max', 0)")
        self.repo = tempfile.TemporaryDirectory()
        (Path(self.repo.name) / ".mcp.json").write_text(
            json.dumps({"mcpServers": {"github": {"command": "npx"}}}), encoding="utf-8")
        self.fid = store.ex("INSERT INTO floors (name, path, claude_account) VALUES ('w', ?, 'max')", (self.repo.name,))
        store.kv_set(f"mcp_servers:{self.fid}", {"db": {"type": "http", "url": "https://db.example/mcp"}})

    def tearDown(self):
        store._conn.close()
        store._conn = self._orig
        self.repo.cleanup()

    def test_parse_marks_each_connector(self):
        rows = engine.parse_mcp_list(LIST_OUT)
        self.assertEqual([(r["name"], r["ok"]) for r in rows],
                         [("github", True), ("db", False), ("claude.ai Gmail", False)])
        self.assertEqual(rows[2]["status"], "Needs authentication")

    def test_config_merges_repo_and_generated_servers(self):
        self.assertEqual(set(engine.mcp_config(self.fid)["mcpServers"]), {"github", "db"})

    def test_runs_as_floor_account_with_generated_config(self):
        seen = {}

        def fake_run(args, cwd, env, **kw):
            seen["args"], seen["env"] = args, env
            seen["cfg"] = json.loads((Path(cwd) / ".mcp.json").read_text(encoding="utf-8"))
            return subprocess.CompletedProcess(args, 0, LIST_OUT, "")

        with mock.patch.object(engine.subprocess, "run", fake_run):
            res = engine.test_connectors(self.fid)
        self.assertEqual(seen["args"], ["claude", "mcp", "list"])
        self.assertEqual(seen["env"]["CLAUDE_CONFIG_DIR"], "C:/cfg/max")
        self.assertEqual(set(seen["cfg"]["mcpServers"]), {"github", "db"})
        self.assertEqual(len(res["connectors"]), 3)

    def test_failure_without_output_is_reported(self):
        with mock.patch.object(engine.subprocess, "run",
                               lambda args, **kw: subprocess.CompletedProcess(args, 1, "", "not logged in")):
            with self.assertRaisesRegex(engine.StepError, "not logged in"):
                engine.test_connectors(self.fid)


if __name__ == "__main__":
    unittest.main()
