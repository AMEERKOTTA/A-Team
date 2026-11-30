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
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import engine
import store

HERE = Path(__file__).parent
PUBLIC = HERE / "public"
PORT = 8000

# ----------------------------------------------------------------------------
# Accounts: Claude (who the agents run as) and GitHub (for repos + PRs)
# ----------------------------------------------------------------------------
_cache = {}


def cached(key, seconds, fn):
    hit = _cache.get(key)
    if not hit or time.time() - hit[0] > seconds:
        _cache[key] = (time.time(), fn())
    return _cache[key][1]


def claude_account():
    def check():
        p = subprocess.run(["claude", "auth", "status", "--json"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
        try:
            return json.loads(p.stdout)
        except json.JSONDecodeError:
            return {"loggedIn": False}
    return cached("claude", 10, check)


def github_account():
    def check():
        accts = engine.gh_accounts()
        active = next((a["login"] for a in accts if a["active"]), None)
        return {"user": active, "accounts": accts}
    return cached("github", 15, check)


def open_console(args):
    """Open a visible console window (used for logins - you type there, not us)."""
    subprocess.Popen(args, creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))


# ----------------------------------------------------------------------------
# What the dashboard polls
# ----------------------------------------------------------------------------
def state(floor_id):
    floors = store.q("""SELECT f.*,
        (SELECT COUNT(*) FROM tickets t WHERE t.floor_id=f.id AND t.status NOT IN ('done')) AS open_tickets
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
    return {
        "now": time.time(),
        "floors": floors, "agents": agents, "tickets": tickets, "logs": logs,
        "claude": claude_account(), "github": github_account(),
        "plan": store.kv_get("plan_limits"),
    }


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
    status = store.q("SELECT status, COUNT(*) AS n FROM tickets GROUP BY status")
    return {"totals": totals, "days": days, "by_agent": by_agent, "by_floor": by_floor,
            "by_model": by_model, "status": status, "plan": store.kv_get("plan_limits")}


# ----------------------------------------------------------------------------
# HTTP
# ----------------------------------------------------------------------------
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}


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
        if p == "/api/usage":
            return self.send(usage())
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
        d = json.loads(self.rfile.read(n) or "{}")
        parts = urlparse(self.path).path.strip("/").split("/")   # e.g. ["api","tickets","3","deploy"]
        try:
            return self.send(self.route(parts, d) or {"ok": True})
        except (ValueError, engine.StepError) as e:
            return self.send({"error": str(e)}, code=400)

    def route(self, parts, d):
        match parts:
            # --- tickets ---
            case ["api", "tickets"]:
                text = (d.get("text") or "").strip()
                if not text:
                    raise ValueError("Write a task first")
                now = time.time()
                tid = store.ex("INSERT INTO tickets (floor_id, text, created, updated) VALUES (?,?,?,?)",
                               (int(d["floor_id"]), text, now, now))
                store.log({"id": tid, "floor_id": int(d["floor_id"])}, "me", f'You: "{text}"')
                return {"id": tid}
            case ["api", "tickets", tid, "deploy"]:
                threading.Thread(target=engine.deploy, args=(int(tid),), daemon=True).start()
            case ["api", "tickets", tid, "retry"]:
                store.ex("UPDATE tickets SET status='todo', attempts=0 WHERE id=? AND status='failed'", (int(tid),))
            case ["api", "tickets", tid, "delete"]:
                store.ex("DELETE FROM tickets WHERE id=? AND status IN ('todo','failed','done')", (int(tid),))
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
                    store.ex("UPDATE floors SET deploy_cmd=? WHERE id=?", ((d["deploy_cmd"] or "").strip() or None, int(fid)))
                if "gh_account" in d:
                    store.ex("UPDATE floors SET gh_account=? WHERE id=?", (d["gh_account"] or None, int(fid)))
            case ["api", "floors", fid, "remove"]:
                f = int(fid)
                store.ex("DELETE FROM agents WHERE floor_id=?", (f,))
                store.ex("DELETE FROM tickets WHERE floor_id=?", (f,))
                store.ex("DELETE FROM floors WHERE id=?", (f,))   # the repo folder itself is left on disk
            # --- accounts ---
            case ["api", "claude", "login"]:
                open_console(["claude", "auth", "login", "--claudeai"])
                _cache.pop("claude", None)
            case ["api", "claude", "logout"]:
                subprocess.run(["claude", "auth", "logout"], capture_output=True)
                _cache.pop("claude", None)
            case ["api", "github", "login"]:      # also used to ADD another account
                open_console(["gh", "auth", "login", "--hostname", "github.com", "--web",
                              "--git-protocol", "https", "--skip-ssh-key"])
                _cache.pop("github", None)
            case ["api", "github", "switch"]:     # make an account the default
                engine.gh_switch(d["user"])
                _cache.pop("github", None)
            case ["api", "github", "logout"]:     # remove an account from this computer
                if store.one("SELECT id FROM floors WHERE gh_account=?", (d["user"],)):
                    raise ValueError(f"Some floors use @{d['user']}. Switch them to another account first.")
                engine.gh_logout(d["user"])
                _cache.pop("github", None)
            case _:
                raise ValueError("Unknown action")

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")   # Windows console defaults to cp1252
    engine.FLOORS_DIR.mkdir(exist_ok=True)
    engine.WORKTREES.mkdir(exist_ok=True)
    store.init()
    threading.Thread(target=engine.heartbeat,
                     args=(lambda: claude_account().get("loggedIn", False),), daemon=True).start()
    print(f"A Team running on http://localhost:{PORT}")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
