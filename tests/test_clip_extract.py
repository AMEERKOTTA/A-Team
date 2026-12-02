import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402


class ClipExtractTest(unittest.TestCase):
    def test_limit_is_about_2mb(self):
        self.assertEqual(engine.MAX_EXTRACT_CHARS, 2 * 1024 * 1024)

    def test_short_text_unchanged(self):
        self.assertEqual(engine.clip_extract("hello"), "hello")
        self.assertIsNone(engine.clip_extract(None))

    def test_exact_limit_unchanged(self):
        text = "a" * engine.MAX_EXTRACT_CHARS
        self.assertEqual(engine.clip_extract(text), text)

    def test_long_text_cut(self):
        out = engine.clip_extract("a" * (engine.MAX_EXTRACT_CHARS + 500))
        self.assertTrue(out.startswith("a" * engine.MAX_EXTRACT_CHARS))
        self.assertTrue(out.endswith("…[truncated]"))
        self.assertLess(len(out), engine.MAX_EXTRACT_CHARS + 50)


if __name__ == "__main__":
    unittest.main()
