import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402
import store  # noqa: E402


class FakePopen:
    """Stands in for the Claude CLI: records its args and returns one result event."""
    last_args = None

    def __init__(self, args, **kw):
        FakePopen.last_args = args
        self.stdin = io.StringIO()
        self.stdout = io.StringIO(json.dumps({"type": "result", "result": "ok", "usage": {}}) + "\n")
        self.pid = 0

    def poll(self):
        return 0

    def wait(self):
        return 0


class FloorExtrasTest(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store._conn.executescript(store.SCHEMA)
        store._conn.execute("ALTER TABLE runs ADD COLUMN claude_account TEXT")
        store._conn.execute("ALTER TABLE floors ADD COLUMN claude_account TEXT")
        self.tmp = tempfile.TemporaryDirectory()
        self._dir = mock.patch.object(engine, "EXTRAS_DIR", Path(self.tmp.name))
        self._dir.start()
        self.fid = store.ex("INSERT INTO floors (name, path) VALUES ('w', ?)", (self.tmp.name,))
        add = "INSERT INTO floor_extras (floor_id, kind, name, config, read_only, enabled) VALUES (?,?,?,?,?,?)"
        store.ex(add, (self.fid, "mcp", "postgres", json.dumps({"command": "pg-mcp"}), 1, 1))
        store.ex(add, (self.fid, "mcp", "github", json.dumps({"type": "http", "url": "https://x"}), 0, 1))
        store.ex(add, (self.fid, "mcp", "off", json.dumps({"command": "nope"}), 1, 0))
        store.ex(add, (self.fid, "skill", "Brand Voice", json.dumps({"content": "---\nname: brand-voice\n---\nBe kind."}), 0, 1))
        self.ticket = {"id": 1, "floor_id": self.fid}

    def tearDown(self):
        self._dir.stop()
        store._conn.close()
        store._conn = self._orig
        self.tmp.cleanup()

    def run_as(self, role):
        agent = {"id": 1, "name": "A", "role": role, "model": None}
        with mock.patch.object(engine.subprocess, "Popen", FakePopen):
            engine.run_claude(self.ticket, agent, "hi", self.tmp.name)
        return FakePopen.last_args

    def arg(self, args, flag):
        return args[args.index(flag) + 1]

    def test_dev_gets_all_enabled_connectors_and_skills(self):
        args = self.run_as("dev")
        tools = self.arg(args, "--allowedTools").split(",")
        self.assertIn("mcp__postgres", tools)
        self.assertIn("mcp__github", tools)
        self.assertNotIn("mcp__off", tools)
        self.assertIn("Skill", tools)
        self.assertIn("--strict-mcp-config", args)
        cfg = json.loads(Path(self.arg(args, "--mcp-config")).read_text(encoding="utf-8"))
        self.assertEqual(set(cfg["mcpServers"]), {"postgres", "github"})
        plugin = Path(self.arg(args, "--plugin-dir"))
        self.assertTrue((plugin / ".claude-plugin" / "plugin.json").is_file())
        self.assertIn("Be kind.", (plugin / "skills" / "brand-voice" / "SKILL.md").read_text(encoding="utf-8"))
        logs = " ".join(r["text"] for r in store.q("SELECT text FROM logs"))
        self.assertIn("Connectors: postgres, github", logs)
        self.assertIn("Skills: brand-voice", logs)

    def test_reviewer_only_gets_read_only_connectors(self):
        args = self.run_as("reviewer")
        tools = self.arg(args, "--allowedTools").split(",")
        self.assertIn("mcp__postgres", tools)
        self.assertNotIn("mcp__github", tools)
        self.assertNotIn("Edit", tools)
        cfg = json.loads(Path(self.arg(args, "--mcp-config")).read_text(encoding="utf-8"))
        self.assertEqual(set(cfg["mcpServers"]), {"postgres"})

    def test_no_extras_no_extra_args(self):
        store.ex("DELETE FROM floor_extras")
        args = self.run_as("dev")
        self.assertNotIn("--mcp-config", args)
        self.assertNotIn("--plugin-dir", args)
        self.assertEqual(self.arg(args, "--allowedTools"), engine.TOOLS["dev"])


if __name__ == "__main__":
    unittest.main()
