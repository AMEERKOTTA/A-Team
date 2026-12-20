"""The app is called Office in everything the owner sees, with a name of the day under it."""
import json
import pathlib
import re
import shutil
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
JS = (ROOT / "public" / "app.js").read_text(encoding="utf-8")
HTML = (ROOT / "public" / "index.html").read_text(encoding="utf-8")


def ui_lines(text, comment):
    return [l for l in text.splitlines() if not l.lstrip().startswith(comment)]


class OfficeNameTest(unittest.TestCase):
    def test_no_old_name_left_in_the_ui(self):
        self.assertIn("<title>Office</title>", HTML)
        self.assertIn('id="daily-name"', HTML)
        for line in ui_lines(HTML, "<!--") + ui_lines(JS, "//"):
            self.assertNotIn("A Team", line)

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_daily_name_is_stable_for_a_day_and_changes_the_next(self):
        start = JS.index("const DAILY_NAMES")
        end = JS.index("function showDailyName")
        script = JS[start:end] + """
const a = dailyName(new Date(2026, 11, 20, 0, 5)), b = dailyName(new Date(2026, 11, 20, 23, 55));
const c = dailyName(new Date(2026, 11, 21, 9, 0));
const seen = new Set(); for (let i = 0; i < DAILY_NAMES.length; i++) seen.add(dailyName(new Date(2026, 0, 1 + i)));
console.log(JSON.stringify({a, b, c, all: seen.size, n: DAILY_NAMES.length}));"""
        out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(out["a"], out["b"])          # the same all day
        self.assertNotEqual(out["a"], out["c"])       # a new one tomorrow
        self.assertEqual(out["all"], out["n"])        # every name gets its day before any repeats


if __name__ == "__main__":
    unittest.main()
