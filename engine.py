"""
engine.py - where the work happens.

  heartbeat()      every few seconds: give each idle agent a ticket from its floor
  dev_job()        Dev agent: worktree -> Claude edits -> commit -> push/PR
  review_job()     Reviewer agent: reads the diff -> APPROVED / REJECTED
  report_job()     Report task: preflight -> Claude writes a file to the output folder (no git)
  deploy()         only when YOU press Deploy: merge (+ optional deploy command)
  run_claude()     runs headless Claude Code and records tokens/cost per run
  GitHub helpers   connect repos as new floors
"""

import base64
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import quote

import store
from store import log, update_ticket

HERE = Path(__file__).parent
FLOORS_DIR = HERE / "floors"
WORKTREES = HERE / "worktrees"
ATTACHMENTS = HERE / "attachments"   # files you attach to a ticket: attachments/<ticket id>/<name>
ATTACH_MARK = "\n\nATTACHMENTS (read these files with the Read tool):\n"
MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
HEARTBEAT_SECONDS = 3
MAX_ATTEMPTS = 2
CONFLICT_PREFIX = "Rebasing onto main hit a conflict"
CLAUDE_TIMEOUT = 20 * 60   # seconds a single Claude run may take before we stop it

# What each role is allowed to do. Dev can edit files and run tests/git inspection only;
# Reviewer can only read. "ask" = answering your questions: read the repo + look things up
# on the web, never edit.
TOOLS = {"dev": "Read,Edit,Write,Glob,Grep,"
                "Bash(npm test:*),Bash(npm run:*),Bash(python -m pytest:*),"
                "Bash(python -m unittest:*),Bash(git status:*),Bash(git diff:*)",
         "reviewer": "Read,Glob,Grep",
         "ask": "Read,Glob,Grep,WebSearch,WebFetch"}

# Live, in-memory view of who is doing what (shown on the Team page)
busy = {}            # agent_id -> {"ticket": id, "since": ts, "activity": "Editing app.js"}
_git_locks = {}      # floor_id -> Lock (git doesn't like two worktree/merge ops at once)


def git_lock(floor_id):
    return _git_locks.setdefault(floor_id, threading.Lock())


class StepError(Exception):
    pass


# ----------------------------------------------------------------------------
# GitHub accounts: you can be signed in to several. Each floor picks one.
# We pass that account's token via GH_TOKEN, and make git ask `gh` for
# credentials, so pushes/PRs go out as the right account.
# ----------------------------------------------------------------------------
_tokens = {}
GIT_REMOTE_OPS = {"push", "pull", "fetch", "clone", "ls-remote"}
GIT_VIA_GH = ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"]


def gh_token(login):
    if login not in _tokens:
        p = subprocess.run(["gh", "auth", "token", "--user", login], capture_output=True, text=True)
        if p.returncode != 0:
            raise StepError(f"GitHub account @{login} is not signed in on this computer")
        _tokens[login] = p.stdout.strip()
    return _tokens[login]


def gh_env(login):
    if not login:
        return None
    env = dict(os.environ)
    env["GH_TOKEN"] = gh_token(login)
    return env


