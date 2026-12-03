import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402
import store  # noqa: E402
from engine import reserved_paths  # noqa: E402


def added(path):
    return (f"diff --git a/{path} b/{path}\nnew file mode 100644\nindex 0000000..e69de29\n"
            f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+x = 1\n")


def modified(path):
    return (f"diff --git a/{path} b/{path}\nindex 1111111..2222222 100644\n"
            f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-x = 1\n+x = 2\n")


def deleted(path):
    return (f"diff --git a/{path} b/{path}\ndeleted file mode 100644\nindex 1111111..0000000\n"
            f"--- a/{path}\n+++ /dev/null\n@@ -1 +0,0 @@\n-x = 1\n")


class ReservedPathsTest(unittest.TestCase):
    def test_added_under_floors_rejected(self):
        self.assertEqual(reserved_paths(added("floors/reports/_db.py")), ["floors/reports/_db.py"])

    def test_other_reserved_names(self):
        diff = added("worktrees/x.py") + added("attachments/a.png") + added("team.db") + added("data/team.db-wal")
        self.assertEqual(reserved_paths(diff),
                         ["worktrees/x.py", "attachments/a.png", "team.db", "data/team.db-wal"])

    def test_only_first_segment_counts(self):
        self.assertEqual(reserved_paths(added("app/floors_report.py") + added("docs/floors.md")
                                        + added("app/floors/x.py")), [])

    def test_nothing_reserved_passes(self):
        self.assertEqual(reserved_paths(modified("engine.py") + added("tests/test_x.py")), [])
        self.assertEqual(reserved_paths(""), [])

    def test_modifying_existing_reserved_file_rejected(self):
        self.assertEqual(reserved_paths(modified("floors/reports/_db.py")), ["floors/reports/_db.py"])

    def test_deleting_reserved_file_allowed(self):
        self.assertEqual(reserved_paths(deleted("floors/reports/_db.py")), [])


class ReservedPathsJobsTest(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store._conn.executescript(store.SCHEMA)
        store._conn.execute("ALTER TABLE tickets ADD COLUMN kind TEXT NOT NULL DEFAULT 'task'")
        store._conn.execute("ALTER TABLE tickets ADD COLUMN session_id TEXT")
        self.fid = store.ex("INSERT INTO floors (name, path) VALUES ('f', '.')")
        self.tid = store.ex("INSERT INTO tickets (floor_id, text, attempts) VALUES (?, 'add a report', 1)",
                            (self.fid,))

    def tearDown(self):
        store._conn.close()
        store._conn = self._orig

    def ticket(self):
        return store.one("SELECT * FROM tickets WHERE id=?", (self.tid,))

    def patches(self):
        return (mock.patch.object(engine, "ensure_worktree", return_value=Path(".")),
                mock.patch.object(engine, "rebase_on_main", return_value=None),
                mock.patch.object(engine, "sh", return_value=added("floors/reports/_db.py")),
                mock.patch.object(engine, "run_test_suite", return_value=(True, "PASSED")),
                mock.patch.object(engine, "run_claude",
                                  return_value='{"verdict": "APPROVED", "issues": []}'))

    def test_review_sends_back_even_if_reviewer_approves(self):
        store.ex("UPDATE tickets SET status='reviewing' WHERE id=?", (self.tid,))
        p = self.patches()
        with p[0], p[1], p[2], p[3], p[4]:
            engine.review_job({"id": 2, "name": "Reviewer", "role": "reviewer"}, self.ticket())
        t = self.ticket()
        self.assertEqual(t["status"], "todo")
        self.assertIn("floors/reports/_db.py", t["feedback"])
        self.assertIn("NEEDS:", t["feedback"])

    def test_deploy_refuses_to_merge(self):
        store.ex("UPDATE tickets SET status='awaiting_deploy' WHERE id=?", (self.tid,))
        p = self.patches()
        with p[0], p[1], p[2] as sh, p[3], p[4], \
                mock.patch.object(engine, "remove_worktree", side_effect=AssertionError("must not merge")):
            engine.deploy(self.tid)
        self.assertEqual(self.ticket()["status"], "todo")
        self.assertFalse(any(c.args[0][:2] in (["gh", "pr"], ["git", "merge"]) for c in sh.call_args_list))


if __name__ == "__main__":
    unittest.main()
