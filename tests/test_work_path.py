"""T-139: the owner's own working clone (work_path) falls behind every merge A Team makes in
floors/<name>. The card must warn when that clone is dirty or behind origin/main."""
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402
import store  # noqa: E402


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                   capture_output=True, text=True)


class WorkPathTest(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store.init()
        self.tmp = Path(tempfile.mkdtemp())
        origin, self.floor_clone, self.work = self.tmp / "origin.git", self.tmp / "floor", self.tmp / "work"
        git(self.tmp, "init", "--bare", "-b", "main", str(origin))
        git(self.tmp, "clone", str(origin), str(self.floor_clone))
        git(self.floor_clone, "checkout", "-b", "main")
        (self.floor_clone / "a.txt").write_text("1")
        git(self.floor_clone, "add", ".")
        git(self.floor_clone, "commit", "-m", "one")
        git(self.floor_clone, "push", "-u", "origin", "main")
        git(self.tmp, "clone", str(origin), str(self.work))
        self.fid = store.ex("INSERT INTO floors (name, path) VALUES ('platform', ?)", (str(self.floor_clone),))

    def tearDown(self):
        store._conn.close()
        store._conn = self._orig
        engine._work_status.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def floor(self):
        return store.one("SELECT * FROM floors WHERE id=?", (self.fid,))

    def test_migration_adds_work_path(self):
        cols = [r[1] for r in store._conn.execute("PRAGMA table_info(floors)")]
        self.assertIn("work_path", cols)

    def test_set_work_path_validates(self):
        with self.assertRaises(ValueError):
            engine.set_work_path(self.fid, str(self.tmp))              # not a git clone
        with self.assertRaises(ValueError):
            engine.set_work_path(self.fid, str(self.floor_clone))      # A Team's own clone
        engine.set_work_path(self.fid, f'"{self.work}"')
        self.assertEqual(self.floor()["work_path"], str(self.work))
        engine.set_work_path(self.fid, "")
        self.assertIsNone(self.floor()["work_path"])

    def test_in_sync_clone_has_no_warnings(self):
        engine.set_work_path(self.fid, str(self.work))
        res = engine.check_work_clone(self.floor())
        self.assertEqual((res["dirty"], res["behind"]), (0, 0))
        self.assertEqual(engine.work_clone_warnings(res), [])

    def test_warns_when_behind_after_a_merge_and_when_dirty(self):
        engine.set_work_path(self.fid, str(self.work))
        (self.floor_clone / "b.txt").write_text("2")            # A Team merges in its own clone ...
        git(self.floor_clone, "add", ".")
        git(self.floor_clone, "commit", "-m", "two")
        git(self.floor_clone, "push")
        (self.work / "a.txt").write_text("edited")               # ... while the owner has local edits
        res = engine.check_work_clone(self.floor())
        self.assertEqual((res["dirty"], res["behind"]), (1, 1))
        warnings = engine.work_clone_warnings(res)
        self.assertEqual(len(warnings), 2)
        self.assertIn("uncommitted", warnings[0])
        self.assertIn("behind", warnings[1])

    def test_no_work_path_means_no_status(self):
        self.assertIsNone(engine.work_clone_status(self.floor()))


if __name__ == "__main__":
    unittest.main()
