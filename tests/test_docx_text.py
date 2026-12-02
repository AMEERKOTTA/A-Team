import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def p(*runs):
    return "<w:p>" + "".join(f"<w:r><w:t>{r}</w:t></w:r>" for r in runs) + "</w:p>"


def row(*cells):
    return "<w:tr>" + "".join(f"<w:tc><w:tcPr/>{c}</w:tc>" for c in cells) + "</w:tr>"


class DocxTextTest(unittest.TestCase):
    def docx(self, body):
        d = tempfile.mkdtemp()
        path = Path(d) / "x.docx"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("word/document.xml", f'<w:document {W}><w:body>{body}<w:sectPr/></w:body></w:document>')
        return path

    def test_paragraphs_and_table_rows(self):
        body = (p("Security ", "Report") + p()
                + "<w:tbl>" + row(p("Host"), p("Risk")) + row(p("bi.example.com"), p("High", "!") + p("fix now")) + "</w:tbl>"
                + p("End"))
        self.assertEqual(engine.docx_text(self.docx(body)),
                         "Security Report\n\nHost | Risk\nbi.example.com | High! fix now\nEnd")

    def test_paragraphs_inside_content_controls(self):
        body = f"<w:sdt><w:sdtContent>{p('Inside')}</w:sdtContent></w:sdt>" + p("After")
        self.assertEqual(engine.docx_text(self.docx(body)), "Inside\nAfter")


if __name__ == "__main__":
    unittest.main()
