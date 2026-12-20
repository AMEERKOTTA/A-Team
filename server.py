"""
A Team - your own multi-agent dev team.

Run:   python server.py
Open:  http://localhost:8000

Files:
  store.py   the database (floors, agents, tickets, runs, logs)
  engine.py  heartbeat, Dev/Reviewer agents, deploy, GitHub
  server.py  this file: the web dashboard + JSON API
  public/    the dashboard page (HTML/CSS/JS)
"""

import json
import mimetypes
import re
import os
import shutil
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

import engine
import store

HERE = Path(__file__).parent
PUBLIC = HERE / "public"
PORT = 8000

# ----------------------------------------------------------------------------
# Accounts: Claude (who the agents run as) and GitHub (for repos + PRs)
# ----------------------------------------------------------------------------
_cache = {}
_refreshing = set()
_cache_lock = threading.Lock()


def cached(key, seconds, fn):
    """fn() is slow (it runs claude / gh / git). Only the very first call waits for it. After that an
    old value is returned at once while ONE background thread fetches a new one: the dashboard polls
    every 1.5 s, and waiting here kept it blank for seconds (worse after a reboot, when every poll
    ran the same check at the same time)."""
    hit = _cache.get(key)
    if not hit:
        _cache[key] = (time.time(), fn())
        return _cache[key][1]
    if time.time() - hit[0] > seconds:
        with _cache_lock:
            start = key not in _refreshing
            _refreshing.add(key)
        if start:
            def refresh():
                try:
                    _cache[key] = (time.time(), fn())
                except Exception:
                    pass   # keep the old value; try again next time
                finally:
                    _refreshing.discard(key)
            threading.Thread(target=refresh, daemon=True).start()
    return hit[1]


def claude_status(account_id):
    return cached("claude:" + account_id, 10, lambda: engine.claude_status(account_id))


def claude_accounts():
    """Every Claude login A Team knows about, with live sign-in status and plan limits."""
    default = engine.default_claude()
    out = []
    for a in engine.claude_accounts():
        st = claude_status(a["id"])
        out.append({"id": a["id"], "label": a["label"], "builtin": a["config_dir"] is None,
                    "default": a["id"] == default, "loggedIn": st.get("loggedIn", False),
                    "email": st.get("email"), "plan": st.get("subscriptionType"),
                    "limits": store.kv_get(f"plan_limits:{a['id']}")})
    return engine.mark_duplicate_logins(out)


def claude_account():
    """The default account (shown in the sidebar)."""
    return claude_status(engine.default_claude())


def claude_login(account_id):
    """Open a console running `claude auth login` for ONE account (its own config folder)."""
    subprocess.Popen(["claude", "auth", "login", "--claudeai"], env=engine.claude_env(account_id),
                     creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
    _cache.pop("claude:" + account_id, None)


def github_account():
    def check():
        accts = engine.gh_accounts()
        active = next((a["login"] for a in accts if a["active"]), None)
        return {"user": active, "accounts": accts}
    return cached("github", 15, check)


def self_floor():
    """A Team's own workspace (or None). Cached: finding it runs git once per workspace."""
    return cached("self_floor", 30, engine.self_floor)


def platform_check(text, floor_id):
    """Is this request about A Team itself, filed on some other workspace?"""
    own = self_floor()
    on_self = bool(own) and floor_id is not None and int(floor_id) == own["id"]
    return {"platform": bool(own) and not on_self and engine.looks_like_platform(text),
            "self_floor_id": own["id"] if own else None, "self_floor_name": own["name"] if own else None}


def open_console(args):
    """Open a visible console window (used for logins - you type there, not us)."""
    subprocess.Popen(args, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))


