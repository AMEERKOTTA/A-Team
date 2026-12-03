import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def docx(text):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml",
                   f"<w:document {W}><w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>")
    return buf.getvalue()


class CopyAttachmentsTest(unittest.TestCase):
    """T-113: a copied ticket gets its own copy of the files, sidecars included, and a note pointing at them."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        p = mock.patch.object(engine, "ATTACHMENTS", self.root)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self._tmp.cleanup)

    def test_copies_files_and_sidecars_with_new_paths(self):
        src = self.root / "5"
        src.mkdir()
        (src / "spec.docx").write_bytes(docx("Hello"))
        (src / "spec.docx.txt").write_text("Hello", encoding="utf-8")
        (src / "a.png").write_bytes(b"png")
        note = engine.copy_attachments(5, 12)
        new = self.root / "12"
        self.assertEqual(sorted(p.name for p in new.iterdir()), ["a.png", "spec.docx", "spec.docx.txt"])
        self.assertTrue(note.startswith(engine.ATTACH_MARK))
        for name in ("a.png", "spec.docx", "spec.docx.txt"):
            self.assertIn(str((new / name).resolve()), note)
        self.assertNotIn(str(src.resolve()), note)       # never points at the old ticket's files
        self.assertTrue((src / "spec.docx").exists())    # the source stays

    def test_missing_sidecar_is_made(self):
        src = self.root / "6"
        src.mkdir()
        (src / "old.docx").write_bytes(docx("Before sidecars"))
        note = engine.copy_attachments(6, 13)
        side = self.root / "13" / "old.docx.txt"
        self.assertIn("Before sidecars", side.read_text(encoding="utf-8"))
        self.assertIn(str(side.resolve()), note)

    def test_no_attachments(self):
        self.assertEqual(engine.copy_attachments(99, 100), "")
        self.assertFalse((self.root / "100").exists())


if __name__ == "__main__":
    unittest.main()
