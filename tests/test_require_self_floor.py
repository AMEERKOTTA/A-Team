import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402


class RequireSelfFloorTest(unittest.TestCase):
    def test_raises_when_a_team_workspace_missing(self):
        with mock.patch.object(engine, "self_floor", return_value=None):
            with self.assertRaises(ValueError) as cm:
                engine.require_self_floor()
        self.assertEqual(str(cm.exception), "Add the A-Team repo as a workspace to file this.")

    def test_returns_a_team_workspace(self):
        own = {"id": 3, "name": "A-Team"}
        with mock.patch.object(engine, "self_floor", return_value=own):
            self.assertIs(engine.require_self_floor(), own)


if __name__ == "__main__":
    unittest.main()