# ----------------------------------------------------------------------------
# What the dashboard polls
# ----------------------------------------------------------------------------
def state(floor_id):
    floors = store.q("""SELECT f.*,
        (SELECT COUNT(*) FROM tickets t WHERE t.floor_id=f.id AND t.status NOT IN ('done','answered','backlog','delivered')) AS open_tickets
        FROM floors f ORDER BY f.id""")
    agents = store.q("""SELECT a.*, f.name AS floor_name,
        (SELECT COUNT(DISTINCT r.ticket_id) FROM runs r WHERE r.agent_id=a.id AND r.ok=1) AS tickets_worked,
        (SELECT COALESCE(SUM(input_tokens+output_tokens+cache_read+cache_write),0) FROM runs r WHERE r.agent_id=a.id) AS tokens,
        (SELECT COALESCE(SUM(cost_usd),0) FROM runs r WHERE r.agent_id=a.id) AS cost
        FROM agents a JOIN floors f ON f.id=a.floor_id ORDER BY a.floor_id, a.role, a.id""")
    for a in agents:
        a["busy"] = engine.busy.get(a["id"])
    tickets = store.q("""SELECT t.*, a.name AS agent_name,
        (SELECT COALESCE(SUM(input_tokens+output_tokens+cache_read+cache_write),0) FROM runs r WHERE r.ticket_id=t.id) AS tokens,
        (SELECT COALESCE(SUM(cost_usd),0) FROM runs r WHERE r.ticket_id=t.id) AS cost
        FROM tickets t LEFT JOIN agents a ON a.id=t.agent_id
        WHERE t.floor_id=? ORDER BY t.id""", (floor_id,))
    logs = store.q("SELECT * FROM logs WHERE floor_id=? ORDER BY id DESC LIMIT 250", (floor_id,))[::-1]
    messages = store.q("""SELECT m.*, a.name AS agent_name FROM messages m LEFT JOIN agents a ON a.id=m.agent_id
        WHERE m.ticket_id IN (SELECT id FROM tickets WHERE floor_id=? AND kind='ask') ORDER BY m.id""", (floor_id,))
    for m in messages:
        m["tasks"] = [t if isinstance(t, dict) else {"text": t} for t in json.loads(m["tasks"] or "[]")]
    for f in floors:   # what the Settings panel shows (the effective values, not just what's stored)
        f["deploy_mode"] = engine.deploy_mode(f)
        f["reserved_list"] = engine.floor_reserved(f)
    working = {b["ticket"]: b.get("since") for b in engine.busy.values() if b and b.get("ticket")}
    for t in tickets:
        t["deploy_plan"] = json.loads(t["deploy_plan"]) if t.get("deploy_plan") else None
        # when its current stage began: the agent's start for a running ticket, else its last change
        t["stage_since"] = working.get(t["id"]) or t["updated"]
        if t["status"] in ("failed", "blocked"):
            last = store.one("SELECT text FROM logs WHERE ticket_id=? AND kind='err' ORDER BY id DESC LIMIT 1",
                             (t["id"],))
            t["why"] = engine.failure_reason(t, last["text"] if last else None)
    batches = store.q("SELECT * FROM batches WHERE floor_id=? AND status!='released' ORDER BY id", (floor_id,))
    for b in batches:
        b.update(engine.release_info(b["id"]))
    own = self_floor()
    return {
        "self_floor_id": own["id"] if own else None, "self_floor_name": own["name"] if own else None,
        "now": time.time(),
        "app_version": store.kv_get("app_version"),   # changes when A Team updates itself
        "floors": floors, "agents": agents, "tickets": tickets, "logs": logs, "messages": messages,
        "batches": batches,
        "estimates": cached(f"estimates:{floor_id}", 60, lambda: engine.stage_estimates(floor_id)) if floor_id else None,
        "ntfy": {**engine.ntfy_config(), "all_events": {k: v[0] for k, v in engine.NTFY_EVENTS.items()}},
        "extras": store.extras(floor_id),   # skills / connectors of the selected floor only
        "claude":claude_account(), "claude_accounts": claude_accounts(), "github": github_account(),
        "floor_claude": engine.floor_claude(floor_id) if floor_id else engine.default_claude(),
        "plan": store.kv_get(f"plan_limits:{engine.floor_claude(floor_id) if floor_id else engine.default_claude()}"),
    }


def docs(floor_id):
    """The floor repo's markdown docs: *.md in the root (CLAUDE.md, README.md, ...) and in docs/."""
    floor = store.one("SELECT * FROM floors WHERE id=?", (floor_id,))
    if not floor:
        return None
    repo = Path(floor["path"])
    files = sorted(repo.glob("*.md")) + sorted((repo / "docs").glob("*.md"))
    return {"floor_id": floor_id, "docs": [
        {"path": f.relative_to(repo).as_posix(), "text": f.read_text(encoding="utf-8", errors="replace")}
        for f in files if f.is_file()]}


