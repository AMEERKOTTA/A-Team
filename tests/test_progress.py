"""Ticket progress on the board: stage estimates from the log, plain-words failure reasons, and the UI wiring."""
import pathlib
import sqlite3
import unittest

import engine
import store

ROOT = pathlib.Path(__file__).resolve().parent.parent


class StageEstimateTest(unittest.TestCase):
    def setUp(self):
        self._old = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False)
        store._conn.row_factory = sqlite3.Row
        store._conn.execute("CREATE TABLE logs (id INTEGER PRIMARY KEY, floor_id INT, ticket_id INT, ts REAL, kind TEXT, text TEXT, agent_id INT)")

    def tearDown(self):
        store._conn = self._old

    def add(self, tid, ts, text, floor=1):
        store._conn.execute("INSERT INTO logs (floor_id, ticket_id, ts, kind, text) VALUES (?,?,?,?,?)",
                            (floor, tid, ts, "info", text))

    def test_median_of_dev_and_review_stages(self):
        for i, (dev, rev) in enumerate([(300, 60), (600, 120), (900, 30)]):
            t, t0 = 10 + i, 1000 * i
            self.add(t, t0, f"Dev 1 picked up T-{t}")
            self.add(t, t0 + dev, f"Reviewer 1 is reviewing T-{t}")
            self.add(t, t0 + dev + rev, f"T-{t} approved. Waiting for you to press Deploy.")
        est = engine.stage_estimates(1)
        self.assertEqual(est["dev"], 600)
        self.assertEqual(est["review"], 60)
        self.assertEqual(est["limit"], engine.CLAUDE_TIMEOUT)

    def test_sent_back_closes_the_review_stage(self):
        for i in range(3):
            t = 20 + i
            self.add(t, 0, f"Dev 1 picked up T-{t}")
            self.add(t, 100, f"Reviewer 1 is reviewing T-{t}")
            self.add(t, 150, "Sent back to the developers with the reviewer's notes")
        self.assertEqual(engine.stage_estimates(1)["review"], 50)

    def test_too_little_history_uses_the_defaults(self):
        self.add(1, 0, "Dev 1 picked up T-1")
        self.add(1, 100, "Reviewer 1 is reviewing T-1")
        est = engine.stage_estimates(1)
        self.assertEqual((est["dev"], est["review"]), (engine.STAGE_DEFAULTS["dev"], engine.STAGE_DEFAULTS["review"]))

    def test_other_workspaces_do_not_count(self):
        for i in range(3):
            self.add(30 + i, 0, f"Dev 1 picked up T-{30 + i}", floor=2)
            self.add(30 + i, 50, f"Reviewer 1 is reviewing T-{30 + i}", floor=2)
        self.assertEqual(engine.stage_estimates(1)["dev"], engine.STAGE_DEFAULTS["dev"])


class FailureReasonTest(unittest.TestCase):
    def why(self, status="failed", feedback=None, err=None):
        return engine.failure_reason({"status": status, "feedback": feedback}, err)

    def test_only_failed_or_blocked(self):
        self.assertIsNone(self.why("in_progress", err="Claude ran longer than 20 min"))

    def test_known_failures_get_plain_words(self):
        cases = {
            "Claude ran longer than 20 min and was stopped": "Ran out of time",
            engine.CONFLICT_PREFIX + ": app/web/index.html": "Clashed with newer code on main",
            "fatal: It seems that there is already a rebase-merge directory": "Its branch was stuck mid-update",
            "The agent made no changes": "The agent changed nothing",
            "Tests failed too many times. Needs a human.": "The tests kept failing",
            "You've hit your usage limit": "Claude plan limit reached",
        }
        for err, title in cases.items():
            w = self.why(err=err)
            self.assertEqual(w["title"], title, err)
            self.assertTrue(w["action"])
            self.assertIn(err, w["raw"])

    def test_unknown_failure_still_says_something(self):
        w = self.why(err="something odd happened")
        self.assertEqual(w["title"], "Failed")
        self.assertIn("something odd", w["detail"])

    def test_blocked_shows_what_it_needs(self):
        w = self.why("blocked", feedback="NEEDS: the staging password")
        self.assertEqual(w["title"], "Needs something from you")
        self.assertIn("staging password", w["detail"])


class BoardWiringTest(unittest.TestCase):
    def test_board_shows_progress_and_reasons(self):
        js = (ROOT / "public" / "app.js").read_text(encoding="utf-8")
        html = (ROOT / "public" / "index.html").read_text(encoding="utf-8")
        server = (ROOT / "server.py").read_text(encoding="utf-8")
        self.assertIn('id="running-strip"', html)
        for name in ("function ticketProgress", "function progressBlock", "function whyBlock", "renderRunning();"):
            self.assertIn(name, js)
        self.assertEqual(js.count("const fmtDur ="), 1)   # the ms formatter stays the only one
        self.assertIn('"estimates"', server)
        self.assertIn('t["why"]', server)
        self.assertIn('t["stage_since"]', server)


if __name__ == "__main__":
    unittest.main()
