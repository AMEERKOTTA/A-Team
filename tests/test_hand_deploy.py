"""Hand deploy: on a 'manual' floor A Team merges and stops; nothing is shipped until the owner says so."""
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

STEPS = [{"name": "pull", "cmd": "git -C {work_path} pull --ff-only"},
         {"name": "migrate", "when": "sql/", "cmd": "migrate {sha}"},
         {"name": "deploy", "cmd": "deploy {branch}"}]


class Base(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store.init()   # the real migrations

    def tearDown(self):
        store._conn.close()
        store._conn = self._orig

    def floor(self, **kw):
        cols = {"name": "platform", "path": ".", "main_branch": "main", **kw}
        fid = store.ex(f"INSERT INTO floors ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                       tuple(cols.values()))
        return store.one("SELECT * FROM floors WHERE id=?", (fid,))

    def ticket(self, fid, text="do a thing", status="awaiting_deploy", **kw):
        cols = {"floor_id": fid, "text": text, "status": status, "branch": "agent/t-x", **kw}
        tid = store.ex(f"INSERT INTO tickets ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                       tuple(cols.values()))
        return store.one("SELECT * FROM tickets WHERE id=?", (tid,))

    def get(self, tid):
        return store.one("SELECT * FROM tickets WHERE id=?", (tid,))


class MigrationTest(Base):
    def test_new_floor_defaults_to_manual_and_deploy_cmd_means_command(self):
        self.assertEqual(engine.deploy_mode(self.floor(name="a")), "manual")
        self.assertEqual(engine.deploy_mode(self.floor(name="b", deploy_cmd="npm run deploy", deploy_mode="command")),
                         "command")
        self.assertEqual(engine.deploy_mode({"deploy_cmd": "x"}), "command")   # row from before the migration

    def test_restart_leaves_hand_deploy_alone(self):
        f = self.floor()
        hand = self.ticket(f["id"], status="awaiting_hand_deploy")
        mid = self.ticket(f["id"], status="deploying")
        store.init()
        self.assertEqual(self.get(hand["id"])["status"], "awaiting_hand_deploy")
        self.assertEqual(self.get(mid["id"])["status"], "awaiting_deploy")


class StepsTest(unittest.TestCase):
    floor = {"deploy_steps": json.dumps(STEPS), "work_path": r"C:\dev\platform", "main_branch": "main",
             "github": "IOKitchens/platform"}

    def test_migrate_only_when_sql_changed(self):
        names = [s["name"] for s in engine.deploy_steps(self.floor, ["app/web/index.html"])]
        self.assertEqual(names, ["pull", "deploy"])
        steps = engine.deploy_steps(self.floor, ["app/main.py", "sql/036_order_customer.sql"], "abcdef1234567890")
        self.assertEqual([s["name"] for s in steps], ["pull", "migrate", "deploy"])   # migrate in the middle
        self.assertEqual(steps[0]["cmd"], r"git -C C:\dev\platform pull --ff-only")
        self.assertEqual(steps[1]["cmd"], "migrate abcdef123456")
        self.assertEqual(steps[2]["cmd"], "deploy main")

    def test_no_steps_but_a_work_clone_still_pulls(self):
        steps = engine.deploy_steps({"work_path": r"C:\my code\x", "main_branch": "main"}, ["a.py"])
        self.assertEqual(steps, [{"name": "pull", "cmd": r'git -C "C:\my code\x" pull --ff-only'}])
        self.assertEqual(engine.deploy_steps({"main_branch": "main"}, ["a.py"]), [])

    def test_bad_steps_are_refused(self):
        self.assertIsNone(engine.parse_deploy_steps(""))
        for bad in ("{", '{"cmd": "x"}', '[{"name": "no cmd"}]'):
            with self.assertRaises(ValueError):
                engine.parse_deploy_steps(bad)

    def test_changed_dirs(self):
        self.assertEqual(engine.changed_dirs(["app/web/index.html", "sql/1.sql", "README.md", "app/x.py"]),
                         ["/", "app/", "sql/"])


class ReservedTest(Base):
    DIFF = ("diff --git a/sql/037_x.sql b/sql/037_x.sql\nnew file mode 100644\n"
            "diff --git a/app/main.py b/app/main.py\n"
            "diff --git a/.env.example b/.env.example\n")

    def test_manual_floor_reserves_sql_ops_env(self):
        f = self.floor()
        self.assertEqual(engine.floor_reserved(f), ["sql/", "ops/", ".env"])
        self.assertEqual(engine.floor_reserved_paths(self.DIFF, f, "fix the report"), ["sql/037_x.sql", ".env.example"])

    def test_ticket_that_names_the_path_may_change_it(self):
        f = self.floor()
        self.assertEqual(engine.floor_reserved_paths(self.DIFF, f, "add a migration in sql/ for x"), [".env.example"])

    def test_opt_out_and_other_modes(self):
        self.assertEqual(engine.floor_reserved(self.floor(name="a", reserved="[]")), [])
        self.assertEqual(engine.floor_reserved(self.floor(name="b", deploy_mode="none")), [])

    def test_send_back(self):
        f = self.floor()
        t = self.ticket(f["id"], status="reviewing", attempts=1)
        self.assertTrue(engine.send_back_reserved(t, self.DIFF, floor=f))
        t = self.get(t["id"])
        self.assertEqual(t["status"], "todo")
        self.assertIn("sql/037_x.sql", t["feedback"])
        self.assertFalse(engine.send_back_reserved(t, "diff --git a/app/x.py b/app/x.py\n", floor=f))

    def test_dev_prompt_note(self):
        self.assertIn("sql/", engine.reserved_note(self.floor()))
        self.assertNotIn("sql/", engine.reserved_note(self.floor(name="z"), "write sql/038 please"))
        self.assertEqual(engine.reserved_note(self.floor(name="y", deploy_mode="none")), "")


class DeployTest(Base):
    def run_deploy(self, f, tickets, files_by_ticket):
        def fake_sh(args, cwd, *a, **kw):
            return "f" * 40 if args[:2] == ["git", "rev-parse"] else ""
        with mock.patch.object(engine, "ensure_worktree", return_value=Path(".")), \
                mock.patch.object(engine, "rebase_on_main", return_value=None), \
                mock.patch.object(engine, "remove_worktree"), \
                mock.patch.object(engine, "work_clone_warnings", return_value=["behind"]), \
                mock.patch.object(engine, "run_test_suite", return_value=(True, "PASSED")), \
                mock.patch.object(engine, "is_self_floor", return_value=False), \
                mock.patch.object(engine, "sh", side_effect=fake_sh), \
                mock.patch.object(engine, "changed_files",
                                  side_effect=lambda wt, fl: files_by_ticket.pop(0)):
            if len(tickets) == 1:
                engine.deploy(tickets[0]["id"])
            else:
                engine.deploy_all([t["id"] for t in tickets])

    def test_manual_floor_merges_but_does_not_ship(self):
        f = self.floor(deploy_steps=json.dumps(STEPS), work_path=r"C:\dev\platform")
        t = self.ticket(f["id"])
        self.run_deploy(f, [t], [["app/web/index.html"]])
        t = self.get(t["id"])
        self.assertEqual(t["status"], "awaiting_hand_deploy")
        self.assertIsNone(t["shipped_at"])
        plan = json.loads(t["deploy_plan"])
        self.assertEqual([s["name"] for s in plan["steps"]], ["pull", "deploy"])
        self.assertEqual(plan["dirs"], ["app/"])
        self.assertEqual(plan["warnings"], ["behind"])

    def test_none_floor_is_done_at_merge(self):
        f = self.floor(deploy_mode="none")
        t = self.ticket(f["id"])
        self.run_deploy(f, [t], [["a.py"]])
        t = self.get(t["id"])
        self.assertEqual(t["status"], "done")
        self.assertIsNotNone(t["shipped_at"])

    def test_merge_all_gives_one_combined_list(self):
        f = self.floor(deploy_steps=json.dumps(STEPS), work_path=r"C:\dev\platform")
        a, b = self.ticket(f["id"]), self.ticket(f["id"])
        self.run_deploy(f, [a, b], [["app/x.py"], ["sql/037_x.sql"]])
        pa, pb = (json.loads(self.get(t["id"])["deploy_plan"]) for t in (a, b))
        self.assertEqual(pa, pb)
        self.assertEqual(pa["batch"], [a["id"], b["id"]])
        self.assertEqual([s["name"] for s in pa["steps"]], ["pull", "migrate", "deploy"])   # once each

    def test_mark_shipped_ships_the_batch(self):
        f = self.floor()
        a = self.ticket(f["id"], status="awaiting_hand_deploy")
        b = self.ticket(f["id"], status="awaiting_hand_deploy")
        plan = json.dumps({"steps": [], "batch": [a["id"], b["id"]]})
        for t in (a, b):
            store.ex("UPDATE tickets SET deploy_plan=? WHERE id=?", (plan, t["id"]))
        engine.mark_shipped(a["id"], False, "deploy.sh rolled back")
        self.assertEqual(self.get(a["id"])["status"], "awaiting_hand_deploy")
        self.assertIn("rolled back", self.get(b["id"])["feedback"])
        self.assertEqual(engine.mark_shipped(b["id"]), [a["id"], b["id"]])
        for t in (a, b):
            self.assertEqual(self.get(t["id"])["status"], "done")
            self.assertIsNotNone(self.get(t["id"])["shipped_at"])
        with self.assertRaises(engine.StepError):   # only from awaiting_hand_deploy
            engine.mark_shipped(a["id"])


class CoverageTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        (self.repo / "app" / "web").mkdir(parents=True)
        (self.repo / "tests").mkdir()
        (self.repo / "app" / "dsr.py").write_text("x = 1\n")
        (self.repo / "app" / "web" / "index.html").write_text("<html>")
        (self.repo / "tests" / "test_dsr_excel.py").write_text("from app import dsr\n# builds an index of rows\n")
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        subprocess.run(["git", "add", "-A"], cwd=self.repo, check=True)

    def tearDown(self):
        self._tmp.cleanup()

    def test_html_change_is_not_covered_by_python_tests(self):
        # T-134: only app/web/index.html changed; "tests passed" was true and said nothing
        self.assertEqual(engine.test_coverage(self.repo, ["app/web/index.html"]), (0, 1))

    def test_imported_module_is_covered_and_docs_dont_count(self):
        self.assertEqual(engine.test_coverage(self.repo, ["app/dsr.py", "README.md"]), (1, 1))
        self.assertEqual(engine.test_coverage(self.repo, ["tests/test_dsr_excel.py"]), (1, 1))

    def test_saved_result(self):
        t = {"id": 1}
        with mock.patch.object(engine, "test_runner", return_value="pytest"), \
                mock.patch.object(engine, "update_ticket") as up:
            engine.save_test_result(t, self.repo, True, "PASSED", ["app/web/index.html"])
            up.assert_called_with(1, tests="uncovered", tests_note="pytest · 0 of 1 changed file covered")
            engine.save_test_result(t, self.repo, True, "PASSED", ["app/dsr.py", "app/web/index.html"])
            up.assert_called_with(1, tests="passed", tests_note="pytest · 1 of 2 changed files covered")
            engine.save_test_result(t, self.repo, False, "FAILED", ["app/dsr.py"])
            up.assert_called_with(1, tests="failed", tests_note="pytest · 1 of 1 changed file covered")


if __name__ == "__main__":
    unittest.main()
