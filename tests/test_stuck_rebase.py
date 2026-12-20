"""A rebase left half done must not block every later rebase (T-178 on platform).

T-178's `git rebase --continue` did its work and then failed while git's automatic
housekeeping tried to delete an old .git/worktrees folder that OneDrive had locked. The
worktree was left mid-rebase, and every Retry failed at once with "already a rebase-merge
directory". Rebases now run without housekeeping, and a stuck one is cleared first.
"""
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


class StuckRebaseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.wt = Path(self.tmp.name)
        git(self.wt, "init", "-q", "-b", "main")
        git(self.wt, "config", "user.email", "t@t")
        git(self.wt, "config", "user.name", "t")
        (self.wt / "f.txt").write_text("base\n")
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-qm", "base")
        git(self.wt, "checkout", "-qb", "agent/t-1")
        (self.wt / "f.txt").write_text("ticket\n")
        git(self.wt, "commit", "-qam", "ticket")
        git(self.wt, "checkout", "-q", "main")
        (self.wt / "f.txt").write_text("main moved\n")
        git(self.wt, "commit", "-qam", "main moved")
        git(self.wt, "checkout", "-q", "agent/t-1")

    def tearDown(self):
        self.tmp.cleanup()

    def rebasing(self):
        gd = engine._git_dir(self.wt)
        return (gd / "rebase-merge").exists() or (gd / "rebase-apply").exists()

    def test_a_conflict_left_mid_rebase_is_cleared_and_the_next_rebase_runs(self):
        self.assertNotEqual(engine.git_rebase(self.wt, "main").returncode, 0)   # stops on the conflict
        self.assertTrue(self.rebasing())
        self.assertNotEqual(engine.git_rebase(self.wt, "main").returncode, 0)   # what every Retry hit

        self.assertTrue(engine.clear_stuck_rebase(self.wt))
        self.assertFalse(self.rebasing())
        self.assertEqual(git(self.wt, "rev-parse", "--abbrev-ref", "HEAD"), "agent/t-1")
        self.assertEqual((self.wt / "f.txt").read_text(), "ticket\n")           # the ticket's work is kept
        # and a new rebase gets as far as the real conflict again, instead of failing at once
        p = engine.git_rebase(self.wt, "main")
        self.assertNotIn("already a rebase-merge directory", p.stdout + p.stderr)

    def test_a_read_only_leftover_state_folder_is_removed(self):
        """What OneDrive left behind: an empty rebase-merge folder git itself could not delete."""
        state = engine._git_dir(self.wt) / "rebase-merge"
        state.mkdir()
        os.chmod(state, stat.S_IREAD | stat.S_IEXEC)
        self.assertTrue(engine.clear_stuck_rebase(self.wt))
        self.assertFalse(state.exists())

    def test_nothing_to_clear_is_a_no_op(self):
        self.assertFalse(engine.clear_stuck_rebase(self.wt))

    def test_rebases_run_without_git_housekeeping(self):
        self.assertIn("gc.auto=0", engine.GIT_NO_HOUSEKEEPING)
        self.assertIn("maintenance.auto=false", engine.GIT_NO_HOUSEKEEPING)
        src = Path(engine.__file__).read_text(encoding="utf-8")
        self.assertNotIn('["git", "rebase"', src)            # every rebase goes through git_rebase()
        self.assertIn("if clear_stuck_rebase(wt):", src)      # and rebase_on_main clears a stuck one first


class CommitsAheadTest(unittest.TestCase):
    """After Retry (attempts back to 0) a branch that already carries the ticket's commit must not
    fail with "The agent made no changes" - T-178 was rebased by hand and needed nothing more."""

    def test_counts_the_branch_commits_main_does_not_have(self):
        with tempfile.TemporaryDirectory() as tmp:
            wt = Path(tmp)
            git(wt, "init", "-q", "-b", "main")
            git(wt, "config", "user.email", "t@t")
            git(wt, "config", "user.name", "t")
            (wt / "f.txt").write_text("base\n")
            git(wt, "add", "-A")
            git(wt, "commit", "-qm", "base")
            git(wt, "checkout", "-qb", "agent/t-1")
            floor = {"main_branch": "main", "github": None}
            self.assertEqual(engine.commits_ahead(floor, wt), 0)      # nothing done: still fails
            (wt / "f.txt").write_text("ticket\n")
            git(wt, "commit", "-qam", "ticket")
            self.assertEqual(engine.commits_ahead(floor, wt), 1)      # the work is on the branch

    def test_the_no_changes_check_looks_at_the_branch(self):
        src = Path(engine.__file__).read_text(encoding="utf-8")
        self.assertIn('if not changed and ticket["attempts"] == 0 and not commits_ahead(floor, wt):', src)


if __name__ == "__main__":
    unittest.main()