def usage():
    tok = "input_tokens+output_tokens+cache_read+cache_write"
    totals = store.one(f"""SELECT COUNT(*) AS runs, COALESCE(SUM({tok}),0) AS tokens,
        COALESCE(SUM(input_tokens),0) AS input, COALESCE(SUM(output_tokens),0) AS output,
        COALESCE(SUM(cache_read),0) AS cache_read, COALESCE(SUM(cache_write),0) AS cache_write,
        COALESCE(SUM(cost_usd),0) AS cost, COALESCE(AVG(duration_ms),0) AS avg_ms,
        COUNT(DISTINCT ticket_id) AS tickets FROM runs""")
    days = store.q(f"""SELECT date(started,'unixepoch','localtime') AS day,
        SUM({tok}) AS tokens, SUM(cost_usd) AS cost, COUNT(*) AS runs
        FROM runs WHERE started > ? GROUP BY day ORDER BY day""", (time.time() - 14 * 86400,))
    by_agent = store.q(f"""SELECT a.name, a.role, f.name AS floor, COUNT(*) AS runs,
        SUM({tok}) AS tokens, SUM(r.cost_usd) AS cost, AVG(r.duration_ms) AS avg_ms
        FROM runs r JOIN agents a ON a.id=r.agent_id JOIN floors f ON f.id=r.floor_id
        GROUP BY r.agent_id ORDER BY tokens DESC""")
    by_floor = store.q(f"""SELECT f.name, COUNT(*) AS runs, SUM({tok}) AS tokens, SUM(r.cost_usd) AS cost,
        (SELECT COUNT(*) FROM tickets t WHERE t.floor_id=f.id AND t.status='done') AS shipped
        FROM runs r JOIN floors f ON f.id=r.floor_id GROUP BY r.floor_id ORDER BY tokens DESC""")
    by_model = store.q(f"""SELECT COALESCE(model,'default') AS model, COUNT(*) AS runs,
        SUM({tok}) AS tokens, SUM(cost_usd) AS cost FROM runs GROUP BY model ORDER BY tokens DESC""")
    by_account = store.q(f"""SELECT COALESCE(r.claude_account,'main') AS id, COALESCE(c.label, r.claude_account, 'Main') AS label,
        COUNT(*) AS runs, SUM({tok}) AS tokens, SUM(r.cost_usd) AS cost
        FROM runs r LEFT JOIN claude_accounts c ON c.id=COALESCE(r.claude_account,'main')
        GROUP BY COALESCE(r.claude_account,'main') ORDER BY tokens DESC""")
    status = store.q("SELECT status, COUNT(*) AS n FROM tickets GROUP BY status")
    return {"totals": totals, "days": days, "by_agent": by_agent, "by_floor": by_floor,
            "by_model": by_model, "by_account": by_account, "status": status, "weeks": store.weekly_stats(),
            "accounts": claude_accounts()}


# One AI update per day: news & tips for improving A Team itself (rotates by date; "Try it" asks R&D
# in A Team's own workspace). Shown on that workspace's Board and on the Daily Drop page.
DAILY = [
    {"title": "Prompt caching", "summary": "Reuse a long, stable prompt prefix across calls to cut cost and latency.",
     "try": "Where could our agent runs benefit from prompt caching? Point to the prompts that repeat."},
    {"title": "Structured outputs", "summary": "Ask the model for JSON that matches a schema instead of parsing free text.",
     "try": "Which places in this codebase parse model text that could use structured (JSON schema) outputs instead?"},
    {"title": "Extended thinking", "summary": "Let the model reason step by step before answering hard problems.",
     "try": "Which of our tasks are hard enough that extended thinking would improve results? Suggest where to turn it on."},
    {"title": "Tool use", "summary": "Give the model functions it can call to fetch data or take actions.",
     "try": "What small tools could we give our agents to make them faster or more reliable here?"},
    {"title": "MCP servers", "summary": "Model Context Protocol lets agents plug into external tools and data sources.",
     "try": "Which MCP servers would be most useful for agents working on this workspace, and why?"},
    {"title": "Subagents", "summary": "Split big jobs into focused subagents that each keep a small, clean context.",
     "try": "How could we split our Dev/Reviewer flow into subagents to make tickets faster or cheaper?"},
    {"title": "Evals", "summary": "A small set of graded examples tells you if a prompt or model change actually helps.",
     "try": "Sketch a tiny eval set we could use to check that agent changes to this workspace don't regress."},
]


def daily():
    """Today's drop plus every tip, for the Daily Drop page. Drops are for improving A Team itself,
    so "Try it" always goes to A Team's own workspace (floor_id is None if it isn't added yet)."""
    day = time.localtime()
    item = DAILY[(day.tm_year * 366 + day.tm_yday) % len(DAILY)]
    own = engine.self_floor()
    fid = own["id"] if own else None
    tips = []
    for d in DAILY:
        asked = store.q("SELECT id, status, created FROM tickets WHERE floor_id=? AND text LIKE ? ORDER BY id DESC",
                        (fid, f"[Daily Drop: {d['title']}]%")) if fid else []
        tips.append({**d, "today": d is item, "asked": asked})
    return {"date": time.strftime("%Y-%m-%d", day), **item, "floor_id": fid,
            "floor_name": own["name"] if own else None, "tips": tips}


