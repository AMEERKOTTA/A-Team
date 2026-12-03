import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402
import store  # noqa: E402


class RedactSecretsTest(unittest.TestCase):
    def test_hides_passwords_tokens_and_keys(self):
        out = engine.redact_secrets("PGPASSWORD=s3cret GH_TOKEN: ghp_abcdefghijklmnopqrstuvwx "
                                    "api_key='k-123' Authorization: Bearer abc.def key sk-ant-api03-xyz "
                                    "postgres://u:hunter2@h/db")
        for secret in ("s3cret", "ghp_abcdefghijklmnopqrstuvwx", "k-123", "abc.def", "sk-ant-api03-xyz", "hunter2"):
            self.assertNotIn(secret, out)
        self.assertIn("PGPASSWORD=***", out)

    def test_plain_text_unchanged(self):
        self.assertEqual(engine.redact_secrets("Upload a .docx to T-5"), "Upload a .docx to T-5")


class FilePlatformIssueTest(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store._conn.executescript(store.SCHEMA)
        store._conn.execute("ALTER TABLE tickets ADD COLUMN kind TEXT NOT NULL DEFAULT 'task'")
        store._conn.execute("ALTER TABLE tickets ADD COLUMN platform_issue TEXT")
        self.own = store.ex("INSERT INTO floors (name, path, github) VALUES ('A-Team', '.', 'ameerkotta/a-team')")
        self.src = store.ex("INSERT INTO floors (name, path) VALUES ('platform', '.')")
        text = "Make the Nov GMV report with DB_PASSWORD=s3cret" + engine.ATTACH_MARK + "- C:/att/1/gmv.xlsx\n"
        self.tid = store.ex("INSERT INTO tickets (floor_id, text, status, platform_issue) VALUES (?, ?, 'failed', ?)",
                            (self.src, text, "PLATFORM: Write(~/Downloads) needs approval, token=abc123"))

    def tearDown(self):
        store._conn.close()
        store._conn = self._orig

    def test_creates_todo_task_on_self_workspace(self):
        own = store.one("SELECT * FROM floors WHERE id=?", (self.own,))
        with mock.patch.object(engine, "self_floor", return_value=own):
            new_id = engine.file_platform_issue(self.tid)
        t = store.one("SELECT * FROM tickets WHERE id=?", (new_id,))
        self.assertEqual((t["floor_id"], t["status"], t["kind"]), (self.own, "todo", "task"))
        self.assertIn("Write(~/Downloads) needs approval", t["text"])
        self.assertIn("platform", t["text"])
        self.assertIn(f"T-{self.tid}", t["text"])
        self.assertIn("Make the Nov GMV report", t["text"])
        self.assertNotIn("ATTACHMENTS", t["text"])
        self.assertNotIn("gmv.xlsx", t["text"])
        self.assertNotIn("s3cret", t["text"])
        self.assertNotIn("abc123", t["text"])

    def test_without_self_workspace_is_a_400(self):
        with mock.patch.object(engine, "self_floor", return_value=None):
            with self.assertRaises(ValueError):
                engine.file_platform_issue(self.tid)
        self.assertEqual(store.one("SELECT COUNT(*) n FROM tickets")["n"], 1)


if __name__ == "__main__":
    unittest.main()