def sh(args, cwd, ticket=None, agent_id=None, show=True, stdin=None, account=None):
    """Run a command. `account` = GitHub login to act as (for git push/pull/clone and gh)."""
    if show and ticket:
        log(ticket, "cmd", "$ " + " ".join(str(a) for a in args) + (f"   (as @{account})" if account else ""), agent_id)
    args = [str(a) for a in args]
    if account and args[0] == "git" and len(args) > 1 and args[1] in GIT_REMOTE_OPS:
        args = ["git"] + GIT_VIA_GH + args[1:]
    p = subprocess.run(args, cwd=cwd, input=stdin, capture_output=True, env=gh_env(account),
                       text=True, encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise StepError(f"{args[0]} {args[1] if len(args) > 1 else ''} failed: "
                        f"{(p.stderr or p.stdout).strip()[:600]}")
    return p.stdout.strip()


# ----------------------------------------------------------------------------
# Claude: one fresh headless session per call, streamed so we can show progress
# ----------------------------------------------------------------------------
def _describe_tool(name, inp):
    path = inp.get("file_path") or inp.get("path") or ""
    short = Path(path).name if path else ""
    return {
        "Read": f"Reading {short}", "Edit": f"Editing {short}", "Write": f"Writing {short}",
        "MultiEdit": f"Editing {short}", "Glob": f"Finding files {inp.get('pattern', '')}",
        "Grep": f"Searching for '{inp.get('pattern', '')}'",
        "Bash": f"Running {str(inp.get('command', ''))[:60]}",
        "PowerShell": f"Running {str(inp.get('command', ''))[:60]}",
    }.get(name, f"Using {name}")


# ----------------------------------------------------------------------------
# Claude accounts: several logins (e.g. Pro + Max). Each one lives in its own
# config folder; we point the CLI at it with CLAUDE_CONFIG_DIR.
# Folders live in your home dir (never in the repo) because they hold login tokens.
# ----------------------------------------------------------------------------
CLAUDE_PROFILES = Path.home() / ".a-team" / "claude-accounts"


def claude_accounts():
    return store.q("SELECT * FROM claude_accounts ORDER BY created")


def default_claude():
    return store.kv_get("claude_default") or "main"


def floor_claude(floor_id):
    """The Claude account a floor's agents run as (the floor's choice, else the default)."""
    f = store.one("SELECT claude_account FROM floors WHERE id=?", (floor_id,))
    acct = (f or {}).get("claude_account") or default_claude()
    return acct if store.one("SELECT 1 FROM claude_accounts WHERE id=?", (acct,)) else "main"


def claude_env(account_id):
    a = store.one("SELECT * FROM claude_accounts WHERE id=?", (account_id,))
    env = dict(os.environ)
    if a and a["config_dir"]:
        env["CLAUDE_CONFIG_DIR"] = a["config_dir"]
    else:
        env.pop("CLAUDE_CONFIG_DIR", None)
    return env


def claude_status(account_id):
    p = subprocess.run(["claude", "auth", "status", "--json"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=claude_env(account_id))
    try:
        return json.loads(p.stdout)
    except json.JSONDecodeError:
        return {"loggedIn": False}


# ----------------------------------------------------------------------------
# Agent sessions: every agent run is a real Claude Code session. They run headless (claude -p), so
# they have no window; these let the owner read one (live, too) or continue it in a terminal.
# ----------------------------------------------------------------------------
SESSION_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def account_dir(account_id):
    a = store.one("SELECT config_dir FROM claude_accounts WHERE id=?", (account_id,))
    return Path(a["config_dir"]) if a and a["config_dir"] else Path.home() / ".claude"


def ticket_sessions(ticket):
    """The Claude sessions behind a ticket, oldest first: one per agent run, plus the one running now."""
    rows = store.q("""SELECT r.session_id, r.role, r.started, r.ok, r.cwd, r.claude_account AS account,
                      a.name AS agent FROM runs r LEFT JOIN agents a ON a.id=r.agent_id
                      WHERE r.ticket_id=? AND r.session_id IS NOT NULL ORDER BY r.id""", (ticket["id"],))
    out, seen = [], set()
    for r in rows:   # a dev resumes its session on a second attempt: same session, keep the latest run
        if r["session_id"] in seen:
            out = [x for x in out if x["session_id"] != r["session_id"]]
        seen.add(r["session_id"])
        out.append(dict(r, live=False))
    if not out and ticket.get("session_id"):   # runs from before sessions were recorded
        out.append({"session_id": ticket["session_id"], "role": "dev", "started": ticket.get("created"),
                    "ok": 1, "cwd": str(worktree_path(ticket)), "account": floor_claude(ticket["floor_id"]),
                    "agent": None, "live": False})
    for aid, b in list(busy.items()):
        if b.get("ticket") == ticket["id"] and b.get("session_id"):
            out = [x for x in out if x["session_id"] != b["session_id"]]
            a = store.one("SELECT name FROM agents WHERE id=?", (aid,))
            out.append({"session_id": b["session_id"], "role": b.get("role"), "started": b.get("since"), "ok": None,
                        "cwd": b.get("cwd"), "account": b.get("account"), "agent": a and a["name"], "live": True})
    return out


def session_file(session_id, account_id):
    """The session's transcript: <account's config dir>/projects/<folder>/<id>.jsonl."""
    if not SESSION_ID.match(session_id or ""):
        raise ValueError("Not a session id")
    for base in [account_dir(account_id)] + [account_dir(a["id"]) for a in claude_accounts()]:
        hit = next((base / "projects").glob(f"*/{session_id}.jsonl"), None) if (base / "projects").is_dir() else None
        if hit:
            return hit
    return None


def _clip(text, n):
    text = str(text or "")
    return text if len(text) <= n else text[:n] + f"\n… ({len(text) - n:,} more characters)"


def read_session(path):
    """The conversation as items the dashboard can show: the prompt, Claude's words, each tool it used
    and what came back. Thinking and bookkeeping lines are left out."""
    items = []
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            d = json.loads(line)
        except json.JSONDecodeError:
            continue
        if d.get("type") not in ("user", "assistant") or d.get("isSidechain"):
            continue
        content, ts = (d.get("message") or {}).get("content"), d.get("timestamp")
        if isinstance(content, str):
            items.append({"kind": "prompt" if d["type"] == "user" else "text", "text": _clip(content, 20000), "ts": ts})
            continue
        for c in content or []:
            k = c.get("type")
            if k == "text" and c.get("text", "").strip():
                items.append({"kind": "prompt" if d["type"] == "user" else "text", "text": _clip(c["text"], 20000), "ts": ts})
            elif k == "tool_use":
                items.append({"kind": "tool", "name": c.get("name"), "text": _describe_tool(c.get("name"), c.get("input") or {}),
                              "input": _clip(json.dumps(c.get("input") or {}, indent=1, ensure_ascii=False), 4000), "ts": ts})
            elif k == "tool_result":
                body = c.get("content")
                if isinstance(body, list):
                    body = "\n".join(x.get("text", "") for x in body if isinstance(x, dict))
                items.append({"kind": "result", "error": bool(c.get("is_error")), "text": _clip(body, 3000), "ts": ts})
    return items


def open_session(ticket, session_id):
    """Open a terminal that continues this session (claude --resume), as the account it ran as."""
    s = next((x for x in ticket_sessions(ticket) if x["session_id"] == session_id), None)
    if not s:
        raise ValueError("That session doesn't belong to this ticket")
    if s["live"]:
        raise StepError("An agent is still working in this session. Read it here; open it once the agent is done.")
    cwd = Path(s["cwd"] or "")
    if not s["cwd"] or not cwd.is_dir():
        raise StepError("The agent's folder is gone (its work was merged), so Claude can't continue this session. "
                        "You can still read the whole conversation here.")
    subprocess.Popen(["cmd", "/k", "claude", "--resume", session_id] if sys.platform == "win32"
                     else ["claude", "--resume", session_id], cwd=str(cwd), env=claude_env(s["account"] or "main"),
                     creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))


# ----------------------------------------------------------------------------
# Phone notifications through ntfy (https://ntfy.sh): subscribe to the topic in the ntfy app
# ----------------------------------------------------------------------------
NTFY_EVENTS = {   # status -> (what the phone says, tags, priority)
    "awaiting_deploy":      ("approved, ready to deploy", "white_check_mark", 3),
    "awaiting_hand_deploy": ("merged, run the deploy steps", "package", 3),
    "done":                 ("shipped", "rocket", 2),
    "failed":               ("failed", "x", 4),
    "blocked":              ("blocked, needs you", "no_entry", 4),
    "answered":             ("R&D answered", "speech_balloon", 3),
    "delivered":            ("report delivered", "page_facing_up", 3),
    "release_ready":        ("release ready to merge", "twisted_rightwards_arrows", 3),
}


def ntfy_config():
    c = store.kv_get("ntfy") or {}
    return {"server": (c.get("server") or "https://ntfy.sh").rstrip("/"), "topic": c.get("topic") or "",
            "events": c.get("events") if isinstance(c.get("events"), list) else list(NTFY_EVENTS)}


def ntfy_send(title, message, tags="", priority=3, cfg=None, wait=False):
    """POST to the topic. In the background unless wait=True (the Test button wants to know)."""
    cfg = cfg or ntfy_config()
    if not cfg["topic"]:
        if wait:
            raise ValueError("Set a topic first")
        return

    def send():
        import urllib.request
        # JSON publishing (POST to the server root): titles in any language, no header encoding trouble
        body = json.dumps({"topic": cfg["topic"], "title": title, "message": message or title,
                           "tags": [t for t in tags.split(",") if t], "priority": priority}).encode("utf-8")
        req = urllib.request.Request(cfg["server"], data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status
    if wait:
        return send()
    threading.Thread(target=lambda: _quiet(send), daemon=True).start()


def _quiet(fn):
    try:
        fn()
    except Exception as e:
        print("ntfy:", e)


def ntfy_message(ticket, event):
    """(title, message, tags, priority) for a ticket that reached `event`, or None if it isn't sent."""
    if event not in NTFY_EVENTS or event not in ntfy_config()["events"]:
        return None
    what, tags, prio = NTFY_EVENTS[event]
    floor = store.one("SELECT name FROM floors WHERE id=?", (ticket["floor_id"],))
    ref = f"R-{ticket['batch_id']}" if event == "release_ready" else f"T-{ticket['id']}"
    body = " ".join((ticket.get("text") or "").split())[:180]
    if event in ("failed", "blocked") and ticket.get("feedback"):
        body += "\n\n" + " ".join(ticket["feedback"].split())[:300]
    return f"{floor['name'] if floor else 'Office'} · {ref} {what}", body, tags, prio


def notify_status(tid, old, new):
    """store.on_status: a ticket changed status; tell the phone if it's one of the chosen events."""
    t = store.one("SELECT * FROM tickets WHERE id=?", (tid,))
    if not t:
        return
    if new == "batched" and t.get("batch_id") and release_info(t["batch_id"])["ready"]:
        new = "release_ready"
    if new == "done" and old == "deploying" and t.get("batch_id"):   # a release ships as one: say it once
        first = store.one("SELECT MIN(id) AS i FROM tickets WHERE batch_id=? AND kind='task'", (t["batch_id"],))
        if first and first["i"] != tid:
            return
    msg = ntfy_message(t, new)
    if msg:
        ntfy_send(*msg)


store.on_status = notify_status


def mark_duplicate_logins(accounts):
    """Each Claude slot is a separate config folder, so the same email can be signed into two of them
    (it happened: 'Main' and 'ameer.kotta@mbal.ae' were one login). That adds no usage - both draw from
    one plan - and only confuses. The first slot with an email keeps it (Main first, then oldest);
    later ones get duplicate_of = {id, label} of that slot."""
    first = {}
    for a in sorted(accounts, key=lambda a: not a.get("builtin")):   # stable: Main, then the rest in order
        email = (a.get("email") or "").strip().lower() if a.get("loggedIn") else ""
        a["duplicate_of"] = None
        if not email:
            continue
        if email in first:
            a["duplicate_of"] = {"id": first[email]["id"], "label": first[email]["label"]}
        else:
            first[email] = a
    return accounts


def refuse_duplicate_login(accounts, account_id):
    """Raise if this slot is signed in with an email another slot already has (see mark_duplicate_logins)."""
    a = next((x for x in mark_duplicate_logins(accounts) if x["id"] == account_id), None)
    if a and a["duplicate_of"]:
        raise ValueError(f"{a['label']} is the same login as {a['duplicate_of']['label']} ({a['email']}). "
                         f"Use {a['duplicate_of']['label']}, and remove this one.")


def add_claude_account(label):
    label = (label or "").strip()[:40]
    if not label:
        raise ValueError("Give the account a name, e.g. Max")
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-") or "account"
    base, n = slug, 2
    while store.one("SELECT 1 FROM claude_accounts WHERE id=?", (slug,)):
        slug, n = f"{base}-{n}", n + 1
    folder = CLAUDE_PROFILES / slug
    folder.mkdir(parents=True, exist_ok=True)
    store.ex("INSERT INTO claude_accounts (id, label, config_dir, created) VALUES (?,?,?,?)",
             (slug, label, str(folder), time.time()))
    return slug


# ----------------------------------------------------------------------------
# Connectors (MCP servers): the floor's repo .mcp.json + the servers A Team adds
# for it (kv mcp_servers:<floor id>). "Test connectors" asks `claude mcp list`.
# ----------------------------------------------------------------------------
_MCP_LINE = re.compile(r"^(.+?): (.*) - ([✓✗!⚠])\s*(.*)$")


def mcp_config(floor_id):
    """The generated MCP config for a floor: {"mcpServers": {...}}."""
    servers = {}
    f = store.one("SELECT path FROM floors WHERE id=?", (floor_id,))
    repo_cfg = Path(f["path"]) / ".mcp.json" if f and f["path"] else None
    if repo_cfg and repo_cfg.is_file():
        try:
            servers.update(json.loads(repo_cfg.read_text(encoding="utf-8")).get("mcpServers") or {})
        except (json.JSONDecodeError, OSError, AttributeError):
            pass
    servers.update(store.kv_get(f"mcp_servers:{floor_id}") or {})
    return {"mcpServers": servers}


def parse_mcp_list(out):
    """`claude mcp list` output -> [{name, target, ok, status}] (one per connector line)."""
    rows = []
    for line in (out or "").splitlines():
        m = _MCP_LINE.match(line.strip())
        if m:
            name, target, mark, status = m.groups()
            rows.append({"name": name, "target": target, "ok": mark == "✓", "status": status.strip()})
    return rows


def test_connectors(floor_id):
    """Run `claude mcp list` as the floor's Claude account, with its generated MCP config."""
    with tempfile.TemporaryDirectory(prefix="a-team-mcp-") as d:
        (Path(d) / ".mcp.json").write_text(json.dumps(mcp_config(floor_id), indent=2), encoding="utf-8")
        try:
            p = subprocess.run(["claude", "mcp", "list"], cwd=d, capture_output=True, text=True, timeout=120,
                               encoding="utf-8", errors="replace", env=claude_env(floor_claude(floor_id)))
        except subprocess.TimeoutExpired:
            raise StepError("claude mcp list took longer than 2 min")
    rows = parse_mcp_list(p.stdout)
    if p.returncode != 0 and not rows:
        raise StepError("claude mcp list failed: " + (p.stderr or p.stdout).strip()[:600])
    return {"connectors": rows, "tested": time.time()}


def run_claude(ticket, agent, prompt, cwd, role=None, resume=None, meta=None, timeout=CLAUDE_TIMEOUT,
               tools=None, add_dirs=(), disallowed=None):
    """role: overrides the agent's role (e.g. 'ask' = read-only).
    resume: a previous Claude session id, so the agent remembers the conversation.
    meta: dict that receives {'session_id': ...}.
    timeout: seconds before Claude is killed and StepError is raised.
    tools / add_dirs / disallowed: override the role's allowed tools, add folders, forbid tools (report tasks)."""
    role = role or agent["role"]
    tools = tools or TOOLS[role]
    args = ["claude", "-p", "--output-format", "stream-json", "--verbose",
            "--permission-mode", "default" if role == "ask" else "acceptEdits", "--allowedTools", tools]
    if disallowed:
        args += ["--disallowedTools", disallowed]
    if agent.get("model"):
        args += ["--model", agent["model"]]
    if resume:
        args += ["--resume", resume]
    for d in ([ATTACHMENTS] if ATTACHMENTS.is_dir() else []) + list(add_dirs):   # folders outside the repo
        args += ["--add-dir", str(d)]
    acct = floor_claude(ticket["floor_id"])
    log(ticket, "cmd", f"$ claude -p <prompt> --model {agent.get('model') or 'default'} "
                       f"--allowedTools {tools}" + (" --resume <session>" if resume else "")
                       + f"   (Claude account: {acct})", agent["id"])
    agent = dict(agent, role=role)
    meta = meta if meta is not None else {}
    meta["account"] = acct
    meta["cwd"] = str(cwd)

    started = time.time()
    p = subprocess.Popen(args, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=claude_env(acct),
                         stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    p.stdin.write(prompt)
    p.stdin.close()

    # Kill Claude if it runs too long; reading stdout then ends and we raise below
    timed_out = threading.Event()
    def _on_timeout():
        timed_out.set()
        _kill_tree(p)
    timer = threading.Timer(timeout, _on_timeout)
    timer.daemon = True
    timer.start()

    result, model, other = None, agent.get("model"), []
    try:
        result, model = _read_stream(p, ticket, agent, model, other, meta)
    finally:
        timer.cancel()
        if p.poll() is None:
            _kill_tree(p)      # never leave an orphan Claude running if something broke
    p.wait()
    if timed_out.is_set():
        # Keep the session: the dev's half-done edits stay in the worktree, and ↻ Retry resumes this
        # session (dev_job reads tickets.session_id) so the agent remembers what it was doing.
        # Only a developer's: a reviewer's session must never become the session a retry resumes.
        sid = meta.get("session_id")
        if sid:
            try:
                _record_run(ticket, agent, None, model, started, other, acct, meta)
            except Exception:
                pass
            if role == "dev" and ticket.get("id"):
                update_ticket(ticket["id"], session_id=sid)
        raise StepError(f"Claude ran longer than {timeout / 60:g} min and was stopped")
    return _record_run(ticket, agent, result, model, started, other, acct, meta)


def _kill_tree(p):
    """Kill a process and its children (so nothing keeps the output pipe open)."""
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
    if p.poll() is None:
        p.kill()


def _read_stream(p, ticket, agent, model, other, meta):
    result = None
    for line in p.stdout:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            other.append(line.strip())
            continue
        t = ev.get("type")
        if ev.get("session_id"):
            meta["session_id"] = ev["session_id"]
            b = busy.get(agent["id"])
            if b is not None and b.get("session_id") != ev["session_id"]:   # the card's 💬 Session can show it live
                b.update(session_id=ev["session_id"], account=meta.get("account"), cwd=meta.get("cwd"),
                         role=agent["role"])
        if t == "system" and ev.get("subtype") == "init":
            model = ev.get("model", model)
        elif t == "assistant":
            for block in ev.get("message", {}).get("content", []):
                if block.get("type") == "tool_use":
                    what = _describe_tool(block.get("name"), block.get("input") or {})
                    busy.get(agent["id"], {})["activity"] = what
                    log(ticket, "ai", f"{agent['name']} › {what}", agent["id"])
        elif t == "rate_limit_event":
            info = ev.get("rate_limit_info") or {}
            info["seen"] = time.time()
            store.kv_set(f"plan_limits:{meta.get('account', 'main')}", info)   # limits are per account
        elif t == "result":
            result = ev
    return result, model


def _record_run(ticket, agent, result, model, started, other, acct, meta=None):
    meta = meta or {}
    if result is None:
        if meta.get("session_id"):   # it still left a session worth reading (why did it stop?)
            store.ex("""INSERT INTO runs (ticket_id, agent_id, floor_id, role, model, claude_account, started,
                        duration_ms, ok, session_id, cwd) VALUES (?,?,?,?,?,?,?,?,0,?,?)""",
                     (ticket["id"], agent["id"], ticket["floor_id"], agent["role"], model, acct, started,
                      int((time.time() - started) * 1000), meta["session_id"], meta.get("cwd")))
        raise StepError("Claude gave no result: " + " ".join(other)[-600:])

    u = result.get("usage") or {}
    store.ex("""INSERT INTO runs (ticket_id, agent_id, floor_id, role, model, claude_account, started, duration_ms,
                input_tokens, output_tokens, cache_read, cache_write, cost_usd, ok, session_id, cwd)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
             (ticket["id"], agent["id"], ticket["floor_id"], agent["role"], model, acct, started,
              result.get("duration_ms") or int((time.time() - started) * 1000),
              u.get("input_tokens", 0), u.get("output_tokens", 0),
              u.get("cache_read_input_tokens", 0), u.get("cache_creation_input_tokens", 0),
              result.get("total_cost_usd") or 0, 0 if result.get("is_error") else 1,
              meta.get("session_id") or result.get("session_id"), meta.get("cwd")))
    if result.get("is_error"):
        raise StepError("Claude error: " + str(result.get("result"))[:600])
    return (result.get("result") or "").strip()


# ----------------------------------------------------------------------------
# Git worktrees: every ticket gets its own folder + branch
# ----------------------------------------------------------------------------
def worktree_path(ticket):
    if ticket.get("batch_id"):   # a release's tickets share one worktree (they run one after another)
        return WORKTREES / f"floor-{ticket['floor_id']}" / f"R-{ticket['batch_id']}"
    return WORKTREES / f"floor-{ticket['floor_id']}" / f"T-{ticket['id']}"


def ensure_worktree(floor, ticket, agent_id):
    wt = worktree_path(ticket)
    if wt.exists():
        return wt
    wt.parent.mkdir(parents=True, exist_ok=True)
    branch = ticket["branch"] or f"agent/t-{ticket['id']}"
    with git_lock(floor["id"]):
        sh(["git", "worktree", "prune"], floor["path"], show=False)
        exists = subprocess.run(["git", "rev-parse", "--verify", "--quiet", branch],
                                cwd=floor["path"], capture_output=True).returncode == 0
        if exists:
            sh(["git", "worktree", "add", wt, branch], floor["path"], ticket, agent_id)
        else:
            if floor["github"]:
                sh(["git", "pull", "--ff-only"], floor["path"], ticket, agent_id, account=floor["gh_account"])
            sh(["git", "worktree", "add", wt, "-b", branch, floor["main_branch"]],
               floor["path"], ticket, agent_id)
    update_ticket(ticket["id"], branch=branch)
    ticket["branch"] = branch
    return wt


def remove_worktree(floor, ticket):
    wt = worktree_path(ticket)
    if wt.exists():
        with git_lock(floor["id"]):
            subprocess.run(["git", "worktree", "remove", "--force", str(wt)],
                           cwd=floor["path"], capture_output=True)


def run_test_suite(wt):
    """Run the repo's tests (npm test, pytest or unittest, whichever is present).
    Returns (passed, summary): summary is the pass line, or the failing output."""
    wt = Path(wt)
    try:
        cmd = {"npm test": [shutil.which("npm") or "npm", "test", "--silent"],
               "pytest": [sys.executable, "-m", "pytest", "-q"],
               "unittest": [sys.executable, "-m", "unittest", "discover", "-s", "tests"]}.get(test_runner(wt))
        if not cmd or (cmd[2] == "unittest" and not (wt / "tests").is_dir()):
            return True, "No test suite found."
        p = subprocess.run(cmd, cwd=wt, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=600)
    except subprocess.TimeoutExpired:
        return False, "FAILED: tests timed out after 600s"
    except Exception as e:
        return False, f"FAILED: could not run tests: {e}"
    out = (p.stdout + p.stderr).strip()
    if p.returncode == 0:
        return True, "PASSED: " + (out.splitlines()[-1] if out else "all tests passed")
    return False, f"FAILED (exit {p.returncode}):\n{out[-4000:]}"


def test_runner(wt):
    """Which suite run_test_suite would run: 'npm test', 'pytest', 'unittest' or None."""
    wt = Path(wt)
    pkg = wt / "package.json"
    try:
        if pkg.exists() and (json.loads(pkg.read_text(encoding="utf-8")).get("scripts") or {}).get("test"):
            return "npm test"
    except (ValueError, OSError):
        pass
    if any(wt.glob("test*/**/*.py")) or any(wt.glob("**/test_*.py")):
        return "pytest" if subprocess.run([sys.executable, "-c", "import pytest"],
                                          capture_output=True).returncode == 0 else "unittest"
    return "unittest" if (wt / "tests").is_dir() else None


# Changed files that tests can't "cover" anyway (docs, data, images...) don't count either way.
NON_CODE = (".md", ".txt", ".rst", ".csv", ".json", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".lock",
            ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico", ".gitignore", ".gitattributes")
TEST_NAME = re.compile(r"(^|/)(tests?/|test_[^/]*$|[^/]*_test\.\w+$|[^/]*\.(test|spec)\.\w+$)")


def _test_texts(wt):
    """The source of every tracked test file in the worktree (lower-cased), to see what they reference."""
    out = []
    p = subprocess.run(["git", "ls-files"], cwd=wt, capture_output=True, text=True, encoding="utf-8", errors="replace")
    for rel in p.stdout.splitlines():
        if TEST_NAME.search(rel) and rel.endswith((".py", ".js", ".ts", ".mjs", ".cjs", ".jsx", ".tsx")):
            try:
                out.append((Path(wt) / rel).read_text(encoding="utf-8", errors="replace").lower())
            except OSError:
                pass
    return out


def _reached(f, texts):
    """Does any test file reference changed file f? Python: its module (app.dsr) or an import of its
    name (import dsr / from app import dsr). Anything else (JS, HTML, SQL...): its file name."""
    p = PurePosixPath(f.lower())
    if p.suffix == ".py":
        module, stem = ".".join(p.with_suffix("").parts), re.escape(p.stem)
        pat = re.compile(rf"{re.escape(module)}\b|\bimport\s+[\w., ]*\b{stem}\b|\bfrom\s+{stem}\b")
        return any(pat.search(t) for t in texts)
    return any(p.name in t for t in texts)


def test_coverage(wt, files):
    """(covered, counted): how many changed code files the test suite can reach at all. A file counts as
    reachable if it is a test itself, or a test file references it (see _reached)."""
    code = [f for f in files if not f.lower().endswith(NON_CODE)]
    texts = _test_texts(wt)
    covered = sum(1 for f in code if TEST_NAME.search(f) or _reached(f, texts))
    return covered, len(code)


def save_test_result(ticket, wt, passed, summary, files):
    """Store the test outcome on the ticket with what it actually covered. Passing tests that reach
    none of the changed code are 'uncovered' (amber on the card), not a green tick."""
    runner = test_runner(wt)
    if not runner or summary.startswith("No test suite"):
        update_ticket(ticket["id"], tests=None, tests_note="no test suite")
        return
    covered, counted = test_coverage(wt, files)
    note = f"{runner} · {covered} of {counted} changed file{'s' if counted != 1 else ''} covered" if counted \
        else f"{runner} · no code files changed"
    status = "failed" if not passed else "uncovered" if counted and not covered else "passed"
    update_ticket(ticket["id"], tests=status, tests_note=note)


# git's automatic housekeeping (gc --auto, maintenance) runs at the end of a rebase and prunes old
# .git/worktrees/* folders. In OneDrive those are often locked or read-only, the prune fails, and
# `rebase --continue` reports failure after doing its work - leaving the worktree half rebased
# (T-178). Rebases never need housekeeping, so it is switched off for them.
GIT_NO_HOUSEKEEPING = ["-c", "gc.auto=0", "-c", "maintenance.auto=false"]


def git_rebase(wt, *args, env=None):
    return subprocess.run(["git", *GIT_NO_HOUSEKEEPING, "rebase", *args], cwd=wt, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", env=env)


def _git_dir(wt):
    d = Path(subprocess.run(["git", "rev-parse", "--git-dir"], cwd=wt, capture_output=True,
                            text=True, encoding="utf-8", errors="replace").stdout.strip() or ".git")
    return d if d.is_absolute() else Path(wt) / d


def clear_stuck_rebase(wt):
    """A rebase left half done (a crash, a failed --continue, a killed agent) makes every later
    `git rebase` fail with "already a rebase-merge directory", so Retry can never work. Abort it -
    the branch goes back to where it was before that rebase, and the next rebase starts clean.
    If git cannot remove its own state folder (OneDrive marks it read-only), remove it here.
    Returns True when there was one to clear."""
    gd = _git_dir(wt)
    state = [gd / "rebase-merge", gd / "rebase-apply"]
    if not any(d.exists() for d in state):
        return False
    git_rebase(wt, "--abort")
    if any(d.exists() for d in state):
        git_rebase(wt, "--quit")
    for d in state:
        if d.exists():
            shutil.rmtree(d, onerror=lambda fn, path, _: (os.chmod(path, 0o700), fn(path)))
    (gd / "REBASE_HEAD").unlink(missing_ok=True)
    return True


def rebase_on_main(floor, ticket, wt, agent_id=None, keep_conflict=False):
    """Rebase the ticket branch onto main. Returns None if fine, or the conflict output.
    If the branch moved and the floor is on GitHub, force-push it so the PR matches.
    keep_conflict: squash the branch to one commit first and, on conflict, leave the rebase
    stopped with the markers in place and return the list of conflicted files instead."""
    if clear_stuck_rebase(wt):
        log(ticket, "info", "Cleared a rebase an earlier attempt left half done", agent_id)
    before = sh(["git", "rev-parse", "HEAD"], wt, show=False)
    base = floor["main_branch"]
    if floor["github"]:
        sh(["git", "fetch", "origin"], wt, ticket, agent_id, account=floor["gh_account"])
        base = f"origin/{base}"
    if keep_conflict:   # one commit = at most one conflict stop to resolve
        fork = sh(["git", "merge-base", "HEAD", base], wt, show=False)
        if fork != before:
            sh(["git", "reset", "--soft", fork], wt, show=False)
            sh(["git", "commit", "-m", f"T-{ticket['id']}: {ticket['text'][:60]}"], wt, show=False)
    log(ticket, "cmd", f"$ git rebase {base}", agent_id)
    p = git_rebase(wt, base)
    if p.returncode != 0:
        if keep_conflict:
            files = sh(["git", "diff", "--name-only", "--diff-filter=U"], wt, show=False).splitlines()
            if files:
                return files
        git_rebase(wt, "--abort")
        return (p.stdout + p.stderr).strip()[-4000:]
    if floor["github"] and sh(["git", "rev-parse", "HEAD"], wt, show=False) != before:
        sh(["git", "push", "--force-with-lease", "origin", ticket["branch"]], wt, ticket, agent_id,
           account=floor["gh_account"])
    return None


def commits_ahead(floor, wt):
    """How many commits the worktree's branch has that main does not (0 if git can't tell)."""
    base = f"origin/{floor['main_branch']}" if floor["github"] else floor["main_branch"]
    p = subprocess.run(["git", "rev-list", "--count", f"{base}..HEAD"], cwd=wt, capture_output=True,
                       text=True, encoding="utf-8", errors="replace")
    return int(p.stdout.strip()) if p.returncode == 0 and p.stdout.strip().isdigit() else 0


def send_back_conflict(ticket, conflict, agent_id=None):
    feedback = f"{CONFLICT_PREFIX}. Resolve it against the latest main:\n{conflict}"
    if ticket["attempts"] >= MAX_ATTEMPTS:
        update_ticket(ticket["id"], status="failed", feedback=feedback)
        log(ticket, "err", "Conflicts with main too many times. Needs a human.", agent_id)
        return
    update_ticket(ticket["id"], status="todo", feedback=feedback)
    log(ticket, "info", "Rebase conflict with main, sent back to the developers", agent_id)


# No per-ticket token cap. There was one (1.5M) and it stopped T-173 AFTER the work was done and pushed,
# before review, with no way past it but the database. The plan's own 5-hour / 7-day limits are the
# budget; a runaway is stopped by CLAUDE_TIMEOUT per run and MAX_ATTEMPTS per ticket.


def project_notes(repo):
    """Return a "Project notes" prompt header from CLAUDE.md or AGENTS.md in the repo root, or ""."""
    for name in ("CLAUDE.md", "AGENTS.md"):
        f = Path(repo) / name
        if f.is_file():
            text = f.read_text(encoding="utf-8", errors="replace").strip()
            if text:
                return f"Project notes ({name}):\n{text}\n\n"
    return ""


PLATFORM_NOTE = ("\n\nIf something about A Team itself (the platform running you, not this project) got in "
                 "your way, e.g. a tool or permission was denied, a command was missing or the setup was "
                 "wrong, add one line per problem to your final reply: `PLATFORM: <what went wrong>`. "
                 "Leave it out if nothing did.")
PLATFORM_LINE = re.compile(r"^\s*PLATFORM:\s*(.+)$", re.M)


def platform_note(floor):
    """PLATFORM_NOTE for a project's agents; '' on A Team's own workspace (there, it's just the project)."""
    return "" if is_self_floor(floor) else PLATFORM_NOTE


def parse_platform(text):
    """Every `PLATFORM: ...` line in an agent's reply, without ** and duplicates, joined by newlines."""
    found = []
    for m in PLATFORM_LINE.finditer((text or "").replace("**", "")):
        line = m.group(1).strip()
        if line and line not in found:
            found.append(line)
    return "\n".join(found)


def save_platform(ticket, text):
    """Store the PLATFORM: lines of an agent's reply on the ticket (if there are any)."""
    issue = parse_platform(text)
    if issue:
        update_ticket(ticket["id"], platform_issue=issue)


# ----------------------------------------------------------------------------
# The two roles
# ----------------------------------------------------------------------------
def dev_job(agent, ticket):
    floor = store.one("SELECT * FROM floors WHERE id=?", (ticket["floor_id"],))
    aid = agent["id"]
    rebased = conflicted = None
    try:
        update_ticket(ticket["id"], attempts=ticket["attempts"] + 1)
        log(ticket, "info", f"{agent['name']} picked up T-{ticket['id']}", aid)
        wt = ensure_worktree(floor, ticket, aid)
        batch = ticket.get("batch_id")
        if batch and not ticket.get("base_sha"):   # this ticket's own diff starts where the release is now
            ticket["base_sha"] = sh(["git", "rev-parse", "HEAD"], wt, show=False)
            update_ticket(ticket["id"], base_sha=ticket["base_sha"])

        feedback = ticket["feedback"]
        if feedback and feedback.startswith(CONFLICT_PREFIX):
            # rebase first so the conflict is resolved against the latest main, not the old base
            rebased = True
            conflict = rebase_on_main(floor, ticket, wt, aid, keep_conflict=True)
            if isinstance(conflict, list):
                conflicted = conflict
                feedback = (f"{CONFLICT_PREFIX}. A rebase onto the latest main is in progress in this worktree "
                            f"and stopped with conflict markers in these files:\n"
                            + "".join(f"- {f}\n" for f in conflicted)
                            + "Resolve every conflict (remove all <<<<<<< ======= >>>>>>> markers), keeping "
                              "both main's changes and this ticket's intent. Don't run git commands.")
            elif conflict:
                raise StepError(f"Rebase onto main failed:\n{conflict}")
            else:
                feedback = "The branch was rebased onto the latest main cleanly. Check the ticket still works."

        prompt = project_notes(floor["path"]) + (f"You are {agent['name']}, a developer on a small AI team.\n"
                  f"Complete this ticket in the current repository.\n\n"
                  f"TICKET T-{ticket['id']}:\n{ticket['text']}\n")
        if batch:
            prompt += release_note(ticket)
        if conflicted:
            prompt += f"\n{feedback}\n"
        elif feedback:
            prompt += f"\nThe reviewer rejected your previous attempt. Fix this:\n{feedback}\n"
        prompt += ("\nBefore replying, run the project's tests (e.g. `python -m unittest discover -s tests` "
                   "if there is a tests/ folder) and fix any failures.")
        prompt += "\nKeep changes small and focused. When done, reply with a 2-3 line summary of what you changed."
        prompt += reserved_note(floor, ticket["text"])
        prompt += platform_note(floor)

        meta = {}
        summary = None
        if ticket["session_id"]:
            try:   # retry: continue the same Claude session, so it remembers its earlier attempt
                summary = run_claude(ticket, agent, prompt, wt, resume=ticket["session_id"], meta=meta)
            except StepError:
                log(ticket, "info", "Couldn't resume the earlier session. Starting fresh.", aid)
        if summary is None:
            summary = run_claude(ticket, agent, prompt, wt, meta=meta)
        if meta.get("session_id"):
            update_ticket(ticket["id"], session_id=meta["session_id"])
        log(ticket, "ai", f"{agent['name']} › {summary}", aid)
        save_platform(ticket, summary)

        sh(["git", "add", "-A"], wt, show=False)
        if conflicted:
            left = [f for f in conflicted if (Path(wt) / f).is_file()
                    and "<<<<<<< " in (Path(wt) / f).read_text(encoding="utf-8", errors="replace")]
            if left:
                git_rebase(wt, "--abort")
                raise StepError("Conflict markers still left in: " + ", ".join(left))
            p = git_rebase(wt, "--continue", env={**os.environ, "GIT_EDITOR": "true"})
            if p.returncode != 0:
                git_rebase(wt, "--abort")
                raise StepError(f"git rebase --continue failed: {(p.stderr or p.stdout).strip()[:600]}")
            log(ticket, "ok", "Conflicts resolved, rebase onto main finished", aid)
        changed = sh(["git", "status", "--porcelain"], wt, show=False)
        # "No changes" only fails a ticket whose branch holds no work at all. After ↻ Retry the
        # attempts count is back to 0, and a branch that already carries the ticket's commit
        # (rebased by hand, or resolved in an earlier run) rightly needs nothing more (T-178).
        if not changed and ticket["attempts"] == 0 and not commits_ahead(floor, wt):
            raise StepError("The agent made no changes")
        if changed:
            sh(["git", "commit", "-m", f"T-{ticket['id']}: {ticket['text'][:60]}"], wt, ticket, aid)

        passed, tests = run_test_suite(wt)
        try:
            save_test_result(ticket, wt, passed, tests, changed_files(wt, floor))
        except Exception:
            pass   # the badge is informational; never fail the ticket over it
        if not passed:
            feedback = f"Tests failed:\n{tests}"
            if ticket["attempts"] + 1 < MAX_ATTEMPTS:
                update_ticket(ticket["id"], status="todo", feedback=feedback)
                log(ticket, "info", "Tests failed, sent back", aid)
            else:
                update_ticket(ticket["id"], status="failed", feedback=feedback)
                log(ticket, "err", "Tests failed too many times. Needs a human.", aid)
            return

        pr_url = ticket["pr_url"]
        if floor["github"]:
            push = ["git", "push", "-u"] + (["--force-with-lease"] if rebased else []) + ["origin", ticket["branch"]]
            sh(push, wt, ticket, aid, account=floor["gh_account"])
            if not pr_url and not batch:   # a release gets ONE PR, when you release it
                pr_url = sh(["gh", "pr", "create", "--base", floor["main_branch"], "--head", ticket["branch"],
                             "--title", f"T-{ticket['id']}: {ticket['text'][:70]}",
                             "--body", f"{ticket['text'].split(ATTACH_MARK)[0]}\n\n{summary}\n\n_Made by {agent['name']} (A Team)_"],
                            wt, ticket, aid, account=floor["gh_account"]).splitlines()[-1]
                log(ticket, "ok", f"PR opened: {pr_url}", aid)
        update_ticket(ticket["id"], status="review", pr_url=pr_url)
    except Exception as e:
        if conflicted:   # don't leave the worktree stuck mid-rebase
            git_rebase(worktree_path(ticket), "--abort")
        log(ticket, "err", str(e), aid)
        update_ticket(ticket["id"], status="failed")


def parse_verdict(text):
    """Return (approved, feedback) from the reviewer's reply.
    Expects JSON {"verdict": "APPROVED|REJECTED", "issues": [...]} (an optional "platform" key is ignored here);
    falls back to the first-line check."""
    try:
        data = json.loads(text[text.index("{"):text.rindex("}") + 1])
        verdict = str(data["verdict"]).strip().upper()
        if verdict not in ("APPROVED", "REJECTED"):
            raise ValueError(verdict)
        issues = data.get("issues") or []
        if not isinstance(issues, list):
            issues = [issues]
        feedback = "\n".join(f"- {i}" for i in issues) if issues else text
        return verdict == "APPROVED", feedback
    except (ValueError, KeyError, TypeError, AttributeError):
        return text.strip().upper().startswith("APPROVED"), text


def verdict_platform_lines(text):
    """The reviewer's optional JSON "platform" key as `PLATFORM: ...` lines, so parse_platform reads them."""
    try:
        items = json.loads(text[text.index("{"):text.rindex("}") + 1]).get("platform") or []
    except (ValueError, TypeError, AttributeError):
        return ""
    if not isinstance(items, list):
        items = [items]
    return "\n".join(f"PLATFORM: {i}" for i in items if str(i).strip())


RESERVED_DIRS = ("floors", "worktrees", "attachments")


def diff_paths(diff):
    """Paths a unified diff adds or changes (deleted files left out)."""
    found, current = [], None
    for line in diff.splitlines():
        m = re.match(r'diff --git "?a/.*"? "?b/(.*?)"?$', line)
        if m:
            current = m.group(1)
            if current not in found:
                found.append(current)
        elif line.startswith("deleted file mode") and current in found:
            found.remove(current)
    return found


# On a hand-deployed floor these are the owner's decision, not an agent's: a migration is
# irreversible, ops/ deploys the deploy, and .env holds secrets. "dir/" = a folder, else a file-name prefix.
MANUAL_RESERVED = ["sql/", "ops/", ".env"]


def floor_reserved(floor):
    """The paths agents may not change on this floor: its own list if set ([] = opted out),
    otherwise MANUAL_RESERVED on manual floors and nothing elsewhere."""
    raw = (floor or {}).get("reserved")
    if raw is not None:
        try:
            val = json.loads(raw)
            if isinstance(val, list):
                return [str(v) for v in val if str(v).strip()]
        except json.JSONDecodeError:
            pass
    return list(MANUAL_RESERVED) if deploy_mode(floor) == "manual" else []


def _reserved_match(path, rule):
    return path.startswith(rule) if rule.endswith("/") else path.rsplit("/", 1)[-1].startswith(rule)


def floor_reserved_paths(diff, floor, ticket_text):
    """Changed paths under the floor's reserved list, except rules the ticket text itself names."""
    text = (ticket_text or "").split(ATTACH_MARK)[0].lower()
    rules = [r for r in floor_reserved(floor) if r.lower() not in text]
    return [p for p in diff_paths(diff) if any(_reserved_match(p, r) for r in rules)]


def reserved_note(floor, ticket_text=""):
    """The dev prompt's warning about reserved paths (the ones the ticket itself names are left out)."""
    text = (ticket_text or "").split(ATTACH_MARK)[0].lower()
    rules = [r for r in floor_reserved(floor) if r.lower() not in text]
    if not rules:
        return ""
    return ("\nDon't create or change " + ", ".join(rules) + " in this repo: those are the owner's to change "
            "(migrations, deploy scripts, secrets). If the ticket truly needs it, say so in a NEEDS: line instead.")


def reserved_paths(diff):
    """Paths a unified diff adds or changes that belong to A Team's own runtime data:
    first segment floors/, worktrees/ or attachments/, or a file named team.db*.
    Deleting such a file is fine (that's the cleanup)."""
    found, current = [], None
    for line in diff.splitlines():
        m = re.match(r'diff --git "?a/.*"? "?b/(.*?)"?$', line)
        if m:
            current = m.group(1)
            if current not in found:
                found.append(current)
        elif line.startswith("deleted file mode") and current in found:
            found.remove(current)
    return [p for p in found
            if p.split("/")[0].lower() in RESERVED_DIRS or p.rsplit("/", 1)[-1].lower().startswith("team.db")]


def reserved_feedback(paths):
    return ("This change creates files in A Team's own runtime directories, which must never be created "
            "inside a workspace repo (floors/, worktrees/, attachments/ and team.db* are A Team's runtime data):\n"
            + "".join(f"- {p}\n" for p in paths)
            + "Move or remove them. If the ticket text itself asked for such a path, don't silently pick a "
              "different location: reply with a NEEDS: line asking the owner where it should go.")


def floor_reserved_feedback(paths, floor):
    return ("This change touches paths that are reserved on this workspace (" + ", ".join(floor_reserved(floor))
            + "): migrations, deploy scripts and secrets are the owner's decision, not an agent's:\n"
            + "".join(f"- {p}\n" for p in paths)
            + "Undo those changes and do the ticket without them. If it can't be done without them, "
              "reply with a NEEDS: line saying exactly what change is needed there, so the owner can do it "
              "or name the path in the ticket.")


def send_back_reserved(ticket, diff, agent_id=None, floor=None):
    """Fail the ticket back to todo (or failed, once out of attempts) if the diff touches
    A Team's runtime directories, or the floor's own reserved paths. Returns True if it did."""
    paths = reserved_paths(diff)
    feedback, what = reserved_feedback(paths), "A Team's runtime directories"
    if not paths and floor is not None:
        paths = floor_reserved_paths(diff, floor, ticket.get("text"))
        feedback, what = floor_reserved_feedback(paths, floor), "reserved paths"
    if not paths:
        return False
    status = "todo" if ticket["attempts"] < MAX_ATTEMPTS else "failed"
    update_ticket(ticket["id"], status=status, feedback=feedback)
    log(ticket, "err", f"Change touches {what}: " + ", ".join(paths)
        + (". Sent back to the developers." if status == "todo" else ". Needs a human."), agent_id)
    return True


def review_job(agent, ticket):
    floor = store.one("SELECT * FROM floors WHERE id=?", (ticket["floor_id"],))
    aid = agent["id"]
    try:
        log(ticket, "info", f"{agent['name']} is reviewing T-{ticket['id']}", aid)
        wt = ensure_worktree(floor, ticket, aid)
        batch = ticket.get("batch_id")
        if batch:   # release: no rebase now (the whole release rebases once, when you release it)
            diff = sh(["git", "diff", ticket["base_sha"], "HEAD"] if ticket.get("base_sha")
                      else ["git", "diff", f"{ticket_base(floor)}...HEAD"], wt, ticket, aid)
        else:
            conflict = rebase_on_main(floor, ticket, wt, aid)
            if conflict:
                send_back_conflict(ticket, conflict, aid)
                return
            diff = sh(["git", "diff", f"{ticket_base(floor)}...HEAD"], wt, ticket, aid)
        if send_back_reserved(ticket, diff, aid, floor=floor):
            return
        passed, tests = run_test_suite(wt)
        log(ticket, "info", f"Tests: {tests.splitlines()[0]}", aid)
        try:
            save_test_result(ticket, wt, passed, tests, diff_paths(diff))
        except Exception:
            pass   # the badge is informational; never fail the review over it
        if not passed:
            feedback = f"Tests failed after rebasing onto main:\n{tests}"
            if ticket["attempts"] < MAX_ATTEMPTS:
                update_ticket(ticket["id"], status="todo", feedback=feedback)
                log(ticket, "info", "Tests failed after rebase, sent back to the developers", aid)
            else:
                update_ticket(ticket["id"], status="failed", feedback=feedback)
                log(ticket, "err", "Tests failed too many times. Needs a human.", aid)
            return
        prompt = project_notes(floor["path"]) + (f"You are {agent['name']}, the code reviewer on a small AI team.\n"
                  f"Another agent made this change for the ticket below. Check it does what the ticket asks,\n"
                  f"has no obvious bugs, and doesn't touch unrelated code. You may read repo files for context.\n\n"
                  f"TICKET T-{ticket['id']}:\n{ticket['text']}\n\nTEST RESULTS:\n{tests}\n\n"
                  f"DIFF:\n{diff[:60000]}\n\n"
                  f'Reply with ONLY a JSON object, no other text: {{"verdict": "APPROVED" or "REJECTED", '
                  f'"issues": ["short description of each problem", ...]}} (issues empty if approved).')
        if platform_note(floor):
            prompt += (' If something about A Team itself (the platform running you, not this project) got in '
                       'your way, e.g. a tool or permission was denied, add an optional "platform": '
                       '["short description of each such problem"] key to the JSON.')
        verdict = run_claude(ticket, agent, prompt, wt)
        log(ticket, "ai", f"{agent['name']} › {verdict}", aid)
        save_platform(ticket, verdict + "\n" + verdict_platform_lines(verdict))

        approved, feedback = parse_verdict(verdict)
        if approved and batch:
            update_ticket(ticket["id"], status="batched")
            r = release_info(batch)
            log(ticket, "me", f"T-{ticket['id']} approved ({r['approved']} of {r['total']} in R-{batch})."
                + (" The release is ready: press 🚀 Release." if r["ready"] else " Waiting for the rest of the release."), aid)
        elif approved:
            update_ticket(ticket["id"], status="awaiting_deploy")
            log(ticket, "me", f"T-{ticket['id']} approved. Waiting for you to press Deploy.", aid)
        elif ticket["attempts"] < MAX_ATTEMPTS:
            update_ticket(ticket["id"], status="todo", feedback=feedback)
            log(ticket, "info", "Sent back to the developers with the reviewer's notes", aid)
        else:
            update_ticket(ticket["id"], status="failed", feedback=feedback)
            log(ticket, "err", "Rejected too many times. Needs a human.", aid)
    except Exception as e:
        log(ticket, "err", str(e), aid)
        update_ticket(ticket["id"], status="failed")


# ----------------------------------------------------------------------------
# Ask mode: answer a question, never change anything
# ----------------------------------------------------------------------------
ASK_INSTRUCTIONS = """You are {name}, an expert on this project, answering questions from its owner.
You are in READ-ONLY mode: read files and search the web if useful, but never modify anything.
Answer clearly and concretely in Markdown, referring to real files and code where it helps.
Keep it focused: short sections and bullet points, not an essay.

If your answer recommends concrete work, END with a section exactly titled
"## Suggested tasks" containing 1-7 bullet points. Each bullet must be one self-contained
task a developer could do without further context (start with a verb, mention the files)."""


def parse_tasks(text):
    """Pull the bullet list under '## Suggested tasks' out of an answer."""
    m = re.search(r"^#+\s*Suggested tasks\s*$(.*?)(?=^#+\s|\Z)", text, re.M | re.S | re.I)
    if not m:
        return []
    tasks = []
    for line in m.group(1).splitlines():
        b = re.match(r"^\s*(?:[-*]|\d+[.)])\s+(.*\S)", line)
        if b:
            tasks.append(re.sub(r"\*\*(.+?)\*\*", r"\1", b.group(1)).strip())
    return tasks[:7]


def ask_job(agent, ticket):
    floor = store.one("SELECT * FROM floors WHERE id=?", (ticket["floor_id"],))
    aid = agent["id"]
    try:
        msgs = store.q("SELECT * FROM messages WHERE ticket_id=? ORDER BY id", (ticket["id"],))
        question = msgs[-1]["text"] if msgs else ticket["text"]
        log(ticket, "info", f"{agent['name']} is answering: {question[:80]}", aid)
        meta = {}
        intro = ASK_INSTRUCTIONS.format(name=agent["name"]) + platform_note(floor)
        answer = None
        if ticket["session_id"]:
            try:   # follow-up: continue the same Claude session, so it remembers everything
                answer = run_claude(ticket, agent, question, floor["path"], role="ask",
                                    resume=ticket["session_id"], meta=meta)
            except StepError:
                log(ticket, "info", "Couldn't resume the earlier session. Starting fresh with the history.", aid)
        if answer is None:
            history = "\n\n".join(f"{'OWNER' if m['who'] == 'you' else 'YOU'}: {m['text']}" for m in msgs[:-1])
            prompt = intro + (f"\n\nConversation so far:\n{history}" if history else "") + f"\n\nQUESTION:\n{question}"
            answer = run_claude(ticket, agent, prompt, floor["path"], role="ask", meta=meta)

        store.ex("INSERT INTO messages (ticket_id, who, agent_id, text, tasks, ts) VALUES (?,?,?,?,?,?)",
                 (ticket["id"], "agent", aid, answer, json.dumps(parse_tasks(answer)), time.time()))
        save_platform(ticket, answer)
        update_ticket(ticket["id"], status="answered", session_id=meta.get("session_id") or ticket["session_id"])
        log(ticket, "ok", f"{agent['name']} answered T-{ticket['id']}", aid)
    except Exception as e:
        log(ticket, "err", str(e), aid)
        store.ex("INSERT INTO messages (ticket_id, who, agent_id, text, ts) VALUES (?,?,?,?,?)",
                 (ticket["id"], "agent", aid, f"⚠ I couldn't answer that: {e}", time.time()))
        update_ticket(ticket["id"], status="answered")


# ----------------------------------------------------------------------------
# Attachments: any file (image, PDF, doc, zip…) sent with a task / plan / R&D / later
# ----------------------------------------------------------------------------
TEXT_EXTS = {".txt", ".md", ".csv", ".tsv", ".json", ".log", ".xml", ".html", ".htm", ".yml", ".yaml"}


def extract_text(path):
    """The text of a plain-text, .docx, .pptx or .xlsx file, or None if the type isn't supported
    (or the file can't be read)."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext in TEXT_EXTS:
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
    if ext not in (".docx", ".pptx", ".xlsx"):
        return None

    def paras(xml, tag):                           # text of each <tag> paragraph / row, one per line
        root = ET.fromstring(xml)
        lines = []
        for p in root.iter(tag):
            lines.append("".join(t.text or "" for t in p.iter() if t.tag.endswith("}t")))
        return lines

    def num(name):                                 # slide10.xml sorts after slide2.xml
        m = re.search(r"(\d+)\.xml$", name)
        return int(m.group(1)) if m else 0

    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            if ext == ".docx":
                W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
                return "\n".join(paras(z.read("word/document.xml"), W + "p"))
            if ext == ".pptx":
                A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
                slides = sorted((n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), key=num)
                return "\n\n".join("\n".join(paras(z.read(s), A + "p")) for s in slides)
            # .xlsx: shared strings + each sheet's cells, tab-separated per row
            S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
            shared = paras(z.read("xl/sharedStrings.xml"), S + "si") if "xl/sharedStrings.xml" in names else []
            sheets = sorted((n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)), key=num)
            out = []
            for s in sheets:
                rows = []
                for row in ET.fromstring(z.read(s)).iter(S + "row"):
                    cells = []
                    for c in row.iter(S + "c"):
                        v = c.find(S + "v")
                        if c.get("t") == "inlineStr":
                            cells.append("".join(t.text or "" for t in c.iter(S + "t")))
                        elif v is None or v.text is None:
                            cells.append("")
                        elif c.get("t") == "s":
                            i = int(v.text)
                            cells.append(shared[i] if i < len(shared) else "")
                        else:
                            cells.append(v.text)
                    rows.append("\t".join(cells))
                out.append("\n".join(rows))
            return "\n\n".join(out)
    except (OSError, KeyError, ValueError, zipfile.BadZipFile, ET.ParseError):
        return None


def office_sidecar(path):
    """Claude's Read tool can't open .docx/.xlsx/.pptx, so save their text next to them as
    <name>.txt (e.g. report.docx.txt). Returns the sidecar's path, or None (other type / unreadable)."""
    path = Path(path)
    ext = path.suffix.lower()
    if ext not in (".docx", ".xlsx", ".pptx"):
        return None
    try:
        text = docx_text(path) if ext == ".docx" else xlsx_text(path) if ext == ".xlsx" else extract_text(path)
    except Exception:                              # corrupt file: fall back to the simpler reader
        text = extract_text(path)
    if text is None:
        return None
    out = path.with_name(path.name + ".txt")
    out.write_text(text, encoding="utf-8")
    return out


def save_attachments(ticket_id, files):
    """files: [{"name": "spec.pdf", "data": "<base64 or data: URL>"}].
    Saves them under attachments/<ticket_id>/ and returns the text to append to the prompt ('' if none)."""
    if not files:
        return ""
    folder = ATTACHMENTS / str(int(ticket_id))
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for f in files:
        name = re.sub(r"[^\w.\- ]", "_", Path(str(f.get("name") or "file")).name).strip(" .") or "file"
        data = str(f.get("data") or "")
        try:
            raw = base64.b64decode(data.split(",", 1)[1] if data.startswith("data:") else data, validate=True)
        except (ValueError, IndexError):
            raise StepError(f"Couldn't read the attachment {name}")
        if len(raw) > MAX_ATTACHMENT_BYTES:
            raise StepError(f"{name} is too big (max {MAX_ATTACHMENT_BYTES // 1024 // 1024} MB)")
        dest, n = folder / name, 1
        while dest.exists():                       # same name twice: spec.pdf, spec-2.pdf
            n += 1
            dest = folder / f"{Path(name).stem}-{n}{Path(name).suffix}"
        dest.write_bytes(raw)
        paths.append(dest.resolve())
        sidecar = office_sidecar(dest)
        if sidecar:
            paths.append(sidecar.resolve())
    return ATTACH_MARK + "\n".join(f"- {p}" for p in paths)


def copy_attachments(src_id, new_id):
    """Copy attachments/<src_id>/ (office .txt sidecars included) to attachments/<new_id>/ and
    return the attachments section for the new ticket, listing the new paths ('' if none)."""
    src = ATTACHMENTS / str(int(src_id))
    if not src.is_dir() or not any(src.iterdir()):
        return ""
    dest = ATTACHMENTS / str(int(new_id))
    shutil.copytree(src, dest, dirs_exist_ok=True)
    for f in sorted(dest.iterdir()):               # uploaded before sidecars existed: make one now
        if f.is_file() and not f.with_name(f.name + ".txt").exists():
            office_sidecar(f)
    paths = [f.resolve() for f in sorted(dest.iterdir()) if f.is_file()]
    return ATTACH_MARK + "\n".join(f"- {p}" for p in paths)


W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def docx_text(path):
    """Plain text of a .docx (word/document.xml): one line per paragraph,
    one line per table row with its cell texts joined by ' | '."""
    import zipfile
    import xml.etree.ElementTree as ET
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("word/document.xml"))

    def para(p):                                  # text of one w:p
        out = []
        for el in p.iter():
            if el.tag == W_NS + "t":
                out.append(el.text or "")
            elif el.tag == W_NS + "tab":
                out.append("\t")
        return "".join(out)

    def cell(tc):                                 # a cell's paragraphs (and nested tables) on one line
        return " ".join(s for s in blocks(tc, []) if s.strip())

    def blocks(node, lines):
        for el in node:
            if el.tag == W_NS + "p":
                lines.append(para(el))
            elif el.tag == W_NS + "tbl":
                for tr in el.findall(W_NS + "tr"):
                    lines.append(" | ".join(cell(tc) for tc in tr.findall(W_NS + "tc")))
            else:                                 # w:body, w:sdt, w:sdtContent, ...
                blocks(el, lines)
        return lines

    return "\n".join(blocks(root, []))


def attachment_note(text):
    """The attachments section of a ticket's text ('' if it has none)."""
    i = (text or "").find(ATTACH_MARK)
    return text[i:] if i >= 0 else ""


S_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def xlsx_text(path):
    """Plain text of an .xlsx: each xl/worksheets/sheetN.xml in number order under a '## Sheet N'
    heading, one line per row with its cell values joined by ' | ' (shared strings resolved)."""
    import zipfile
    import xml.etree.ElementTree as ET

    def text(el):                                 # an <si> / <is>: its <t>s, skipping phonetic hints
        skip = {t for r in el.iter(S_NS + "rPh") for t in r.iter(S_NS + "t")}
        return "".join(t.text or "" for t in el.iter(S_NS + "t") if t not in skip)

    def col(ref):                                 # "C7" -> 2
        n = 0
        for ch in re.match(r"[A-Z]*", ref or "").group():
            n = n * 26 + ord(ch) - 64
        return n - 1

    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        shared = ([text(si) for si in ET.fromstring(z.read("xl/sharedStrings.xml")).iter(S_NS + "si")]
                  if "xl/sharedStrings.xml" in names else [])
        sheets = sorted((int(m.group(1)), n) for n in names
                        if (m := re.fullmatch(r"xl/worksheets/sheet(\d+)\.xml", n)))
        out = []
        for num, name in sheets:
            lines = [f"## Sheet {num}"]
            for row in ET.fromstring(z.read(name)).iter(S_NS + "row"):
                cells = []
                for c in row.findall(S_NS + "c"):
                    v, t = c.find(S_NS + "v"), c.get("t")
                    if t == "inlineStr":
                        val = text(c.find(S_NS + "is")) if c.find(S_NS + "is") is not None else ""
                    elif v is None or v.text is None:
                        val = ""
                    elif t == "s":
                        i = int(v.text)
                        val = shared[i] if 0 <= i < len(shared) else ""
                    else:
                        val = v.text
                    i = col(c.get("r"))
                    cells += [""] * (i - len(cells))   # skipped (empty) columns keep their place
                    cells.append(val)
                lines.append(" | ".join(cells))
            out.append("\n".join(lines))
    return "\n\n".join(out)


# ----------------------------------------------------------------------------
# Plan mode: split one big request into 3-7 dev tickets
# ----------------------------------------------------------------------------
PLAN_INSTRUCTIONS = """You are {name}, the planner on a small AI team.
The owner made one large request. Read the repo (never modify anything) and break it into
3 to 7 small, independent dev tickets, in the order they should be built.

End your reply with a section exactly titled "## Suggested tasks" containing 3-7 bullet points.
Each bullet must be one self-contained task a developer could do without further context
(start with a verb, mention the files).

REQUEST:
{request}"""


def plan_job(agent, ticket):
    floor = store.one("SELECT * FROM floors WHERE id=?", (ticket["floor_id"],))
    aid = agent["id"]
    try:
        log(ticket, "info", f"{agent['name']} is planning T-{ticket['id']}", aid)
        plan = run_claude(ticket, agent, PLAN_INSTRUCTIONS.format(name=agent["name"], request=ticket["text"])
                          + platform_note(floor), floor["path"], role="ask")
        log(ticket, "ai", f"{agent['name']} › {plan}", aid)
        save_platform(ticket, plan)
        tasks = parse_tasks(plan)
        if len(tasks) < 3:
            raise StepError(f"The plan had {len(tasks)} task(s); expected 3-7")
        note = attachment_note(ticket["text"])   # each planned task still sees the request's files
        kinds = [task_kind(t, floor["path"]) for t in tasks]
        ids = store.add_tasks(ticket["floor_id"], [t + note for t in tasks], kinds, batch_id=ticket.get("batch_id"))
        update_ticket(ticket["id"], status="done")
        log(ticket, "ok", f"Planned T-{ticket['id']} into " + ", ".join(
            f"T-{i}" + (" (manual)" if k == "manual" else "") for i, k in zip(ids, kinds)), aid)
    except Exception as e:
        log(ticket, "err", str(e), aid)
        update_ticket(ticket["id"], status="failed")


# ----------------------------------------------------------------------------
# Manual tasks: suggested work about this computer or A Team itself (not the
# project's code) can't be done in a repo worktree, so it's never sent to an agent.
# ----------------------------------------------------------------------------
MANUAL_HINTS = re.compile(r"\.env(?![\w.-])|\.venv\b|settings\.local\.json|\bpermissions?\b|"
                          r"\bA[- ]?Team(?:'s)?\s+(?:own\s+)?settings\b|\binstall(?:s|ed|ing)?\b", re.I)
ABS_PATH = re.compile(r"(?<![\w/\\])(?:[A-Za-z]:[\\/]|~[\\/]|%\w+%)[^\s`'\"<>|]*")


def _inside(path, folder):
    path, folder = (os.path.normcase(os.path.abspath(os.path.expanduser(p))) for p in (path, folder))
    return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)


def task_kind(text, repo=None):
    """'manual' if a suggested task is about the local machine or A Team itself (.env, .venv,
    permissions, installing software, a path outside the repo), else 'task'."""
    if MANUAL_HINTS.search(text):
        return "manual"
    for m in ABS_PATH.finditer(text):
        if not repo or not _inside(m.group(0).rstrip(".,;:)"), repo):
            return "manual"
    return "task"


# ----------------------------------------------------------------------------
# Report tasks: read a project's data and save a file (e.g. .xlsx) to a folder
# outside the repo. No worktree, branch, commit or PR: the deliverable is the file.
# Settings live per floor in floors.report_cfg (JSON), never in the project repo.
# ----------------------------------------------------------------------------
TUNNEL_MSG = ("Database tunnel is not open. In PowerShell run:\n"
              "ssh -N -L 15432:127.0.0.1:5432 ioeats   - then press Retry.")

PLATFORM_CONTEXT = """You are producing a one-off report from the iO Kitchens database, not changing code.
- Connect only through 127.0.0.1:15432 as the read-only role, using the git-ignored
  `.env` in the working directory (DASHBOARD_PGUSER / DASHBOARD_PGPASSWORD).
- Read CLAUDE.md and docs/daily-sales-report.md first. State in the report whether
  figures follow the Daily Sales Report (core.daily_sales_day) or the Sales Tracker
  (core.order_report); they differ on purpose.
- core.daily_sales_day is one row per day x brand x kitchen: always sum() and GROUP BY.
- Do not include customer emails or profiles unless the task explicitly asks.
- Write the script to reports/<yyyy-mm-dd>-<slug>.py, run it with .venv\\Scripts\\python.exe,
  save the .xlsx to the output folder as <slug>-<yyyy-mm-dd>.xlsx, then reply with the
  file path, the totals, and any caveats. Do not commit."""

# Never in a report session: committing, or reading the .env (scripts load it at run time)
REPORT_DISALLOWED = ["Read(**/.env)", "Grep(**/.env)", "Bash(git add:*)", "Bash(git commit:*)", "Bash(git push:*)",
                     "PowerShell(git add *)", "PowerShell(git commit *)", "PowerShell(git push *)"]

REPORT_INSTRUCTIONS = """You are {name}, producing a report for the owner. This is a REPORT task, not a code change:
no branch, no commit, no PR. Never run `git add`, `git commit` or `git push`.
Never read, print or quote the `.env` file or any password; scripts load it themselves at run time.
Working directory: {work_dir}
Save the deliverable file(s) in this folder: {output_dir}
Today is {today}.

{context}

REPORT T-{id}:
{text}

When done, reply with a short summary: the full path of each file you saved, the key totals, and any caveats."""


def _rule_path(p):
    """C:\\Users\\x -> //c/Users/x (how Claude Code permission rules spell absolute Windows paths)."""
    p = str(p).replace("\\", "/")
    return "//" + p[0].lower() + p[2:] if re.match(r"[A-Za-z]:/", p) else "/" + p


def platform_report_cfg(floor):
    out = str(Path.home() / "Downloads")
    return {"output_dir": out, "work_dir": floor["path"], "extra_dirs": [out],
            "allowed_tools": ["Read", "Grep", "Glob", "Write(reports/**)", "Edit(reports/**)",
                              f"Write({_rule_path(out)}/**)", f"Edit({_rule_path(out)}/**)",
                              r"PowerShell(.venv\Scripts\python.exe *)", r"PowerShell(.\.venv\Scripts\python.exe *)",
                              "Bash(.venv/Scripts/python.exe:*)"],
            "preflight": {"tcp": "127.0.0.1:15432", "message": TUNNEL_MSG},
            "context_prompt": PLATFORM_CONTEXT}


def seed_report_settings():
    """The `platform` floor gets its report settings once (edit them in Settings afterwards)."""
    for f in store.q("SELECT * FROM floors WHERE name='platform' AND report_cfg IS NULL"):
        store.ex("UPDATE floors SET report_cfg=? WHERE id=?", (json.dumps(platform_report_cfg(f), indent=2), f["id"]))


def report_cfg(floor):
    try:
        cfg = json.loads((floor or {}).get("report_cfg") or "null")
    except json.JSONDecodeError:
        return None
    return cfg if isinstance(cfg, dict) and cfg.get("output_dir") else None


def preflight(cfg):
    """None if the project's data is reachable, else the message to show. Costs no tokens."""
    pf = cfg.get("preflight") or {}
    if pf.get("tcp"):
        host, _, port = pf["tcp"].rpartition(":")
        try:
            with socket.create_connection((host or "127.0.0.1", int(port)), timeout=3):
                pass
        except (OSError, ValueError):
            return pf.get("message") or f"Can't reach {pf['tcp']}"
    return None


def _files_in(folder):
    folder = Path(folder)
    return {str(p): p.stat().st_mtime for p in folder.iterdir() if p.is_file()} if folder.is_dir() else {}


def report_job(agent, ticket):
    floor = store.one("SELECT * FROM floors WHERE id=?", (ticket["floor_id"],))
    aid = agent["id"]
    try:
        cfg = report_cfg(floor)
        if not cfg:
            raise StepError("This project has no report settings (Settings → workspace → Report settings)")
        log(ticket, "info", f"{agent['name']} picked up report T-{ticket['id']}", aid)
        blocked = preflight(cfg)
        if blocked:
            update_ticket(ticket["id"], status="blocked", feedback=blocked)
            log(ticket, "err", "Blocked: " + blocked, aid)
            return
        out = Path(cfg["output_dir"])
        work = cfg.get("work_dir") or floor["path"]
        before = _files_in(out)
        prompt = REPORT_INSTRUCTIONS.format(name=agent["name"], work_dir=work, output_dir=out,
                                            today=time.strftime("%Y-%m-%d"), context=cfg.get("context_prompt") or "",
                                            id=ticket["id"], text=ticket["text"]) + platform_note(floor)
        meta = {}
        summary = run_claude(ticket, agent, prompt, work, role="report", meta=meta,
                             tools=",".join(cfg.get("allowed_tools") or ["Read", "Glob", "Grep", "Write", "Edit"]),
                             add_dirs=cfg.get("extra_dirs") or [out], disallowed=",".join(REPORT_DISALLOWED))
        summary = store.redact(summary)
        log(ticket, "ai", f"{agent['name']} › {summary}", aid)
        save_platform(ticket, summary)
        files = sorted(p for p, m in _files_in(out).items() if before.get(p) != m)
        if not files:
            raise StepError(f"The agent finished but saved no file in {out}")
        update_ticket(ticket["id"], status="delivered", files=json.dumps(files), result=summary, feedback=None,
                      session_id=meta.get("session_id"))
        log(ticket, "ok", f"T-{ticket['id']} delivered: " + ", ".join(files), aid)
    except Exception as e:
        log(ticket, "err", str(e), aid)
        update_ticket(ticket["id"], status="failed", feedback=store.redact(str(e)))


def open_delivered(ticket_id, index, folder=False):
    """Open a file a report task delivered (or its folder, with the file selected)."""
    t = store.one("SELECT files FROM tickets WHERE id=?", (ticket_id,))
    files = json.loads((t or {}).get("files") or "[]")
    if not 0 <= index < len(files):
        raise StepError("No such file on this ticket")
    p = Path(files[index])
    if not p.exists():
        raise StepError(f"{p} no longer exists")
    if sys.platform == "win32":
        if folder:
            subprocess.Popen(["explorer", f"/select,{p}"])
        else:
            os.startfile(p)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(p.parent if folder else p)])


