import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'


class ExtractTextTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def zip(self, name, files):
        p = self.dir / name
        with zipfile.ZipFile(p, "w") as z:
            for n, data in files.items():
                z.writestr(n, data)
        return p

    def test_docx(self):
        p = self.zip("a.docx", {"word/document.xml":
            f"<w:document {W}><w:body><w:p><w:r><w:t>Hello</w:t></w:r><w:r><w:t> world</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Line 2</w:t></w:r></w:p></w:body></w:document>"})
        self.assertEqual(engine.extract_text(p), "Hello world\nLine 2")

    def test_xlsx(self):
        p = self.zip("b.xlsx", {
            "xl/sharedStrings.xml": f"<sst {S}><si><t>Name</t></si></sst>",
            "xl/worksheets/sheet1.xml": f'<worksheet {S}><sheetData><row><c t="s"><v>0</v></c><c><v>42</v></c></row>'
                                        "</sheetData></worksheet>"})
        self.assertEqual(engine.extract_text(p), "Name\t42")

    def test_pptx_slides_in_order(self):
        p = self.zip("c.pptx", {
            "ppt/slides/slide10.xml": f"<s {A}><a:p><a:r><a:t>Ten</a:t></a:r></a:p></s>",
            "ppt/slides/slide2.xml": f"<s {A}><a:p><a:r><a:t>Two</a:t></a:r></a:p></s>"})
        self.assertEqual(engine.extract_text(p), "Two\n\nTen")

    def test_plain_text(self):
        p = self.dir / "x.txt"
        p.write_text("plain", encoding="utf-8")
        self.assertEqual(engine.extract_text(p), "plain")

    def test_unsupported_or_broken(self):
        self.assertIsNone(engine.extract_text(self.dir / "x.png"))
        bad = self.dir / "bad.docx"
        bad.write_text("not a zip")
        self.assertIsNone(engine.extract_text(bad))


if __name__ == "__main__":
    unittest.main()
