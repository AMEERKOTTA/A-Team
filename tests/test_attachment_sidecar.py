import base64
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


def b64zip(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, data in files.items():
            z.writestr(n, data)
    return base64.b64encode(buf.getvalue()).decode()


class AttachmentSidecarTest(unittest.TestCase):
    """T-99: an uploaded .docx must come with a readable .txt, or agents can't read it at all."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        p = mock.patch.object(engine, "ATTACHMENTS", Path(self._tmp.name))
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self._tmp.cleanup)

    def test_docx_upload_gets_txt_sidecar(self):
        doc = b64zip({"word/document.xml":
                      f"<w:document {W}><w:body><w:p><w:r><w:t>Finding 1: weak TLS</w:t></w:r></w:p>"
                      "</w:body></w:document>"})
        note = engine.save_attachments(7, [{"name": "Security Assessment.docx", "data": doc}])
        side = Path(self._tmp.name) / "7" / "Security Assessment.docx.txt"
        self.assertTrue(side.exists())
        self.assertIn("Finding 1: weak TLS", side.read_text(encoding="utf-8"))
        self.assertIn(str(side.resolve()), note)        # the agent is told to read it

    def test_other_files_get_no_sidecar(self):
        engine.save_attachments(8, [{"name": "a.png", "data": base64.b64encode(b"png").decode()}])
        self.assertEqual([p.name for p in (Path(self._tmp.name) / "8").iterdir()], ["a.png"])

    def test_broken_docx_still_uploads(self):
        note = engine.save_attachments(9, [{"name": "bad.docx", "data": base64.b64encode(b"nope").decode()}])
        self.assertIn("bad.docx", note)
        self.assertFalse((Path(self._tmp.name) / "9" / "bad.docx.txt").exists())


if __name__ == "__main__":
    unittest.main()