# ----------------------------------------------------------------------------
# The human gate
# ----------------------------------------------------------------------------
def changes(ticket_id):
    """What Deploy would ship: the agents' notes, files touched and the diff vs main."""
    t = store.one("SELECT * FROM tickets WHERE id=?", (ticket_id,))
    if not t or not t["branch"]:
        raise StepError("This ticket has no changes yet")
    floor = store.one("SELECT * FROM floors WHERE id=?", (t["floor_id"],))
    rng = f"{floor['main_branch']}...{t['branch']}"
    files = []
    for line in sh(["git", "diff", "--numstat", rng], floor["path"], show=False).splitlines():
        add, dele, path = line.split("\t", 2)
        files.append({"path": path, "add": add, "del": dele})
    notes = store.q("SELECT text, ts FROM logs WHERE ticket_id=? AND kind='ai' ORDER BY id", (t["id"],))
    return {"files": files, "notes": notes[-2:], "visuals": visuals(t, floor, [f["path"] for f in files]),
            "can_shoot": bool(browser()),
            "diff": sh(["git", "diff", rng], floor["path"], show=False)[:200000]}


# ----------------------------------------------------------------------------
# Before / after screenshots for the preview: changed web pages are rendered as
# they were on main (before) and on the ticket's branch (after) with a headless
# Edge/Chrome. Changed images are shown as-is from both sides.
# ----------------------------------------------------------------------------
SHOTS = HERE / "shots"
PAGE_EXT = (".html", ".htm")
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp")
BROWSERS = [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe"]
_shot_lock = threading.Lock()   # one headless browser at a time (they share a profile folder)


def browser():
    return next((b for b in BROWSERS if Path(b).exists()), None) or \
        next((shutil.which(n) for n in ("msedge", "chrome", "google-chrome", "chromium") if shutil.which(n)), None)


def _side_ref(t, floor, side):
    """before = where the branch left main, after = the branch tip."""
    after = sh(["git", "rev-parse", t["branch"]], floor["path"], show=False)
    if side == "after":
        return after
    return sh(["git", "merge-base", floor["main_branch"], after], floor["path"], show=False)


def _exists(floor, ref, path):
    return subprocess.run(["git", "cat-file", "-e", f"{ref}:{path}"], cwd=floor["path"],
                          capture_output=True).returncode == 0


def visuals(t, floor, paths):
    """Which before/after pictures are worth showing: changed images + pages (max 3)."""
    refs = {s: _side_ref(t, floor, s) for s in ("before", "after")}
    pages, images = [], []
    for p in paths:
        low = p.lower()
        if low.endswith(IMAGE_EXT):
            images.append(p)
        elif low.endswith(PAGE_EXT):
            pages.append(p)
        elif low.endswith((".css", ".js")):   # a style/script change: show the page next to it
            idx = str(PurePosixPath(p).parent / "index.html")
            if _exists(floor, refs["after"], idx):
                pages.append(idx)
    out = [{"path": p, "kind": "page"} for p in dict.fromkeys(pages)][:3] + \
          [{"path": p, "kind": "image"} for p in images[:6]]
    for v in out:
        v.update({s: _exists(floor, refs[s], v["path"]) for s in refs})
    return out


def _ticket_floor(ticket_id):
    t = store.one("SELECT * FROM tickets WHERE id=?", (ticket_id,))
    if not t or not t["branch"]:
        raise StepError("This ticket has no changes yet")
    return t, store.one("SELECT * FROM floors WHERE id=?", (t["floor_id"],))


def git_file(ticket_id, side, path):
    """A file as it is on one side. Pages get their root links (/app.js) pointed back here,
    relative to the page's own folder (public/index.html's /app.js is public/app.js)."""
    t, floor = _ticket_floor(ticket_id)
    p = subprocess.run(["git", "show", f"{_side_ref(t, floor, side)}:{path}"], cwd=floor["path"], capture_output=True)
    if p.returncode != 0:
        raise StepError(f"{path} doesn't exist {side} this change")
    if path.lower().endswith(PAGE_EXT):
        folder = str(PurePosixPath(path).parent)
        folder = "" if folder == "." else quote(folder) + "/"
        base = f"/api/tickets/{ticket_id}/file/{side}/{folder}".encode()
        return re.sub(rb"""((?:src|href)\s*=\s*["'])/(?!/)""", rb"\1" + base, p.stdout)
    return p.stdout


def screenshot(ticket_id, side, path, server_url):
    """PNG of a page on one side, cached per commit so it's only rendered once."""
    t, floor = _ticket_floor(ticket_id)
    exe = browser()
    if not exe:
        raise StepError("Install Microsoft Edge or Google Chrome to see screenshots")
    ref = _side_ref(t, floor, side)
    SHOTS.mkdir(exist_ok=True)
    out = SHOTS / (hashlib.sha1(f"{ref}:{path}".encode()).hexdigest()[:20] + ".png")
    with _shot_lock:
        if not out.exists():
            url = f"{server_url}/api/tickets/{ticket_id}/file/{side}/{quote(path)}"
            # A fresh profile outside OneDrive each time: a shared one gets locked (by sync, or a
            # leftover headless browser) and the browser then quietly exits without a picture.
            with tempfile.TemporaryDirectory(prefix="ateam-shot-") as profile:
                p = subprocess.run([exe, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
                                    "--no-default-browser-check", "--disable-extensions",
                                    f"--user-data-dir={profile}", "--window-size=1280,800",
                                    "--virtual-time-budget=4000", f"--screenshot={out}", url],
                                   capture_output=True, timeout=90)
    if not out.exists():
        print(f"screenshot failed for {path} ({side}): {p.stderr.decode(errors='replace')[-500:]}")
        raise StepError("The browser couldn't take a screenshot")
    return out.read_bytes()


# ----------------------------------------------------------------------------
# Progress: how long Dev and Review usually take on a workspace, so a running card can say
# "Dev · 7 min so far · usually ~12 · ready for you in ~16", and why a failed ticket failed.
# ----------------------------------------------------------------------------
STAGE_DEFAULTS = {"dev": 12 * 60, "review": 3 * 60}   # until a workspace has history of its own
STAGE_SAMPLES = 15                                     # the latest finished stages a median is taken over


def stage_estimates(floor_id):
    """Median seconds of the Dev stage (picked up -> handed to review or sent back) and the Review
    stage (reviewing -> approved / sent back) over the workspace's latest finished ones, read from
    the log lines every run writes. Falls back to STAGE_DEFAULTS with too little history."""
    rows = store.q("""SELECT ticket_id, ts, text FROM logs WHERE floor_id=? AND ticket_id IS NOT NULL
                      AND (text LIKE '% picked up T-%' OR text LIKE '% is reviewing T-%'
                           OR text LIKE 'T-% approved%' OR text LIKE 'Sent back to the developers%'
                           OR text LIKE 'Rebase conflict with main%' OR text LIKE 'Tests failed%')
                      ORDER BY id DESC LIMIT 3000""", (floor_id,))[::-1]
    open_dev, open_rev, dev, rev = {}, {}, [], []
    for r in rows:
        tid, ts, text = r["ticket_id"], r["ts"], r["text"]
        if " picked up T-" in text:
            open_dev[tid] = ts
        elif " is reviewing T-" in text:
            if tid in open_dev:
                dev.append(ts - open_dev.pop(tid))
            open_rev[tid] = ts
        elif tid in open_rev:
            rev.append(ts - open_rev.pop(tid))
    out = {}
    for key, samples in (("dev", dev), ("review", rev)):
        s = sorted(x for x in samples[-STAGE_SAMPLES:] if 0 < x < 6 * 3600)
        out[key] = int(s[len(s) // 2]) if len(s) >= 3 else STAGE_DEFAULTS[key]
        out[key + "_samples"] = len(s)
    out["limit"] = CLAUDE_TIMEOUT
    return out


# Why a ticket failed, in words the owner can act on: (match, title, what it means, what to do).
# Matched against the ticket's feedback and its last error log line, first match wins.
FAILURE_REASONS = [
    ("ran longer than", "Ran out of time",
     "The agent's run hit the {limit}-minute limit for one run and was stopped. Its half-done work is kept.",
     "Press Retry: the agent carries on in the same session, from where it stopped."),
    (CONFLICT_PREFIX, "Clashed with newer code on main",
     "Another ticket merged first and changed the same lines, so this branch couldn't be updated cleanly.",
     "Press Retry: the developer resolves the clash against the latest main."),
    ("Conflicts with main too many times", "Clashed with newer code on main",
     "The branch kept clashing with main after the developer's attempts.",
     "Press Retry once the tickets it clashes with are merged."),
    ("already a rebase-merge directory", "Its branch was stuck mid-update",
     "An earlier attempt left a half-finished git rebase in the ticket's folder.",
     "Press Retry: A Team clears the stuck update first."),
    ("Tests failed", "The tests kept failing",
     "The project's tests failed on the agent's change, more times than it may retry.",
     "Open Sessions to read the failing tests, then Retry or reword the ticket."),
    ("made no changes", "The agent changed nothing",
     "It finished without editing any file: the ticket may be unclear, or already done.",
     "Check the code, add detail to the ticket, then Retry."),
    ("runtime directories", "Touched A Team's own data folders",
     "The change edited files under floors/, worktrees/ or attachments/, which agents must not change.",
     "Retry. If it happens again, say in the ticket which files to change."),
    ("rate limit", "Claude plan limit reached",
     "The Claude account hit its usage limit during the run.",
     "Wait for the reset shown at the top of the page, then Retry."),
    ("usage limit", "Claude plan limit reached",
     "The Claude account hit its usage limit during the run.",
     "Wait for the reset shown at the top of the page, then Retry."),
    ("Claude gave no result", "Claude stopped without an answer",
     "The run ended before Claude sent its result (it crashed, or was stopped).",
     "Press Retry. Sessions shows how far it got."),
    ("Claude error", "Claude returned an error",
     "Claude ended the run with an error message.",
     "Read the details below, then Retry."),
    ("Rebase onto main failed", "Couldn't update the branch with main",
     "git could not bring the branch up to date with main.",
     "Press Retry. If it fails the same way, the details below say why."),
    ("rebase --continue failed", "Couldn't finish updating the branch",
     "git stopped while finishing the update with main (often a OneDrive file lock).",
     "Press Retry: A Team clears the half-finished update first."),
]


def failure_reason(ticket, last_error=None):
    """{title, detail, action, raw} for a failed or blocked ticket, or None for any other."""
    if ticket.get("status") not in ("failed", "blocked"):
        return None
    raw = "\n".join(x for x in (ticket.get("feedback"), last_error) if x)
    if ticket["status"] == "blocked":
        return {"title": "Needs something from you", "detail": ticket.get("feedback") or "The agent is blocked.",
                "action": "Give it what it asks for (edit the ticket or reply), then Retry.", "raw": raw}
    for match, title, detail, action in FAILURE_REASONS:
        if match.lower() in raw.lower():
            return {"title": title, "detail": detail.format(limit=int(CLAUDE_TIMEOUT / 60)),
                    "action": action, "raw": raw}
    return {"title": "Failed", "detail": (last_error or ticket.get("feedback") or "No error was recorded.")[:300],
            "action": "Open Sessions or the activity log for the full story, then Retry.", "raw": raw}


# ----------------------------------------------------------------------------
# Hand deploy: on a 'manual' floor A Team merges and then stops. The card shows the
# commands to run (worked out from what changed), and nothing counts as shipped until
# you press "Mark shipped".
# ----------------------------------------------------------------------------
DEPLOY_MODES = ("manual", "command", "none")


def deploy_mode(floor):
    """What happens after the merge: manual (stop, the owner deploys) | command (run deploy_cmd) | none (done)."""
    mode = (floor or {}).get("deploy_mode")
    if mode in DEPLOY_MODES:
        return mode
    return "command" if (floor or {}).get("deploy_cmd") else "manual"


def default_deploy_mode(floor):
    """A Team's own repo is the only workspace it deploys automatically; every other one is hand-deployed."""
    return "none" if is_self_floor(floor) else "manual"


def seed_deploy_modes():
    """Once: the existing A Team workspace keeps deploying itself after the deploy_mode migration
    (which made every floor without a deploy_cmd 'manual'). Later choices in Settings are left alone."""
    if store.kv_get("deploy_modes_seeded"):
        return
    for f in store.q("SELECT * FROM floors WHERE deploy_mode='manual' AND deploy_cmd IS NULL"):
        if is_self_floor(f):
            store.ex("UPDATE floors SET deploy_mode='none' WHERE id=?", (f["id"],))
    store.kv_set("deploy_modes_seeded", True)


PLATFORM_DEPLOY = {   # IOKitchens/platform: seeded once, edit in Settings afterwards
    "work_path": str(Path.home() / "dev" / "platform"),
    "steps": [
        {"name": "pull", "cmd": "git -C {work_path} pull --ff-only"},
        # deploy.sh is what brings new files to the server, so it runs BEFORE migrate: the other way
        # round, migrate can't see the new sql/ file and does nothing (T-187 showed zeros). The app is
        # then restarted by a second run, as deploy.sh itself asks.
        {"name": "deploy", "cmd": 'ssh ioeats-root "bash /opt/ioeats/platform/ops/deploy.sh"'},
        {"name": "migrate", "when": "sql/",
         "cmd": 'ssh ioeats-root "sudo -u ioeats /opt/ioeats/platform/ops/run.sh ingest.migrate"'},
        {"name": "restart", "when": "sql/", "cmd": 'ssh ioeats-root "bash /opt/ioeats/platform/ops/deploy.sh"'},
    ],
}


def seed_deploy_settings():
    for f in store.q("SELECT * FROM floors WHERE lower(github)='iokitchens/platform' AND deploy_steps IS NULL"):
        store.ex("UPDATE floors SET deploy_steps=?, work_path=COALESCE(work_path, ?) WHERE id=?",
                 (json.dumps(PLATFORM_DEPLOY["steps"], indent=2), PLATFORM_DEPLOY["work_path"], f["id"]))
    # Workspaces still on the first seeded order (pull, migrate, deploy) get the fixed one; steps edited in
    # Settings are left alone.
    pull, deploy, migrate, _ = PLATFORM_DEPLOY["steps"]
    for f in store.q("SELECT * FROM floors WHERE lower(github)='iokitchens/platform' AND deploy_steps IS NOT NULL"):
        try:
            old = parse_deploy_steps(f["deploy_steps"]) == [pull, migrate, deploy]
        except ValueError:
            continue
        if old:
            store.ex("UPDATE floors SET deploy_steps=? WHERE id=?",
                     (json.dumps(PLATFORM_DEPLOY["steps"], indent=2), f["id"]))


def parse_deploy_steps(raw):
    """'' / None -> None. Otherwise a JSON list of {"name", "cmd", "when"?}; raises ValueError if not."""
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        steps = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"Deploy steps are not valid JSON: {e}")
    if not isinstance(steps, list) or not all(isinstance(s, dict) and str(s.get("cmd") or "").strip() for s in steps):
        raise ValueError('Deploy steps must be a list like [{"name": "deploy", "cmd": "...", "when": "sql/"}]')
    return steps


def _when_matches(when, files):
    """A step with `when` (a path prefix, or a list of them) is only shown if a changed file starts with it."""
    if not when:
        return True
    prefixes = [when] if isinstance(when, str) else list(when)
    return any(f.startswith(p) for f in files for p in prefixes if p)


def deploy_steps(floor, files, sha=""):
    """The commands for a hand deploy of `files`, in order, with {repo} {branch} {sha} {work_path} filled in."""
    try:
        steps = parse_deploy_steps(floor.get("deploy_steps")) or []
    except ValueError:
        steps = []
    if not steps and floor.get("work_path"):   # nothing configured: at least bring your clone up to date
        steps = [{"name": "pull", "cmd": "git -C {work_path} pull --ff-only"}]
    work = floor.get("work_path") or ""
    subs = {"repo": floor.get("github") or floor.get("path") or "", "branch": floor.get("main_branch") or "main",
            "sha": sha[:12], "work_path": f'"{work}"' if " " in work else work}
    out = []
    for s in steps:
        if _when_matches(s.get("when"), files):
            cmd = str(s["cmd"])
            for k, v in subs.items():
                cmd = cmd.replace("{" + k + "}", v)
            out.append({"name": str(s.get("name") or f"step {len(out) + 1}"), "cmd": cmd})
    return out


def changed_dirs(files):
    """Top-level folders a change touched ('/' for files in the repo root)."""
    return sorted({f.split("/", 1)[0] + "/" if "/" in f else "/" for f in files})


def work_clone_warnings(floor):
    """Problems with YOUR clone that would make the pull step fail or fork off an old main."""
    work = floor.get("work_path")
    if not work:
        return []
    path = Path(work)
    if not (path / ".git").exists():
        return [f"Your working clone {work} isn't a git repo (check the path in Settings)."]
    out = []
    try:
        if floor.get("github"):
            sh(["git", "fetch", "origin", "--quiet"], path, show=False, account=floor.get("gh_account"))
        dirty = sh(["git", "status", "--porcelain"], path, show=False).splitlines()
        if dirty:
            out.append(f"Your clone has {len(dirty)} uncommitted change{'s' if len(dirty) != 1 else ''}: "
                       "commit or stash them before you pull.")
        main = f"origin/{floor.get('main_branch') or 'main'}"
        branch = sh(["git", "branch", "--show-current"], path, show=False)
        if branch and branch != (floor.get("main_branch") or "main"):
            out.append(f"Your clone is on branch {branch}, not {floor.get('main_branch') or 'main'}.")
        ahead, behind = (int(n) for n in sh(["git", "rev-list", "--left-right", "--count", f"HEAD...{main}"],
                                            path, show=False).split())
        if ahead:
            out.append(f"Your clone has {ahead} commit{'s' if ahead != 1 else ''} not on {main}: "
                       "push or rebase them, or pull --ff-only will fail.")
        if behind:
            out.append(f"Your clone is {behind} commit{'s' if behind != 1 else ''} behind {main}. "
                       "Step 1 brings it up to date.")
    except Exception as e:
        out.append(f"Couldn't check your clone: {str(e)[:200]}")
    return out


def hand_deploy_plan(floor, files, sha, ids):
    return {"steps": deploy_steps(floor, files, sha), "dirs": changed_dirs(files), "files": len(files),
            "sha": sha[:12], "batch": ids, "warnings": work_clone_warnings(floor), "checked": time.time()}


def recheck_plan(ticket_id):
    """Re-run the clone check of a hand deploy (after you pulled / committed)."""
    t = store.one("SELECT * FROM tickets WHERE id=?", (ticket_id,))
    if not t or t["status"] != "awaiting_hand_deploy" or not t.get("deploy_plan"):
        raise StepError("This ticket isn't waiting for a hand deploy")
    floor = store.one("SELECT * FROM floors WHERE id=?", (t["floor_id"],))
    plan = json.loads(t["deploy_plan"])
    plan.update(warnings=work_clone_warnings(floor), checked=time.time())
    for tid in plan.get("batch") or [t["id"]]:
        store.ex("UPDATE tickets SET deploy_plan=? WHERE id=? AND status='awaiting_hand_deploy'", (json.dumps(plan), tid))


def mark_shipped(ticket_id, shipped=True, note=""):
    """'✓ Mark shipped' (the only way a hand deploy becomes done) or '✗ Didn't ship' (stays, with a note).
    A batch from "Merge all" is shipped together."""
    t = store.one("SELECT * FROM tickets WHERE id=?", (ticket_id,))
    if not t or t["status"] != "awaiting_hand_deploy":
        raise StepError("This ticket isn't waiting for a hand deploy")
    ids = (json.loads(t["deploy_plan"] or "{}").get("batch") or [t["id"]]) if t.get("deploy_plan") else [t["id"]]
    now = time.time()
    for tid in ids:
        tt = store.one("SELECT * FROM tickets WHERE id=? AND status='awaiting_hand_deploy'", (tid,))
        if not tt:
            continue
        if shipped:
            update_ticket(tid, status="done", shipped_at=now, feedback=None)
            log(tt, "ok", f"T-{tid} marked shipped ✔")
        else:
            note = (note or "").strip() or "no note"
            update_ticket(tid, feedback=f"Didn't ship: {note}")
            log(tt, "err", f"T-{tid} didn't ship: {note}")
    return ids


def ticket_base(floor):
    """What a ticket branch is compared with: origin/main on GitHub floors (rebase_on_main fetches it,
    and the floor's local main can lag behind it), the local main otherwise."""
    return f"origin/{floor['main_branch']}" if floor.get("github") else floor["main_branch"]


def changed_files(wt, floor):
    return [f for f in sh(["git", "diff", "--name-only", f"{ticket_base(floor)}...HEAD"], wt, show=False).splitlines()
            if f.strip()]


def deploy(ticket_id, batch=None):
    """Merge one approved ticket and, depending on the floor's deploy_mode, deploy it or hand it to you.
    batch: the list of ticket ids of a "Merge all" (the combined plan is written by deploy_all).
    Returns the changed files if the ticket was merged on a manual floor, else None."""
    t = store.one("SELECT * FROM tickets WHERE id=?", (ticket_id,))
    if not t or t["status"] != "awaiting_deploy":
        return None
    floor = store.one("SELECT * FROM floors WHERE id=?", (t["floor_id"],))
    mode = deploy_mode(floor)
    update_ticket(t["id"], status="deploying")
    try:
        wt = ensure_worktree(floor, t, None)
        conflict = rebase_on_main(floor, t, wt)
        if conflict:
            send_back_conflict(t, conflict)
            return None
        if send_back_reserved(t, sh(["git", "diff", f"{ticket_base(floor)}...HEAD"], wt, t, show=False),
                              floor=floor):
            return None
        files = changed_files(wt, floor)
        passed, tests = run_test_suite(wt)
        if not passed:
            update_ticket(t["id"], status="todo",
                          feedback=f"Tests failed after rebasing onto main. Fix them against the latest main:\n{tests}")
            log(t, "info", "Tests failed after rebasing onto main, sent back to the developers")
            return None
        remove_worktree(floor, t)
        with git_lock(floor["id"]):
            if floor["github"] and t["pr_url"]:
                sh(["gh", "pr", "merge", t["pr_url"], "--squash", "--delete-branch"], floor["path"], t,
                   account=floor["gh_account"])
                sh(["git", "pull", "--ff-only"], floor["path"], t, account=floor["gh_account"])
            else:
                sh(["git", "merge", "--no-ff", t["branch"], "-m", f"Deploy T-{t['id']}: {t['text'][:60]}"],
                   floor["path"], t)
                sh(["git", "branch", "-d", t["branch"]], floor["path"], t)
            sha = sh(["git", "rev-parse", "HEAD"], floor["path"], show=False)
            if mode == "command" and floor["deploy_cmd"]:
                out = sh(["powershell", "-NoProfile", "-Command", floor["deploy_cmd"]], floor["path"], t)
                if out:
                    log(t, "info", out[-800:])
        if mode == "manual":
            # merged, NOT shipped: production hasn't been touched until you run the steps
            update_ticket(t["id"], status="awaiting_hand_deploy",
                          deploy_plan=json.dumps(hand_deploy_plan(floor, files, sha, batch or [t["id"]])))
            log(t, "me", f"T-{t['id']} merged into {floor['main_branch']}. Run the deploy steps on the card, "
                         "then press ✓ Mark shipped.")
            return files
        update_ticket(t["id"], status="done", shipped_at=time.time())
        log(t, "ok", f"T-{t['id']} shipped to {floor['main_branch']} ✔")
        if is_self_floor(floor):
            try:
                self_update(floor, t)
            except StepError:
                pass   # already logged; the ticket itself shipped fine
        return None
    except Exception as e:
        log(t, "err", "Deploy failed: " + str(e))
        update_ticket(t["id"], status="awaiting_deploy")
        return None


def deploy_all(ticket_ids):
    """Deploy several approved tickets in order. One at a time, so each rebases onto
    the main that already has the previous ones merged. On a manual floor the merged ones
    share ONE combined list of steps (one pull, one migrate if any touched sql/, one deploy)."""
    merged = {}   # ticket id -> changed files, for tickets merged on a manual floor
    for tid in ticket_ids:
        files = deploy(tid, batch=list(ticket_ids))
        if files is not None:
            merged[tid] = files
    if len(merged) < 2:
        if merged:   # only one made it: its plan is just its own
            tid = next(iter(merged))
            t = store.one("SELECT * FROM tickets WHERE id=?", (tid,))
            plan = json.loads(t["deploy_plan"])
            plan["batch"] = [tid]
            store.ex("UPDATE tickets SET deploy_plan=? WHERE id=?", (json.dumps(plan), tid))
        return
    first = store.one("SELECT * FROM tickets WHERE id=?", (min(merged),))
    floor = store.one("SELECT * FROM floors WHERE id=?", (first["floor_id"],))
    files = sorted({f for fs in merged.values() for f in fs})
    sha = sh(["git", "rev-parse", "HEAD"], floor["path"], show=False)
    plan = json.dumps(hand_deploy_plan(floor, files, sha, sorted(merged)))
    for tid in merged:
        store.ex("UPDATE tickets SET deploy_plan=? WHERE id=?", (plan, tid))


# ----------------------------------------------------------------------------
# Releases: several tickets that ship together. They run one after another on ONE
# shared branch (agent/release-<id>), each reviewed on its own diff, and wait as
# 'batched'. When all are approved you press Release once: one rebase, one test run,
# one PR + merge, one deploy (or one list of hand-deploy steps).
# ----------------------------------------------------------------------------
def release_tasks(batch_id):
    return store.q("SELECT * FROM tickets WHERE batch_id=? AND kind='task' AND status!='backlog' ORDER BY id",
                   (batch_id,))


def release_info(batch_id):
    """{'total', 'approved', 'ready'}: ready = every task of the release is approved and none is mid-release."""
    ts = release_tasks(batch_id)
    approved = sum(1 for t in ts if t["status"] == "batched")
    return {"total": len(ts), "approved": approved, "ready": bool(ts) and approved == len(ts)}


def release_note(ticket):
    """What the dev of a release ticket needs to know: earlier tickets' work is already on this branch."""
    before = store.q("SELECT id, text FROM tickets WHERE batch_id=? AND kind='task' AND id<? ORDER BY id",
                     (ticket["batch_id"], ticket["id"]))
    note = (f"\nThis ticket is part of release R-{ticket['batch_id']}: several tickets that ship together. "
            "Build on the code already on this branch and don't undo it.")
    if before:
        note += " Already done on this branch:\n" + "".join(
            f"- T-{b['id']}: {b['text'].split(ATTACH_MARK)[0].splitlines()[0][:100]}\n" for b in before)
    return note + "\n"


def _release_back(ids, status="batched"):
    for tid in ids:
        store.ex("UPDATE tickets SET status=?, updated=? WHERE id=? AND status='deploying'", (status, time.time(), tid))


def release(batch_id):
    """Ship a whole release at once. Returns the changed files on a manual floor, else None."""
    b = store.one("SELECT * FROM batches WHERE id=?", (batch_id,))
    if not b or b["status"] != "open":
        raise StepError("This release isn't open")
    info = release_info(batch_id)
    if not info["ready"]:
        raise StepError(f"R-{batch_id} isn't ready: {info['approved']} of {info['total']} tickets approved")
    ts = release_tasks(batch_id)
    ids = [t["id"] for t in ts]
    last = ts[-1]
    floor = store.one("SELECT * FROM floors WHERE id=?", (b["floor_id"],))
    mode = deploy_mode(floor)
    store.ex("UPDATE batches SET status='releasing', updated=? WHERE id=?", (time.time(), batch_id))
    for tid in ids:
        update_ticket(tid, status="deploying")
    log(last, "info", f"Releasing R-{batch_id}: " + ", ".join(f"T-{i}" for i in ids))
    try:
        wt = ensure_worktree(floor, last, None)
        conflict = rebase_on_main(floor, last, wt)
        if conflict:   # the newest ticket resolves it, against the latest main
            _release_back([i for i in ids if i != last["id"]])
            update_ticket(last["id"], base_sha=None)
            send_back_conflict(last, conflict)
            return None
        diff = sh(["git", "diff", f"{ticket_base(floor)}...HEAD"], wt, last, show=False)
        bad = reserved_paths(diff) or floor_reserved_paths(diff, floor, "\n".join(t["text"] for t in ts))
        if bad:
            raise StepError("The release touches reserved paths: " + ", ".join(bad)
                            + ". Change them by hand or name them in a ticket, then release again.")
        files = changed_files(wt, floor)
        passed, tests = run_test_suite(wt)
        if not passed:
            _release_back([i for i in ids if i != last["id"]])
            update_ticket(last["id"], status="todo", base_sha=None,
                          feedback=f"Tests of the whole release R-{batch_id} failed after rebasing onto main. "
                                   f"Fix them against the latest main:\n{tests}")
            log(last, "info", "Release tests failed, sent the newest ticket back to the developers")
            return None
        remove_worktree(floor, last)
        title = f"Release R-{batch_id}: {len(ids)} ticket{'s' if len(ids) != 1 else ''}"
        body = "\n".join(f"- T-{t['id']}: {t['text'].split(ATTACH_MARK)[0].splitlines()[0][:120]}" for t in ts)
        pr_url = b["pr_url"]
        with git_lock(floor["id"]):
            if floor["github"]:
                if not pr_url:
                    pr_url = sh(["gh", "pr", "create", "--base", floor["main_branch"], "--head", last["branch"],
                                 "--title", title, "--body", body + "\n\n_Released by A Team_"],
                                floor["path"], last, account=floor["gh_account"]).splitlines()[-1]
                    store.ex("UPDATE batches SET pr_url=? WHERE id=?", (pr_url, batch_id))
                    log(last, "ok", f"PR opened: {pr_url}")
                sh(["gh", "pr", "merge", pr_url, "--squash", "--delete-branch"], floor["path"], last,
                   account=floor["gh_account"])
                sh(["git", "pull", "--ff-only"], floor["path"], last, account=floor["gh_account"])
            else:
                sh(["git", "merge", "--no-ff", last["branch"], "-m", title], floor["path"], last)
                sh(["git", "branch", "-D", last["branch"]], floor["path"], last)
            sha = sh(["git", "rev-parse", "HEAD"], floor["path"], show=False)
            if mode == "command" and floor["deploy_cmd"]:
                out = sh(["powershell", "-NoProfile", "-Command", floor["deploy_cmd"]], floor["path"], last)
                if out:
                    log(last, "info", out[-800:])
        store.ex("UPDATE batches SET status='released', updated=? WHERE id=?", (time.time(), batch_id))
        for tid in ids:
            store.ex("UPDATE tickets SET pr_url=? WHERE id=?", (pr_url, tid))
        if mode == "manual":
            plan = json.dumps(hand_deploy_plan(floor, files, sha, ids))
            for tid in ids:
                update_ticket(tid, status="awaiting_hand_deploy", deploy_plan=plan)
            log(last, "me", f"R-{batch_id} merged into {floor['main_branch']} as one commit. Run the deploy steps "
                            "on the card once, then press ✓ Mark shipped.")
            return files
        now = time.time()
        for tid in ids:
            update_ticket(tid, status="done", shipped_at=now)
        log(last, "ok", f"R-{batch_id} shipped to {floor['main_branch']} ✔ ({len(ids)} tickets)")
        if is_self_floor(floor):
            try:
                self_update(floor, last)
            except StepError:
                pass
        return None
    except Exception as e:
        log(last, "err", f"Release R-{batch_id} failed: {e}")
        _release_back(ids)
        store.ex("UPDATE batches SET status='open', updated=? WHERE id=? AND status='releasing'", (time.time(), batch_id))
        return None


def drop_release_ticket(ticket_id):
    """Before deleting a release ticket: take its commits off the shared branch. Only the newest ticket
    with work on the branch can go (later ones build on it). Raises StepError if it can't."""
    t = store.one("SELECT * FROM tickets WHERE id=?", (ticket_id,))
    if not t or not t.get("batch_id") or not t.get("base_sha") or t["status"] not in ("todo", "failed"):
        return
    later = store.one("SELECT id FROM tickets WHERE batch_id=? AND id>? AND base_sha IS NOT NULL ORDER BY id LIMIT 1",
                      (t["batch_id"], t["id"]))
    if later:
        raise StepError(f"T-{later['id']} builds on T-{t['id']} in the same release. Delete T-{later['id']} first.")
    floor = store.one("SELECT * FROM floors WHERE id=?", (t["floor_id"],))
    wt = worktree_path(t)
    if wt.exists():
        sh(["git", "reset", "--hard", t["base_sha"]], wt, t)
        sh(["git", "clean", "-fd"], wt, show=False)
        if floor.get("github"):
            try:
                sh(["git", "push", "--force", "origin", t["branch"]], wt, t, account=floor.get("gh_account"))
            except StepError:
                pass   # the branch may not be on GitHub yet
    log(t, "info", f"Took T-{t['id']}'s work off the release branch")


# ----------------------------------------------------------------------------
# Self-update: when the team ships a change to A Team itself, apply it to the
# running app (pull the code, and restart if server code changed).
# ----------------------------------------------------------------------------
def _repo_slug(url):
    m = re.search(r"github\.com[:/]([\w.-]+/[\w.-]+?)(\.git)?/?$", url or "")
    return m.group(1).lower() if m else None


def is_self_floor(floor):
    """Is this workspace the repo A Team itself runs from?"""
    if not floor.get("github") or not (HERE / ".git").exists():
        return False
    origin = subprocess.run(["git", "remote", "get-url", "origin"], cwd=HERE,
                            capture_output=True, text=True).stdout.strip()
    return _repo_slug(origin) == floor["github"].lower()


PLATFORM_WORDS = re.compile(
    r"\b(a[ -]team|agents?|workspaces?|the board|deploy button|r&d tab|usage page|tickets?|heartbeat|attachments?)\b",
    re.IGNORECASE)


def looks_like_platform(text):
    """Does this request sound like it's about A Team itself (not the workspace's own project)?"""
    return bool(PLATFORM_WORDS.search(text or ""))


def app_version():
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=HERE, capture_output=True, text=True).stdout.strip()


def self_floor():
    return next((f for f in store.q("SELECT * FROM floors") if is_self_floor(f)), None)


def file_platform(ticket_id):
    """File a ticket about A Team itself (something that broke while using it on another
    workspace) as a new ticket on A Team's own workspace. Filing it twice returns the first copy."""
    t = store.one("SELECT * FROM tickets WHERE id=?", (ticket_id,))
    if not t:
        raise StepError("No such ticket")
    own = self_floor()
    if not own:
        raise StepError("Office's own workspace isn't added yet")
    if t["floor_id"] == own["id"]:
        raise StepError(f"T-{t['id']} is already on {own['name']}")
    src = store.one("SELECT name FROM floors WHERE id=?", (t["floor_id"],)) or {}
    mark = f"[From T-{t['id']}"
    dup = store.one("SELECT id FROM tickets WHERE floor_id=? AND text LIKE ? ORDER BY id LIMIT 1",
                    (own["id"], mark + " %"))
    if dup:
        return dup["id"]
    new_id = store.add_tasks(own["id"], [f"{mark} on {src.get('name', '?')}] {t['text']}"])[0]
    log(t, "info", f"Filed T-{t['id']} on {own['name']} as T-{new_id}")
    return new_id


def self_update(floor=None, t=None):
    """Returns a short status message. t (a ticket) only decides where the log lines go."""
    floor = floor or self_floor() or {}
    try:
        old = app_version()
        sh(["git", "pull", "--ff-only"], HERE, t, account=floor.get("gh_account"))
        new = app_version()
        if old == new:
            return "Office is already up to date"
        changed = sh(["git", "diff", "--name-only", old, new], HERE, show=False).splitlines()
        store.kv_set("app_version", new)          # open dashboards see this and reload
        log(t, "ok", f"Office updated itself to {new[:7]} ({len(changed)} files)")
        if any(f.endswith(".py") for f in changed):
            log(t, "info", "Server code changed. Restarting A Team in 3 seconds…")
            threading.Timer(3, restart_self).start()
            return f"Updated to {new[:7]}. Restarting…"
        return f"Updated to {new[:7]}"
    except Exception as e:
        log(t, "err", f"Couldn't update the running Office: {e}. "
                      f"Run `git pull` in the a-team folder and restart.")
        raise StepError(f"Update failed: {e}")


def restart_self():
    """Replace this process with a fresh copy of itself (new code, same arguments)."""
    import sys
    print("Restarting to load new code…", flush=True)
    os.execv(sys.executable, [sys.executable] + sys.argv)


# ----------------------------------------------------------------------------
# Heartbeat: the orchestrator
# ----------------------------------------------------------------------------
def _work(agent, ticket, job):
    try:
        job(agent, ticket)
    finally:
        busy.pop(agent["id"], None)


def heartbeat(is_logged_in):
    """is_logged_in(account_id) -> bool. Floors whose Claude account is signed out just wait."""
    while True:
        try:
            if True:
                agents = store.q("""SELECT a.* FROM agents a JOIN floors f ON f.id=a.floor_id
                                    WHERE a.enabled=1 AND f.state='ready' ORDER BY a.id""")
                for a in agents:
                    if a["id"] in busy or not is_logged_in(floor_claude(a["floor_id"])):
                        continue
                    # questions first: they're quick and you're waiting for the answer
                    t = store.claim(a["floor_id"], "todo", "answering", a["id"], kind="ask")
                    if t:
                        busy[a["id"]] = {"ticket": t["id"], "since": time.time(), "activity": "Thinking…"}
                        threading.Thread(target=_work, args=(a, t, ask_job), daemon=True).start()
                        continue
                    if a["role"] == "dev":   # plans first: they unlock several dev tickets
                        t, job = store.claim(a["floor_id"], "todo", "in_progress", a["id"], kind="plan"), plan_job
                        if not t:
                            t, job = store.claim(a["floor_id"], "todo", "in_progress", a["id"], kind="report"), report_job
                        if not t:
                            t, job = store.claim(a["floor_id"], "todo", "in_progress", a["id"]), dev_job
                    else:
                        t, job = store.claim(a["floor_id"], "review", "reviewing", a["id"]), review_job
                    if t:
                        busy[a["id"]] = {"ticket": t["id"], "since": time.time(),
                                         "activity": "Starting…"}
                        threading.Thread(target=_work, args=(a, t, job), daemon=True).start()
        except Exception as e:
            print("heartbeat error:", e)
        time.sleep(HEARTBEAT_SECONDS)


# ----------------------------------------------------------------------------
# GitHub: connect repos as floors
# ----------------------------------------------------------------------------
def gh_user():
    accts = gh_accounts()
    active = next((a for a in accts if a["active"]), None)
    return active["login"] if active else None


def gh_accounts():
    """All GitHub accounts signed in on this computer: [{login, active, ok}]."""
    p = subprocess.run(["gh", "auth", "status", "--json", "hosts"], capture_output=True, text=True)
    try:
        hosts = json.loads(p.stdout or "{}").get("hosts", {})
    except json.JSONDecodeError:
        return []
    return [{"login": a["login"], "active": bool(a.get("active")), "ok": a.get("state") == "success"}
            for a in hosts.get("github.com", [])]


def gh_switch(login):
    sh(["gh", "auth", "switch", "--hostname", "github.com", "--user", login], HERE)


def gh_logout(login):
    sh(["gh", "auth", "logout", "--hostname", "github.com", "--user", login], HERE)
    _tokens.pop(login, None)


def gh_repos(login=None):
    """Repos of one account + of every org it belongs to (e.g. your company's)."""
    env = gh_env(login)
    owners = [None] + [o for o in subprocess.run(
        ["gh", "api", "user/orgs", "--jq", ".[].login"], capture_output=True, text=True, env=env
    ).stdout.split() if o]
    repos = []
    for owner in owners:
        args = ["gh", "repo", "list"] + ([owner] if owner else []) + \
               ["--limit", "200", "--json", "nameWithOwner,isPrivate,description,updatedAt"]
        p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", env=env)
        if p.returncode == 0:
            repos += json.loads(p.stdout or "[]")
    return sorted(repos, key=lambda r: r.get("updatedAt") or "", reverse=True)


def add_github_floor(full_name, account=None):
    full_name = full_name.strip().removeprefix("https://github.com/").removesuffix(".git").strip("/")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", full_name):
        raise ValueError("Use the form owner/repo")
    name = full_name.split("/")[1]
    if store.one("SELECT id FROM floors WHERE name=?", (name,)):
        raise ValueError(f"A workspace called '{name}' already exists")
    path = FLOORS_DIR / name
    account = account or gh_user()
    fid = store.ex("INSERT INTO floors (name, path, github, gh_account, deploy_mode, state, state_msg, created) "
                   "VALUES (?,?,?,?,?,?,?,?)",
                   (name, str(path), full_name, account, default_deploy_mode({"github": full_name}),
                    "cloning", f"Cloning from GitHub as @{account}…", time.time()))
    store.add_default_agents(fid)

    def clone():
        try:
            if not (path / ".git").exists():
                sh(["git", "clone", f"https://github.com/{full_name}.git", path], FLOORS_DIR, account=account)
            branch = sh(["gh", "repo", "view", full_name, "--json", "defaultBranchRef",
                         "--jq", ".defaultBranchRef.name"], path, account=account) or "main"
            store.ex("UPDATE floors SET state='ready', state_msg=NULL, main_branch=? WHERE id=?", (branch, fid))
        except Exception as e:
            store.ex("UPDATE floors SET state='error', state_msg=? WHERE id=?", (str(e)[:500], fid))

    threading.Thread(target=clone, daemon=True).start()
    return fid


def add_local_floor(path_str):
    path = Path(path_str.strip().strip('"'))
    if not (path / ".git").exists():
        raise ValueError(f"No git repo found at {path}")
    name = path.name
    if store.one("SELECT id FROM floors WHERE name=?", (name,)):
        raise ValueError(f"A workspace called '{name}' already exists")
    branch = sh(["git", "branch", "--show-current"], path) or "main"
    remote = subprocess.run(["git", "remote", "get-url", "origin"], cwd=path,
                            capture_output=True, text=True).stdout.strip()
    m = re.search(r"github\.com[:/]([\w.-]+/[\w.-]+?)(\.git)?$", remote)
    github = m.group(1) if m else None
    fid = store.ex("INSERT INTO floors (name, path, github, gh_account, main_branch, deploy_mode, created) "
                   "VALUES (?,?,?,?,?,?,?)",
                   (name, str(path), github, gh_user() if m else None, branch,
                    default_deploy_mode({"github": github}), time.time()))
    store.add_default_agents(fid)
    return fid