# ----------------------------------------------------------------------------
# HTTP
# ----------------------------------------------------------------------------
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}


ALLOWED_ORIGINS = {f"http://localhost:{PORT}", f"http://127.0.0.1:{PORT}"}


def foreign_origin(headers):
    """True if a browser sent this request from another site (CSRF). No Origin = not a browser page: allow."""
    origin = headers.get("Origin")
    return bool(origin) and origin.rstrip("/") not in ALLOWED_ORIGINS


class Handler(BaseHTTPRequestHandler):
    def send(self, body, ctype="application/json", code=200):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlparse(self.path)
        qs = parse_qs(url.query)
        p = url.path
        if p == "/api/state":
            fid = int(qs.get("floor", [0])[0] or 0)
            if not fid:
                first = store.one("SELECT id FROM floors ORDER BY id")
                fid = first["id"] if first else 0
            return self.send(state(fid))
        if p == "/api/docs":
            d = docs(int(qs.get("floor", [0])[0] or 0))
            return self.send(d) if d else self.send({"error": "floor not found"}, code=404)
        if p == "/api/usage":
            return self.send(usage())
        if p == "/api/daily":
            return self.send(daily())
        if m := re.fullmatch(r"/api/tickets/(\d+)/changes", p):
            try:
                return self.send(engine.changes(int(m.group(1))))
            except engine.StepError as e:
                return self.send({"error": str(e)}, code=400)
        # the Claude sessions behind a ticket, and one session's conversation (read from its .jsonl)
        if m := re.fullmatch(r"/api/tickets/(\d+)/sessions", p):
            t = store.one("SELECT * FROM tickets WHERE id=?", (int(m.group(1)),))
            return self.send({"sessions": engine.ticket_sessions(t)}) if t else self.send({"error": "no such ticket"}, code=404)
        if m := re.fullmatch(r"/api/tickets/(\d+)/sessions/([0-9a-f-]{36})", p):
            t = store.one("SELECT * FROM tickets WHERE id=?", (int(m.group(1)),))
            s = t and next((x for x in engine.ticket_sessions(t) if x["session_id"] == m.group(2)), None)
            if not s:
                return self.send({"error": "That session doesn't belong to this ticket"}, code=404)
            f = engine.session_file(s["session_id"], s["account"] or "main")
            return self.send({**s, "found": bool(f), "items": engine.read_session(f) if f else []})
        # a changed file as it was before / after a ticket, or a screenshot of that page
        if m := re.fullmatch(r"/api/tickets/(\d+)/(file|shot)/(before|after)/(.+)", p):
            tid, side, path = int(m.group(1)), m.group(3), unquote(m.group(4))
            try:
                if m.group(2) == "shot":
                    return self.send(engine.screenshot(tid, side, path, f"http://127.0.0.1:{PORT}"), "image/png")
                return self.send(engine.git_file(tid, side, path), TYPES.get(Path(path).suffix.lower())
                                 or mimetypes.guess_type(path)[0] or "application/octet-stream")
            except (engine.StepError, subprocess.TimeoutExpired) as e:
                return self.send({"error": str(e)}, code=404)
        if p == "/api/github/repos":
            acct = qs.get("account", [""])[0] or None
            try:
                return self.send(cached("repos:" + (acct or ""), 60, lambda: engine.gh_repos(acct)))
            except engine.StepError as e:
                return self.send({"error": str(e)}, code=400)
        f = (PUBLIC / ("index.html" if p == "/" else p.lstrip("/"))).resolve()
        if f.is_file() and PUBLIC.resolve() in f.parents:
            return self.send(f.read_bytes(), TYPES.get(f.suffix, "application/octet-stream"))
        self.send({"error": "not found"}, code=404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(n)   # read even when refusing: closing with unread data resets the socket on Windows
        if foreign_origin(self.headers):
            return self.send({"error": "cross-origin request refused"}, code=403)
        d = json.loads(body or "{}")
        parts = urlparse(self.path).path.strip("/").split("/")   # e.g. ["api","tickets","3","deploy"]
        try:
            return self.send(self.route(parts, d) or {"ok": True})
        except (ValueError, engine.StepError) as e:
            return self.send({"error": str(e)}, code=400)

    def route(self, parts, d):
        match parts:
            # --- tickets ---
            case ["api", "tickets"]:
                text = (d.get("text") or "").strip() or ("See the attached files." if d.get("attachments") else "")
                if not text:
                    raise ValueError("Write a task first")
                now, kind = time.time(), (d.get("kind") if d.get("kind") in ("ask", "plan", "report") else "task")
                if kind == "report" and not engine.report_cfg(store.one("SELECT * FROM floors WHERE id=?", (int(d["floor_id"]),))):
                    raise ValueError("This workspace has no report settings yet. Add them in Settings.")
                status = "backlog" if kind == "task" and d.get("later") else "todo"   # backlog = parked, agents ignore it
                tid = store.ex("INSERT INTO tickets (floor_id, text, kind, status, created, updated) VALUES (?,?,?,?,?,?)",
                               (int(d["floor_id"]), text, kind, "saving", now, now))   # agents skip it until files are saved
                try:
                    text += engine.save_attachments(tid, d.get("attachments"))
                except engine.StepError:
                    store.ex("DELETE FROM tickets WHERE id=?", (tid,))
                    raise
                store.update_ticket(tid, text=text, status=status)
                if d.get("batch") and kind in ("task", "plan") and status == "todo":   # "📦 Release together"
                    bid = store.open_release(int(d["floor_id"]))
                    store.update_ticket(tid, batch_id=bid, branch=store.release_branch(bid) if kind == "task" else None)
                if kind == "ask":
                    store.ex("INSERT INTO messages (ticket_id, who, text, ts) VALUES (?,?,?,?)", (tid, "you", text, now))
                store.log({"id": tid, "floor_id": int(d["floor_id"])}, "me",
                          ("You asked: " if kind == "ask" else "Saved for later: " if status == "backlog" else "You: ") + f'"{text}"')
                return {"id": tid}
            case ["api", "tickets", tid, "reply"]:          # follow-up question in an Ask thread
                text = (d.get("text") or "").strip() or ("See the attached files." if d.get("attachments") else "")
                t = store.one("SELECT * FROM tickets WHERE id=? AND kind='ask'", (int(tid),))
                if not t or not text:
                    raise ValueError("Write a message first")
                if t["status"] != "answered":
                    raise ValueError("Wait for the current answer first")
                text += engine.save_attachments(t["id"], d.get("attachments"))
                store.ex("INSERT INTO messages (ticket_id, who, text, ts) VALUES (?,?,?,?)", (t["id"], "you", text, time.time()))
                store.update_ticket(t["id"], status="todo")
                store.log(t, "me", f'You asked: "{text}"')
            case ["api", "messages", mid, "create_tasks"]:  # "Turn into tasks" on an answer
                m = store.one("SELECT m.*, t.floor_id, f.path AS floor_path FROM messages m JOIN tickets t ON t.id=m.ticket_id "
                              "JOIN floors f ON f.id=t.floor_id WHERE m.id=?", (int(mid),))
                if not m:
                    raise ValueError("Message not found")
                tasks = [t if isinstance(t, dict) else {"text": t} for t in json.loads(m["tasks"] or "[]")]
                made = []
                for i in d.get("indexes", []):
                    if 0 <= i < len(tasks) and not tasks[i].get("ticket"):
                        now = time.time()
                        kind = engine.task_kind(tasks[i]["text"], m["floor_path"])   # machine setup -> manual, not an agent
                        tid = store.ex("INSERT INTO tickets (floor_id, text, kind, created, updated) VALUES (?,?,?,?,?)",
                                       (m["floor_id"], tasks[i]["text"], kind, now, now))
                        tasks[i]["ticket"] = tid
                        made.append(tid)
                        store.log({"id": tid, "floor_id": m["floor_id"]}, "me",
                                  ("Manual task (for you, not an agent): " if kind == "manual" else "Task from answer: ")
                                  + f'"{tasks[i]["text"][:100]}"')
                store.ex("UPDATE messages SET tasks=? WHERE id=?", (json.dumps(tasks), m["id"]))
                return {"created": made}
            case ["api", "tickets", "deploy_all"]:         # ship every approved ticket, one after another
                ids = [int(i) for i in d.get("ids", [])]
                threading.Thread(target=engine.deploy_all, args=(ids,), daemon=True).start()
            case ["api", "batches", bid, "release"]:        # ship a whole release: one PR, one merge, one deploy
                info = engine.release_info(int(bid))
                if not info["ready"]:
                    raise ValueError(f"Not ready: {info['approved']} of {info['total']} tickets approved")
                threading.Thread(target=engine.release, args=(int(bid),), daemon=True).start()
            case ["api", "tickets", tid, "deploy"]:
                threading.Thread(target=engine.deploy, args=(int(tid),), daemon=True).start()
            case ["api", "tickets", tid, "shipped"]:        # hand deploy: "✓ Mark shipped" (the only way to done)
                return {"ids": engine.mark_shipped(int(tid), True)}
            case ["api", "tickets", tid, "not_shipped"]:    # hand deploy: "✗ Didn't ship" (e.g. deploy.sh rolled back)
                return {"ids": engine.mark_shipped(int(tid), False, d.get("note") or "")}
            case ["api", "tickets", tid, "recheck"]:        # re-check your working clone for a hand deploy
                engine.recheck_plan(int(tid))
            case ["api", "tickets", tid, "sessions", sid, "open"]:   # continue it in a terminal (claude --resume)
                t = store.one("SELECT * FROM tickets WHERE id=?", (int(tid),))
                if not t:
                    raise ValueError("No such ticket")
                engine.open_session(t, sid)
            case ["api", "ntfy"]:                                     # phone notifications: topic + which events
                topic = (d.get("topic") or "").strip()
                if topic and not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", topic):
                    raise ValueError("A topic is letters, numbers, - and _ only (max 64)")
                server = (d.get("server") or "https://ntfy.sh").strip().rstrip("/")
                if not re.fullmatch(r"https?://[^\s/]+(/[^\s]*)?", server):
                    raise ValueError("The server must be a web address, e.g. https://ntfy.sh")
                events = [e for e in (d.get("events") or []) if e in engine.NTFY_EVENTS]
                store.kv_set("ntfy", {"server": server, "topic": topic, "events": events})
            case ["api", "ntfy", "test"]:
                cfg = engine.ntfy_config()
                try:
                    engine.ntfy_send("Office · test", "Phone notifications work. You'll hear from Office here.",
                                     "tada", 3, cfg=cfg, wait=True)
                except ValueError:
                    raise
                except Exception as e:
                    raise ValueError(f"Couldn't reach {cfg['server']}: {e}")
            case ["api", "tickets", tid, "retry"]:
                store.ex("UPDATE tickets SET status='todo', attempts=0 WHERE id=? AND status IN ('failed','blocked')", (int(tid),))
            case ["api", "tickets", tid, "promote"]:        # backlog -> todo: the team picks it up
                store.ex("UPDATE tickets SET status='todo', updated=? WHERE id=? AND status='backlog'", (time.time(), int(tid)))
            case ["api", "tickets", tid, "mark_done"]:      # a manual task you did yourself (hand deploys use /shipped)
                now = time.time()
                store.ex("UPDATE tickets SET status='done', updated=?, shipped_at=? WHERE id=? AND kind='manual'", (now, now, int(tid)))
            case ["api", "tickets", tid, "open"]:           # open a file a report delivered (or its folder)
                engine.open_delivered(int(tid), int(d.get("index", 0)), bool(d.get("folder")))
            case ["api", "tickets", tid, "delete"]:
                engine.drop_release_ticket(int(tid))   # a release ticket's commits come off the shared branch first
                store.ex("DELETE FROM tickets WHERE id=? AND status IN ('backlog','todo','failed','done','answered','delivered','blocked')", (int(tid),))
                store.ex("DELETE FROM messages WHERE ticket_id=? AND ticket_id NOT IN (SELECT id FROM tickets)", (int(tid),))
            case ["api", "platform_check"]:                 # "this sounds like an A Team ticket" hint
                return platform_check(d.get("text") or "", d.get("floor_id"))
            # --- agents ---
            case ["api", "agents"]:
                name = (d.get("name") or "").strip()
                if not name:
                    raise ValueError("Give the agent a name")
                if d.get("role") not in ("dev", "reviewer"):
                    raise ValueError("Pick a role")
                store.ex("INSERT INTO agents (name, role, floor_id, model, created) VALUES (?,?,?,?,?)",
                         (name, d["role"], int(d["floor_id"]), d.get("model") or None, time.time()))
            case ["api", "agents", aid, "toggle"]:
                store.ex("UPDATE agents SET enabled = 1 - enabled WHERE id=?", (int(aid),))
            case ["api", "agents", aid, "rename"]:
                name = (d.get("name") or "").strip()
                if not name:
                    raise ValueError("Give the agent a name")
                store.ex("UPDATE agents SET name=? WHERE id=?", (name, int(aid)))
            case ["api", "agents", aid, "model"]:
                store.ex("UPDATE agents SET model=? WHERE id=?", (d.get("model") or None, int(aid)))
            case ["api", "agents", aid, "remove"]:
                if int(aid) in engine.busy:
                    raise ValueError("That agent is working right now. Pause it first.")
                store.ex("DELETE FROM agents WHERE id=?", (int(aid),))
            # --- floors ---
            case ["api", "floors"]:
                if d.get("github"):
                    return {"id": engine.add_github_floor(d["github"], d.get("account") or None)}
                if d.get("path"):
                    return {"id": engine.add_local_floor(d["path"])}
                raise ValueError("Pick a GitHub repo or a local folder")
            case ["api", "floors", fid, "settings"]:
                if "deploy_cmd" in d:
                    cmd = (d["deploy_cmd"] or "").strip() or None
                    store.ex("UPDATE floors SET deploy_cmd=? WHERE id=?", (cmd, int(fid)))
                    # saving a command means "run it after the merge"; clearing it goes back to hand-deploy
                    if cmd:
                        store.ex("UPDATE floors SET deploy_mode='command' WHERE id=?", (int(fid),))
                    else:
                        store.ex("UPDATE floors SET deploy_mode='manual' WHERE id=? AND deploy_mode='command'", (int(fid),))
                if "deploy_mode" in d:
                    if d["deploy_mode"] not in engine.DEPLOY_MODES:
                        raise ValueError("Deploy mode must be manual, command or none")
                    store.ex("UPDATE floors SET deploy_mode=? WHERE id=?", (d["deploy_mode"], int(fid)))
                if "deploy_steps" in d:     # JSON [{"name", "cmd", "when"?}]; "" = none
                    steps = engine.parse_deploy_steps(d["deploy_steps"])
                    store.ex("UPDATE floors SET deploy_steps=? WHERE id=?",
                             (json.dumps(steps, indent=2) if steps else None, int(fid)))
                if "work_path" in d:        # your own working clone of the repo
                    wp = (d["work_path"] or "").strip().strip('"')
                    if wp and not (Path(wp) / ".git").exists():
                        raise ValueError(f"No git repo found at {wp}")
                    store.ex("UPDATE floors SET work_path=? WHERE id=?", (wp or None, int(fid)))
                if "reserved" in d:         # "sql/, ops/, .env" ; "" = nothing reserved ; null = the default
                    raw = d["reserved"]
                    val = None if raw is None else json.dumps([r.strip() for r in str(raw).split(",") if r.strip()])
                    store.ex("UPDATE floors SET reserved=? WHERE id=?", (val, int(fid)))
                if "gh_account" in d:
                    store.ex("UPDATE floors SET gh_account=? WHERE id=?", (d["gh_account"] or None, int(fid)))
                if "claude_account" in d:   # "" = follow the default account
                    if d["claude_account"]:
                        engine.refuse_duplicate_login(claude_accounts(), d["claude_account"])
                    store.ex("UPDATE floors SET claude_account=? WHERE id=?", (d["claude_account"] or None, int(fid)))
                if "report_cfg" in d:       # JSON report settings; "" = no report tasks for this floor
                    raw = (d["report_cfg"] or "").strip()
                    if raw:
                        try:
                            cfg = json.loads(raw)
                        except json.JSONDecodeError as e:
                            raise ValueError(f"Report settings are not valid JSON: {e}")
                        if not isinstance(cfg, dict) or not cfg.get("output_dir"):
                            raise ValueError("Report settings need at least an output_dir")
                        raw = json.dumps(cfg, indent=2)
                    store.ex("UPDATE floors SET report_cfg=? WHERE id=?", (raw or None, int(fid)))
            case ["api", "floors", fid, "connectors", "test"]:   # ✓/✗ per MCP connector
                return engine.test_connectors(int(fid))
            case ["api", "floors", fid, "extras"]:              # add a skill / connector to one floor
                return {"id": store.add_extra(int(fid), d.get("kind"), d.get("name"), d.get("overrides_json"))}
            case ["api", "extras", xid, "update"]:              # {enabled?, overrides_json?}
                store.update_extra(int(xid), d.get("enabled"), d["overrides_json"] if "overrides_json" in d else ...)
            case ["api", "extras", xid, "remove"]:
                store.remove_extra(int(xid))
            case ["api", "floors", fid, "remove"]:
                f = int(fid)
                store.ex("DELETE FROM floor_extras WHERE floor_id=?", (f,))
                store.ex("DELETE FROM agents WHERE floor_id=?", (f,))
                store.ex("DELETE FROM tickets WHERE floor_id=?", (f,))
                store.ex("DELETE FROM floors WHERE id=?", (f,))   # the repo folder itself is left on disk
            # --- accounts ---
            case ["api", "claude", "login"]:                  # sign in the default account
                claude_login(engine.default_claude())
            case ["api", "claude", "accounts"]:               # add another Claude account (e.g. Max)
                acct = engine.add_claude_account(d.get("label"))
                claude_login(acct)
                return {"id": acct}
            case ["api", "claude", acct, "login"]:
                claude_login(acct)
            case ["api", "claude", acct, "logout"]:
                subprocess.run(["claude", "auth", "logout"], capture_output=True, env=engine.claude_env(acct))
                _cache.pop("claude:" + acct, None)
            case ["api", "claude", acct, "default"]:          # floors without their own choice use this
                engine.refuse_duplicate_login(claude_accounts(), acct)
                store.kv_set("claude_default", acct)
            case ["api", "claude", acct, "remove"]:
                if acct == "main":
                    raise ValueError("The main account can't be removed. Sign it out instead.")
                if store.one("SELECT 1 FROM floors WHERE claude_account=?", (acct,)):
                    raise ValueError("Some workspaces use this account. Switch them first.")
                a = store.one("SELECT * FROM claude_accounts WHERE id=?", (acct,))
                if a:
                    subprocess.run(["claude", "auth", "logout"], capture_output=True, env=engine.claude_env(acct))
                    store.ex("DELETE FROM claude_accounts WHERE id=?", (acct,))
                    if engine.default_claude() == acct:
                        store.kv_set("claude_default", "main")
                    shutil.rmtree(a["config_dir"], ignore_errors=True)   # delete its saved login
                _cache.pop("claude:" + acct, None)
            case ["api", "system", "update"]:     # pull the latest A Team from GitHub (+ restart if needed)
                return {"message": engine.self_update()}
            case ["api", "github", "login"]:      # also used to ADD another account
                open_console(["gh", "auth", "login", "--hostname", "github.com", "--web",
                              "--git-protocol", "https", "--skip-ssh-key"])
                _cache.pop("github", None)
            case ["api", "github", "switch"]:     # make an account the default
                engine.gh_switch(d["user"])
                _cache.pop("github", None)
            case ["api", "github", "logout"]:     # remove an account from this computer
                if store.one("SELECT id FROM floors WHERE gh_account=?", (d["user"],)):
                    raise ValueError(f"Some workspaces use @{d['user']}. Switch them to another account first.")
                engine.gh_logout(d["user"])
                _cache.pop("github", None)
            case _:
                raise ValueError("Unknown action")

    def log_message(self, *a):
        pass


class ExclusiveServer(ThreadingHTTPServer):
    """Owns the port alone. The stock server sets SO_REUSEADDR, which on Windows lets a SECOND
    A Team bind the same port and run its own heartbeat beside the first (two copies grabbing
    the same tickets). On Windows: exclusive use; elsewhere reuse is only for TIME_WAIT, so keep it."""
    allow_reuse_address = os.name != "nt"
    daemon_threads = True

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # Windows console defaults to cp1252
    engine.FLOORS_DIR.mkdir(exist_ok=True)
    engine.WORKTREES.mkdir(exist_ok=True)
    store.init()
    engine.seed_report_settings()
    engine.seed_deploy_modes()
    engine.seed_deploy_settings()
    for attempt in range(20):   # after a self-restart the old process may still hold the port briefly
        try:
            httpd = ExclusiveServer(("127.0.0.1", PORT), Handler)
            break
        except OSError:
            time.sleep(0.5)
    else:
        raise SystemExit(f"Port {PORT} is busy")   # another A Team is running: never start a second heartbeat
    # only the copy that owns the port hands out work, so two copies can never grab the same tickets
    threading.Thread(target=engine.heartbeat,
                     args=(lambda acct: claude_status(acct).get("loggedIn", False),), daemon=True).start()
    # fill the account caches now, so the first page load doesn't wait for claude / gh
    threading.Thread(target=lambda: (claude_accounts(), github_account(), self_floor()), daemon=True).start()
    print(f"Office running on http://localhost:{PORT}")
    store.kv_set("app_version", engine.app_version())
    httpd.serve_forever()
