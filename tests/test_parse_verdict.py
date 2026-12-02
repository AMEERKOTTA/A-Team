import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from engine import parse_verdict  # noqa: E402


class ParseVerdictTest(unittest.TestCase):
    def test_json_approved(self):
        self.assertEqual(parse_verdict('{"verdict": "APPROVED", "issues": []}')[0], True)

    def test_json_rejected_with_issues_in_fence(self):
        approved, feedback = parse_verdict('```json\n{"verdict": "rejected", "issues": ["no tests", "typo"]}\n```')
        self.assertFalse(approved)
        self.assertEqual(feedback, "- no tests\n- typo")

    def test_fallback_first_line(self):
        self.assertEqual(parse_verdict("APPROVED\nlooks good"), (True, "APPROVED\nlooks good"))
        self.assertEqual(parse_verdict("REJECTED\nbroken {thing}")[0], False)

    def test_bad_verdict_value_falls_back(self):
        self.assertFalse(parse_verdict('{"verdict": "maybe"}')[0])


if __name__ == "__main__":
    unittest.main()
