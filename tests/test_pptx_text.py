import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402

A = "http://schemas.openxmlformats.org/drawingml/2006/main"


def slide(*paras):
    body = "".join(f"<a:p>{''.join(f'<a:r><a:t>{t}</a:t></a:r>' for t in runs)}</a:p>" for runs in paras)
    return (f'<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="{A}">'
            f"<p:cSld><p:spTree><p:sp><p:txBody>{body}</p:txBody></p:sp></p:spTree></p:cSld></p:sld>")


class PptxTextTest(unittest.TestCase):
    def test_slides_in_number_order_with_headings(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "deck.pptx"
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("ppt/slides/slide10.xml", slide(["Ten"]))
                z.writestr("ppt/slides/slide2.xml", slide(["Hello ", "world"], ["Second line"]))
                z.writestr("ppt/slides/slide1.xml", slide(["Title"]))
                z.writestr("ppt/slides/_rels/slide1.xml.rels", "<x/>")
                z.writestr("ppt/slideLayouts/slideLayout1.xml", slide(["Layout"]))
            self.assertEqual(engine.pptx_text(path),
                             "## Slide 1\nTitle\n\n"
                             "## Slide 2\nHello world\nSecond line\n\n"
                             "## Slide 10\nTen")


if __name__ == "__main__":
    unittest.main()
