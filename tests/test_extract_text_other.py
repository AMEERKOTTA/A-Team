import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402


class ExtractTextOtherTypesTest(unittest.TestCase):
    """Everything that isn't plain text / .docx / .pptx / .xlsx (PDFs, images, etc.) gives None."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_other_types_return_none(self):
        for name, data in [("spec.pdf", b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"),
                           ("shot.png", b"\x89PNG\r\n\x1a\n"),
                           ("photo.JPG", b"\xff\xd8\xff\xe0"),
                           ("bundle.zip", b"PK\x05\x06" + b"\0" * 18),
                           ("old.doc", b"\xd0\xcf\x11\xe0"),
                           ("README", b"no extension")]:
            p = self.dir / name
            p.write_bytes(data)
            with self.subTest(name=name):
                self.assertIsNone(engine.extract_text(p))

    def test_missing_file_of_other_type_returns_none(self):
        self.assertIsNone(engine.extract_text(self.dir / "gone.pdf"))

    def test_supported_type_missing_or_failing_returns_none(self):
        def boom(path):
            raise OSError("unreadable")
        engine.TEXT_EXTRACTORS[".t97"] = boom
        self.addCleanup(engine.TEXT_EXTRACTORS.pop, ".t97")
        self.assertIsNone(engine.extract_text(self.dir / "gone.t97"))
        p = self.dir / "bad.t97"
        p.write_bytes(b"x")
        self.assertIsNone(engine.extract_text(p))

    def test_supported_type_is_dispatched(self):
        engine.TEXT_EXTRACTORS[".t97"] = lambda path: "ok"
        self.addCleanup(engine.TEXT_EXTRACTORS.pop, ".t97")
        p = self.dir / "a.T97"
        p.write_bytes(b"x")
        self.assertEqual(engine.extract_text(p), "ok")


if __name__ == "__main__":
    unittest.main()
