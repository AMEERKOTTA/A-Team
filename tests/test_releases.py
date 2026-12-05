"""Releases: several tickets that ship together. They run one after another on one shared branch,
each is reviewed on its own, and the whole release is merged and deployed ONCE (P1-P5 brand page:
five tickets should not mean five merges and five deploys)."""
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

DEV = {"id": 1, "name": "Dev 1", "role": "dev"}
REV = {"id": 2, "name": "Reviewer 1", "role": "reviewer"}
APPROVED = '{"verdict": "APPROVED", "issues": []}'


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


class Base(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store.init()

    def tearDown(self):
        store._conn.close()
        store._conn = self._orig

    def floor(self, **kw):
        cols = {"name": "site", "path": ".", "main_branch": "main", "deploy_mode": "none", **kw}
        fid = store.ex(f"INSERT INTO floors ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                       tuple(cols.values()))
        return store.one("SELECT * FROM floors WHERE id=?", (fid,))

    def get(self, tid):
        return store.one("SELECT * FROM tickets WHERE id=?", (tid,))


class ClaimOrderTest(Base):
    def test_release_tickets_run_one_after_another_and_others_are_not_blocked(self):
        fid = self.floor()["id"]
        bid = store.open_release(fid)
        p1, p2 = store.add_tasks(fid, ["P1", "P2"], batch_id=bid)
        solo = store.add_tasks(fid, ["unrelated"])[0]
        self.assertEqual(self.get(p2)["branch"], "agent/release-%d" % bid)
        self.assertEqual(store.claim(fid, "todo", "in_progress", 1)["id"], p1)
        self.assertEqual(store.claim(fid, "todo", "in_progress", 2)["id"], solo)   # P2 waits, others don't
        self.assertIsNone(store.claim(fid, "todo", "in_progress", 3))
        store.update_ticket(p1, status="batched")
        self.assertEqual(store.claim(fid, "todo", "in_progress", 3)["id"], p2)

    def test_open_release_is_reused_until_released(self):
        fid = self.floor()["id"]
        bid = store.open_release(fid)
        self.assertEqual(store.open_release(fid), bid)
        store.ex("UPDATE batches SET status='released' WHERE id=?", (bid,))
        self.assertNotEqual(store.open_release(fid), bid)

    def test_restart_puts_a_half_done_release_back(self):
        fid = self.floor()["id"]
        bid = store.open_release(fid)
        t = store.add_tasks(fid, ["P1"], batch_id=bid)[0]
        store.update_ticket(t, status="deploying")
        store.ex("UPDATE batches SET status='releasing' WHERE id=?", (bid,))
        store.init()
        self.assertEqual(self.get(t)["status"], "batched")
        self.assertEqual(store.one("SELECT status FROM batches WHERE id=?", (bid,))["status"], "open")

    def test_manual_tasks_from_a_plan_stay_out_of_the_release(self):
        fid = self.floor()["id"]
        bid = store.open_release(fid)
        task, manual = store.add_tasks(fid, ["code", "install x"], ["task", "manual"], batch_id=bid)
        self.assertEqual(self.get(task)["batch_id"], bid)
        self.assertIsNone(self.get(manual)["batch_id"])

    def test_not_ready_until_every_task_is_approved(self):
        fid = self.floor()["id"]
        bid = store.open_release(fid)
        a, b = store.add_tasks(fid, ["P1", "P2"], batch_id=bid)
        store.update_ticket(a, status="batched")
        self.assertEqual(engine.release_info(bid), {"total": 2, "approved": 1, "ready": False})
        with self.assertRaises(engine.StepError):
            engine.release(bid)
        store.update_ticket(b, status="batched")
        self.assertTrue(engine.release_info(bid)["ready"])


class EndToEndTest(Base):
    """A real local repo: two release tickets, one merge into main."""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.repo = root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "user.name", "t")
        (self.repo / "README.md").write_text("hi\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "init")
        self._wt = mock.patch.object(engine, "WORKTREES", root / "wt")
        self._wt.start()
        self.prompts = []

    def tearDown(self):
        self._wt.stop()
        subprocess.run(["git", "worktree", "prune"], cwd=self.repo, capture_output=True)
        self._tmp.cleanup()
        super().tearDown()

    def fake_dev(self, name):
        def run(ticket, agent, prompt, cwd, **kw):
            self.prompts.append(prompt)
            (Path(cwd) / name).write_text(f"{ticket['id']}\n")
            # P2 must see P1's work already on the branch
            return "done"
        return run

    def work(self, fid, name):
        t = store.claim(fid, "todo", "in_progress", DEV["id"])
        with mock.patch.object(engine, "run_claude", side_effect=self.fake_dev(name)):
            engine.dev_job(DEV, t)
        self.assertEqual(self.get(t["id"])["status"], "review", self.get(t["id"]))
        r = store.claim(fid, "review", "reviewing", REV["id"])
        with mock.patch.object(engine, "run_claude", return_value=APPROVED) as rc:
            engine.review_job(REV, r)
        return t["id"], rc.call_args[0][2]   # the reviewer's prompt

    def test_two_tickets_one_merge(self):
        fid = self.floor(path=str(self.repo))["id"]
        bid = store.open_release(fid)
        p1, p2 = store.add_tasks(fid, ["P1: hero", "P2: menu"], batch_id=bid)

        _, review1 = self.work(fid, "hero.html")
        self.assertEqual(self.get(p1)["status"], "batched")
        self.assertIsNone(self.get(p1)["pr_url"])
        self.assertFalse(engine.release_info(bid)["ready"])

        _, review2 = self.work(fid, "menu.html")
        self.assertIn("T-%d: P1: hero" % p1, self.prompts[1])     # P2's dev knows P1 is on the branch
        self.assertIn("menu.html", review2)
        self.assertNotIn("hero.html", review2)                    # each review sees only its own diff
        self.assertTrue(engine.release_info(bid)["ready"])
        self.assertEqual(git(self.repo, "log", "--oneline", "main").count("\n"), 0)   # nothing merged yet

        engine.release(bid)
        self.assertEqual([self.get(i)["status"] for i in (p1, p2)], ["done", "done"])
        self.assertEqual(store.one("SELECT status FROM batches WHERE id=?", (bid,))["status"], "released")
        files = git(self.repo, "ls-files").splitlines()
        self.assertIn("hero.html", files)
        self.assertIn("menu.html", files)
        merges = git(self.repo, "log", "--merges", "--oneline", "main").splitlines()
        self.assertEqual(len(merges), 1)                          # ONE merge for the whole release
        self.assertIn("Release R-%d" % bid, merges[0])

    def test_manual_floor_gets_one_hand_deploy_plan(self):
        fid = self.floor(path=str(self.repo), deploy_mode="manual", reserved="[]")["id"]
        bid = store.open_release(fid)
        p1, p2 = store.add_tasks(fid, ["P1", "P2"], batch_id=bid)
        self.work(fid, "a.html")
        self.work(fid, "b.html")
        self.assertEqual(engine.release(bid), ["a.html", "b.html"])
        for tid in (p1, p2):
            t = self.get(tid)
            self.assertEqual(t["status"], "awaiting_hand_deploy")
            self.assertEqual(json.loads(t["deploy_plan"])["batch"], [p1, p2])
        self.assertEqual(engine.mark_shipped(p2), [p1, p2])       # one "Mark shipped" ships the release
        self.assertEqual(self.get(p1)["status"], "done")

    def test_only_the_newest_ticket_can_be_taken_off_the_branch(self):
        fid = self.floor(path=str(self.repo))["id"]
        bid = store.open_release(fid)
        p1, p2 = store.add_tasks(fid, ["P1", "P2"], batch_id=bid)
        self.work(fid, "a.html")
        self.work(fid, "b.html")
        store.update_ticket(p1, status="failed")
        store.update_ticket(p2, status="failed")
        with self.assertRaises(engine.StepError):
            engine.drop_release_ticket(p1)
        engine.drop_release_ticket(p2)
        wt = engine.worktree_path(self.get(p1))
        self.assertTrue((wt / "a.html").exists())
        self.assertFalse((wt / "b.html").exists())


if __name__ == "__main__":
    unittest.main()
