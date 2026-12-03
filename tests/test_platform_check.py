import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402
import server  # noqa: E402


class LooksLikePlatformTest(unittest.TestCase):
    def test_platform_requests_match(self):
        for text in ("the agents can't read docx", "The A-Team board is slow", "a team bug",
                     "the deploy button does nothing", "R&D tab is empty", "add a Usage page chart",
                     "new ticket hangs", "heartbeat stopped", "attachment missing", "switch workspace"):
            self.assertTrue(engine.looks_like_platform(text), text)

    def test_project_requests_dont_match(self):
        for text in ("add a Talabat column to the daily sales report", "fix the login form",
                     "management summary", "reagent stock list", "", None):
            self.assertFalse(engine.looks_like_platform(text), text)


class PlatformCheckTest(unittest.TestCase):
    def setUp(self):
        server._cache.pop("self_floor", None)
        p = mock.patch.object(engine, "self_floor", return_value={"id": 3, "name": "A-Team"})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(server._cache.pop, "self_floor", None)

    def test_other_workspace_flags_platform_text(self):
        self.assertEqual(server.platform_check("the agents can't read docx", 1),
                         {"platform": True, "self_floor_id": 3, "self_floor_name": "A-Team"})

    def test_project_text_not_flagged(self):
        self.assertFalse(server.platform_check("add a Talabat column to the daily sales report", 1)["platform"])

    def test_false_on_self_workspace(self):
        self.assertFalse(server.platform_check("the agents can't read docx", 3)["platform"])
        self.assertFalse(server.platform_check("the agents can't read docx", "3")["platform"])

    def test_route(self):
        out = server.Handler.route(None, ["api", "platform_check"], {"text": "heartbeat stuck", "floor_id": 1})
        self.assertTrue(out["platform"])

    def test_no_self_workspace(self):
        server._cache.pop("self_floor", None)
        with mock.patch.object(engine, "self_floor", return_value=None):
            self.assertEqual(server.platform_check("the agents can't read docx", 1),
                             {"platform": False, "self_floor_id": None, "self_floor_name": None})


if __name__ == "__main__":
    unittest.main()
