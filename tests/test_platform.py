import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402
import store  # noqa: E402


class ParsePlatformTest(unittest.TestCase):
    def test_no_line(self):
        self.assertEqual(engine.parse_platform("Changed engine.py and added a test."), "")
        self.assertEqual(engine.parse_platform(""), "")
        self.assertEqual(engine.parse_platform(None), "")

    def test_one_line(self):
        self.assertEqual(engine.parse_platform("PLATFORM: Bash(npm test) was denied"),
                         "Bash(npm test) was denied")

    def test_several_lines_deduplicated(self):
        text = ("PLATFORM: git push was denied\n"
                "  **PLATFORM:** no python on PATH\n"
                "PLATFORM: git push was denied\n")
        self.assertEqual(engine.parse_platform(text), "git push was denied\nno python on PATH")

    def test_mixed_with_other_text(self):
        text = ("Added the migration and a test.\n"
                "The PLATFORM: word mid-line doesn't count.\n"
                "PLATFORM: **WebFetch** was denied\n"
                "All tests pass.")
        self.assertEqual(engine.parse_platform(text), "WebFetch was denied")

    def test_reviewer_json_platform_key(self):
        verdict = '{"verdict": "APPROVED", "issues": [], "platform": ["Read was denied"]}'
        self.assertEqual(engine.parse_verdict(verdict), (True, verdict))
        self.assertEqual(engine.parse_platform(engine.verdict_platform_lines(verdict)), "Read was denied")
        self.assertEqual(engine.verdict_platform_lines('{"verdict": "APPROVED"}'), "")
        self.assertEqual(engine.verdict_platform_lines("APPROVED"), "")


class PlatformNoteTest(unittest.TestCase):
    def test_note_on_other_workspaces(self):
        with mock.patch.object(engine, "is_self_floor", return_value=False):
            self.assertEqual(engine.platform_note({"github": "someone/project"}), engine.PLATFORM_NOTE)
        self.assertIn("PLATFORM:", engine.PLATFORM_NOTE)

    def test_no_note_on_self_workspace(self):
        with mock.patch.object(engine, "is_self_floor", return_value=True):
            self.assertEqual(engine.platform_note({"github": "AMEERKOTTA/A-Team"}), "")


class SavePlatformTest(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store.init()

    def tearDown(self):
        store._conn.close()
        store._conn = self._orig

    def test_column_exists_and_is_saved(self):
        cols = [r[1] for r in store._conn.execute("PRAGMA table_info(tickets)")]
        self.assertIn("platform_issue", cols)
        store.init()   # running the migration twice is harmless
        floor = store.q("SELECT id FROM floors")[0]["id"]
        tid = store.add_tasks(floor, ["do something"], ["task"])[0]
        engine.save_platform({"id": tid}, "Done.")
        self.assertIsNone(store.one("SELECT platform_issue FROM tickets WHERE id=?", (tid,))["platform_issue"])
        engine.save_platform({"id": tid}, "Done.\nPLATFORM: gh not signed in")
        self.assertEqual(store.one("SELECT platform_issue FROM tickets WHERE id=?", (tid,))["platform_issue"],
                         "gh not signed in")


if __name__ == "__main__":
    unittest.main()
