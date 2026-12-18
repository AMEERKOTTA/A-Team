"""Agent sessions (read the Claude Code conversation behind a ticket) and phone notifications via ntfy."""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import engine  # noqa: E402
import store  # noqa: E402

SID = "a8104882-77c6-454f-9ad3-2f3bb719519c"


class Base(unittest.TestCase):
    def setUp(self):
        self._orig = store._conn
        store._conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        store._conn.row_factory = sqlite3.Row
        store.init()
        self.fid = store.ex("INSERT INTO floors (name, path, main_branch, deploy_mode) VALUES ('platform', '.', 'main', 'manual')")
        self.aid = store.ex("INSERT INTO agents (floor_id, name, role) VALUES (?, 'Dev 1', 'dev')", (self.fid,))

    def tearDown(self):
        engine.busy.clear()
        store._conn.close()
        store._conn = self._orig

    def ticket(self, text="Add the Server tab", **kw):
        cols = {"floor_id": self.fid, "text": text, "status": "todo", **kw}
        tid = store.ex(f"INSERT INTO tickets ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                       tuple(cols.values()))
        return store.one("SELECT * FROM tickets WHERE id=?", (tid,))

    def run_row(self, tid, sid, role="dev", ok=1):
        store.ex("INSERT INTO runs (ticket_id, agent_id, floor_id, role, started, ok, session_id, cwd, claude_account)"
                 " VALUES (?,?,?,?,1,?,?,?,'main')", (tid, self.aid, self.fid, role, ok, sid, "C:/wt"))


class SessionsTest(Base):
    def test_runs_become_sessions_a_resumed_one_once_and_the_running_one_is_live(self):
        t = self.ticket()
        other = "b" * 8 + "-0000-0000-0000-" + "0" * 12
        self.run_row(t["id"], SID)
        self.run_row(t["id"], other, role="reviewer")
        self.run_row(t["id"], SID)                 # attempt 2 resumed the dev session
        engine.busy[self.aid] = {"ticket": t["id"], "since": 5, "session_id": "c" * 8 + "-0000-0000-0000-" + "0" * 12,
                                 "account": "main", "cwd": "C:/wt", "role": "dev"}
        s = engine.ticket_sessions(t)
        self.assertEqual([x["session_id"][:1] for x in s], ["b", "a", "c"])
        self.assertEqual([x["live"] for x in s], [False, False, True])
        self.assertEqual(s[2]["agent"], "Dev 1")

    def test_old_tickets_fall_back_to_the_ticket_session(self):
        t = self.ticket(session_id=SID)
        self.assertEqual(engine.ticket_sessions(t)[0]["session_id"], SID)

    def test_session_file_refuses_anything_but_an_id(self):
        for bad in ("../../secrets", "*", SID + "/../x", ""):
            with self.assertRaises(ValueError):
                engine.session_file(bad, "main")

    def test_session_file_is_found_under_the_accounts_projects_folder(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "projects" / "C--wt-R-18" / f"{SID}.jsonl"
            f.parent.mkdir(parents=True)
            f.write_text("{}\n")
            with mock.patch.object(engine, "account_dir", return_value=Path(d)):
                self.assertEqual(engine.session_file(SID, "main"), f)

    def test_read_session_keeps_the_conversation_and_drops_bookkeeping(self):
        lines = [
            {"type": "queue-operation"},
            {"type": "user", "message": {"role": "user", "content": "You are Dev 1. TICKET T-169"}},
            {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": ""},
                                                          {"type": "text", "text": "Reading the admin page."},
                                                          {"type": "tool_use", "name": "Read", "input": {"file_path": "app/main.py"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "content": [{"type": "text", "text": "x" * 5000}]}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True, "content": "denied"}]}},
            {"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": "subagent"}]}},
        ]
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "s.jsonl"
            f.write_text("\n".join(json.dumps(x) for x in lines) + "\nnot json\n", encoding="utf-8")
            items = engine.read_session(f)
        self.assertEqual([i["kind"] for i in items], ["prompt", "text", "tool", "result", "result"])
        self.assertIn("main.py", items[2]["text"])
        self.assertLess(len(items[3]["text"]), 3200)              # long output is clipped
        self.assertTrue(items[4]["error"])

    def test_cannot_open_a_live_session_or_one_whose_folder_is_gone(self):
        t = self.ticket()
        self.run_row(t["id"], SID)                                 # cwd C:/wt does not exist here
        with self.assertRaises(engine.StepError):
            engine.open_session(t, SID)
        with self.assertRaises(ValueError):
            engine.open_session(t, "d" * 8 + "-0000-0000-0000-" + "0" * 12)


class NtfyTest(Base):
    def setUp(self):
        super().setUp()
        store.kv_set("ntfy", {"server": "https://ntfy.sh", "topic": "ateam-test", "events": list(engine.NTFY_EVENTS)})
        self.sent = []
        self.real_send = engine.ntfy_send
        p = mock.patch.object(engine, "ntfy_send", side_effect=lambda *a, **k: self.sent.append(a))
        p.start()
        self.addCleanup(p.stop)

    def test_status_change_sends_once_with_workspace_and_ticket(self):
        t = self.ticket()
        store.update_ticket(t["id"], status="awaiting_deploy")
        store.update_ticket(t["id"], status="awaiting_deploy")    # same status again: nothing new
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0][0], f"platform · T-{t['id']} approved, ready to deploy")
        self.assertIn("Add the Server tab", self.sent[0][1])

    def test_failure_carries_the_reason_and_unchosen_events_stay_quiet(self):
        t = self.ticket(feedback="tests failed: test_admin")
        store.update_ticket(t["id"], status="failed")
        self.assertIn("tests failed", self.sent[0][1])
        store.kv_set("ntfy", {"topic": "ateam-test", "events": ["failed"]})
        store.update_ticket(t["id"], status="done")
        self.assertEqual(len(self.sent), 1)

    def test_release_says_ready_once_and_shipped_once(self):
        bid = store.open_release(self.fid)
        a, b = store.add_tasks(self.fid, ["P1", "P2"], batch_id=bid)
        store.update_ticket(a, status="batched")                  # not ready yet: quiet
        store.update_ticket(b, status="batched")
        self.assertEqual([s[0] for s in self.sent], [f"platform · R-{bid} release ready to merge"])
        for tid in (a, b):
            store.update_ticket(tid, status="deploying")
        for tid in (a, b):
            store.update_ticket(tid, status="done")
        self.assertEqual(sum("shipped" in s[0] for s in self.sent), 1)

    def test_no_topic_sends_nothing(self):
        store.kv_set("ntfy", {"topic": ""})
        self.assertEqual(engine.ntfy_config()["topic"], "")
        with mock.patch("urllib.request.urlopen") as up:
            self.real_send("t", "m")                              # returns without a request
            with self.assertRaises(ValueError):                   # the Test button says why
                self.real_send("t", "m", wait=True)
            up.assert_not_called()

    def test_message_is_json_to_the_server_root(self):
        with mock.patch("urllib.request.urlopen") as up:
            up.return_value.__enter__.return_value.status = 200
            self.real_send("platform · T-1 shipped", "Wrapped, Ghala", "rocket", 2, wait=True)
            req = up.call_args[0][0]
        self.assertEqual(req.full_url, "https://ntfy.sh")
        body = json.loads(req.data)
        self.assertEqual((body["topic"], body["title"], body["tags"], body["priority"]),
                         ("ateam-test", "platform · T-1 shipped", ["rocket"], 2))


if __name__ == "__main__":
    unittest.main()
