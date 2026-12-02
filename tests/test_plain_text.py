import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402


class PlainTextTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_utf8_round_trip(self):
        for ext in engine.PLAIN_TEXT_EXTS:
            p = self.dir / f"a{ext}"
            p.write_bytes("naïve, café\n".encode("utf-8"))
            self.assertEqual(engine.plain_text(p), "naïve, café\n")

    def test_bad_bytes_replaced(self):
        p = self.dir / "bad.csv"
        p.write_bytes(b"a,\xff\xfeb\r\n")
        self.assertEqual(engine.plain_text(p), "a,��b\r\n")   # newlines kept as-is


if __name__ == "__main__":
    unittest.main()
