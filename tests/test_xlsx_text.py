import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402

S = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'


def sheet(*rows):
    return f"<worksheet {S}><sheetData>" + "".join(f"<row>{r}</row>" for r in rows) + "</sheetData></worksheet>"


class XlsxTextTest(unittest.TestCase):
    def xlsx(self, files):
        d = tempfile.mkdtemp()
        path = Path(d) / "x.xlsx"
        with zipfile.ZipFile(path, "w") as z:
            for n, data in files.items():
                z.writestr(n, data)
        return path

    def test_shared_strings_and_sheets_in_number_order(self):
        path = self.xlsx({
            "xl/sharedStrings.xml": f"<sst {S}><si><t>Name</t></si><si><r><t>GM</t></r><r><t>V</t></r></si>"
                                    "<si><t>Ali</t><rPh><t>x</t></rPh></si></sst>",
            "xl/worksheets/sheet10.xml": sheet('<c r="A1"><v>10</v></c>'),
            "xl/worksheets/sheet2.xml": sheet(
                '<c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c>',
                '<c r="A2" t="s"><v>2</v></c><c r="B2"><v>42.5</v></c>'),
        })
        self.assertEqual(engine.xlsx_text(path),
                         "## Sheet 2\nName | GMV\nAli | 42.5\n\n## Sheet 10\n10")

    def test_inline_strings_and_skipped_columns(self):
        path = self.xlsx({"xl/worksheets/sheet1.xml": sheet(
            '<c r="A1" t="inlineStr"><is><t>a</t></is></c><c r="C1" t="b"><v>1</v></c>', "")})
        self.assertEqual(engine.xlsx_text(path), "## Sheet 1\na |  | 1\n")


if __name__ == "__main__":
    unittest.main()
