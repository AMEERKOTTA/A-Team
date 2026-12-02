import json
import socket
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402
import store  # noqa: E402


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class TaskKindTest(unittest.TestCase):
    REPO = r"C:\work\floors\platform"

    def test_machine_setup_bullets_are_manual(self):
        for text in [
            "Create a `.env` in the platform folder with DASHBOARD_PGUSER and DASHBOARD_PGPASSWORD",
            "Set up the .venv and pip install openpyxl psycopg",
            "Add PowerShell(python *) to .claude/settings.local.json so sessions can run python",
            "Grant write permissions to the Downloads folder",
            "Change A-Team settings so tasks can use --add-dir",
            r"Save the report to C:\Users\ameer\Downloads\gmv.xlsx",
            "Install PostgreSQL client tools on this machine",
        ]:
            self.assertEqual(engine.task_kind(text, self.REPO), "manual", text)

    def test_code_bullets_stay_tasks(self):
        for text in [
            "Add a GMV-by-channel query to dashboard/queries.py",
            "Document .env.example keys in README.md",
            r"Fix the import in C:\work\floors\platform\app\main.py",
        ]:
            self.assertEqual(engine.task_kind(text, self.REPO), "task", text)


class RedactTest(unittest.TestCase):
    def test_passwords_hidden(self):
        out = store.redact('DASHBOARD_PGPASSWORD=s3cret x PASSWORD: "two words" postgres://u:hunter2@h/db')
        for secret in ("s3cret", "two words", "hunter2"):
            self.assertNotIn(secret, out)
        self.assertIn("DASHBOARD_PGPASSWORD=***", out)


class ReportJobTest(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store._conn.executescript(store.SCHEMA)
        store._conn.execute("ALTER TABLE tickets ADD COLUMN kind TEXT NOT NULL DEFAULT 'task'")
        for col in ("session_id", "files", "result"):
            store._conn.execute(f"ALTER TABLE tickets ADD COLUMN {col} TEXT")
        store._conn.execute("ALTER TABLE floors ADD COLUMN report_cfg TEXT")
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)
        self.port = free_port()
        cfg = {"output_dir": str(self.out), "work_dir": self.tmp.name,
               "preflight": {"tcp": f"127.0.0.1:{self.port}", "message": engine.TUNNEL_MSG}}
        self.fid = store.ex("INSERT INTO floors (name, path, report_cfg) VALUES ('platform', ?, ?)",
                            (self.tmp.name, json.dumps(cfg)))
        tid = store.ex("INSERT INTO tickets (floor_id, text, kind, status) VALUES (?, 'Nov GMV', 'report', 'in_progress')",
                       (self.fid,))
        self.ticket = store.one("SELECT * FROM tickets WHERE id=?", (tid,))
        self.agent = {"id": 1, "name": "Dev 1", "role": "dev"}

    def tearDown(self):
        store._conn.close()
        store._conn = self._orig
        self.tmp.cleanup()

    def test_blocked_without_spending_tokens(self):
        with mock.patch.object(engine, "run_claude", side_effect=AssertionError("must not run")):
            engine.report_job(self.agent, self.ticket)
        t = store.one("SELECT * FROM tickets WHERE id=?", (self.ticket["id"],))
        self.assertEqual(t["status"], "blocked")
        self.assertEqual(t["feedback"], engine.TUNNEL_MSG)
        self.assertIsNone(store.one("SELECT 1 FROM runs"))

    def test_delivered_lists_files_and_redacts(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", self.port))
        srv.listen()
        self.addCleanup(srv.close)

        def fake_claude(ticket, agent, prompt, cwd, **kw):
            self.assertEqual(kw["role"], "report")
            self.assertIn(str(self.out), [str(d) for d in kw["add_dirs"]])
            (self.out / "gmv-2026-11.xlsx").write_bytes(b"x")
            return "Saved gmv-2026-11.xlsx. PASSWORD=hunter2"

        with mock.patch.object(engine, "run_claude", side_effect=fake_claude):
            engine.report_job(self.agent, self.ticket)
        t = store.one("SELECT * FROM tickets WHERE id=?", (self.ticket["id"],))
        self.assertEqual(t["status"], "delivered")
        self.assertEqual(json.loads(t["files"]), [str(self.out / "gmv-2026-11.xlsx")])
        self.assertIsNone(t["branch"])
        logs = " ".join(r["text"] for r in store.q("SELECT text FROM logs"))
        self.assertNotIn("hunter2", logs + t["result"])


if __name__ == "__main__":
    unittest.main()
