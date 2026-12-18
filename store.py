"""
store.py - the team's memory (a SQLite database).

Tables:
  floors   one row per project / git repo
  agents   who works on which floor, with what role and model
  tickets  the work queue (this is the "memory", not a chat window)
  runs     one row per Claude call: tokens, cost, duration -> the Usage page
  logs     what you see in the live log
  kv       small key/value settings (e.g. latest plan-limit info)
  daily_drops  the daily suggestions, with their date and status (tried / skipped)
  floor_extras skills / connectors enabled per floor (created by a migration in init())
"""

import json
import re
import sqlite3
import threading
import time
from pathlib import Path

HERE = Path(__file__).parent
DB_PATH = HERE / "team.db"
_lock = threading.RLock()
_conn = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
_conn.row_factory = sqlite3.Row

SCHEMA = """
CREATE TABLE IF NOT EXISTS floors (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    path        TEXT NOT NULL,          -- local folder of the git repo
    github      TEXT,                   -- "owner/repo" if connected to GitHub (enables real PRs)
    main_branch TEXT NOT NULL DEFAULT 'main',
    deploy_cmd  TEXT,                   -- optional command run after merge, e.g. "npm run deploy"
    deploy_mode TEXT NOT NULL DEFAULT 'manual',  -- manual | command | none (what happens after the merge)
    deploy_steps TEXT,                  -- JSON list of steps
    state      TEXT NOT NULL DEFAULT 'ready',   -- cloning | ready | error
    state_msg   TEXT,
    created     REAL
);
CREATE TABLE IF NOT EXISTS agents (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    name      TEXT NOT NULL,
    role      TEXT NOT NULL,            -- dev | reviewer
    floor_id  INTEGER NOT NULL,
    model     TEXT,                     -- sonnet | opus | haiku | NULL = CLI default
    enabled   INTEGER NOT NULL DEFAULT 1,
    created   REAL
);
CREATE TABLE IF NOT EXISTS tickets (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    floor_id  INTEGER NOT NULL,
    text      TEXT NOT NULL,
    status    TEXT NOT NULL DEFAULT 'todo',
              -- todo | in_progress | review | reviewing | awaiting_deploy | deploying | done | failed
              -- awaiting_hand_deploy = merged, waiting for you to run the deploy commands
              -- (report tasks end in delivered | blocked)
    branch    TEXT,
    pr_url    TEXT,
    attempts  INTEGER NOT NULL DEFAULT 0,
    feedback  TEXT,
    agent_id  INTEGER,                  -- agent currently/last working on it
    batch_id  INTEGER,                  -- release it ships with (see batches), NULL = on its own
    base_sha  TEXT,                     -- release tickets: branch HEAD before this ticket's work
    created   REAL,
    updated   REAL
);
CREATE TABLE IF NOT EXISTS batches (    -- releases: tickets that ship together in one PR / merge / deploy
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    floor_id INTEGER NOT NULL,
    branch   TEXT,
    status   TEXT NOT NULL DEFAULT 'open',   -- open | releasing | released
    pr_url   TEXT,
    created  REAL,
    updated  REAL
);
CREATE TABLE IF NOT EXISTS runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id     INTEGER, agent_id INTEGER, floor_id INTEGER,
    role          TEXT, model TEXT,
    started       REAL, duration_ms INTEGER,
    input_tokens  INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0,
    cache_read    INTEGER DEFAULT 0, cache_write   INTEGER DEFAULT 0,
    cost_usd      REAL DEFAULT 0,
    ok            INTEGER,
    claude_account TEXT, session_id TEXT, cwd TEXT
);
CREATE TABLE IF NOT EXISTS logs (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER, floor_id INTEGER, agent_id INTEGER,
    ts        REAL, kind TEXT, text TEXT
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS claude_accounts (  -- each one = its own Claude login (Pro, Max, ...)
    id         TEXT PRIMARY KEY,             -- short slug, e.g. "main", "max"
    label      TEXT NOT NULL,
    config_dir TEXT,                         -- NULL = the normal ~/.claude login
    created    REAL
);
CREATE TABLE IF NOT EXISTS messages (       -- the conversation of an "Ask" ticket
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER NOT NULL,
    who       TEXT NOT NULL,                -- you | agent
    agent_id  INTEGER,
    text      TEXT NOT NULL,
    tasks     TEXT,                         -- JSON list of suggested tasks the agent proposed
    ts        REAL
);
CREATE TABLE IF NOT EXISTS daily_drops (    -- the daily suggestions, kept so you can see how much you've caught up
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    floor_id  INTEGER,
    day       TEXT NOT NULL,                -- "YYYY-MM-DD" the suggestion was made for
    text      TEXT NOT NULL,
    status    TEXT NOT NULL DEFAULT 'new',  -- new | tried | skipped
    created   REAL,
    updated   REAL,
    UNIQUE (floor_id, day, text)
);
"""


def q(sql, args=()):
    with _lock:
        return [dict(r) for r in _conn.execute(sql, args).fetchall()]


def one(sql, args=()):
    rows = q(sql, args)
    return rows[0] if rows else None


def ex(sql, args=()):
    with _lock:
        return _conn.execute(sql, args).lastrowid


def init():
    with _lock:
        _conn.executescript(SCHEMA)
        # migrations for databases created by older versions
        cols = [r[1] for r in _conn.execute("PRAGMA table_info(floors)")]
        if "gh_account" not in cols:   # which GitHub account this floor uses
            _conn.execute("ALTER TABLE floors ADD COLUMN gh_account TEXT")
        if "claude_account" not in cols:   # which Claude login this floor's agents use (NULL = default)
            _conn.execute("ALTER TABLE floors ADD COLUMN claude_account TEXT")
        rcols = [r[1] for r in _conn.execute("PRAGMA table_info(runs)")]
        if "claude_account" not in rcols:
            _conn.execute("ALTER TABLE runs ADD COLUMN claude_account TEXT")
        if "session_id" not in rcols:   # the Claude Code session, so the owner can read or continue it
            _conn.execute("ALTER TABLE runs ADD COLUMN session_id TEXT")
        if "cwd" not in rcols:          # the folder it ran in (claude --resume looks up sessions by folder)
            _conn.execute("ALTER TABLE runs ADD COLUMN cwd TEXT")
        if not _conn.execute("SELECT 1 FROM claude_accounts").fetchone():
            _conn.execute("INSERT INTO claude_accounts (id, label, config_dir, created) VALUES ('main', 'Main', NULL, ?)",
                          (time.time(),))
        tcols = [r[1] for r in _conn.execute("PRAGMA table_info(tickets)")]
        if "kind" not in tcols:        # task = change code, ask = just answer, plan = split into tasks
            _conn.execute("ALTER TABLE tickets ADD COLUMN kind TEXT NOT NULL DEFAULT 'task'")
        if "session_id" not in tcols:  # Claude session, so follow-up questions keep context
            _conn.execute("ALTER TABLE tickets ADD COLUMN session_id TEXT")
        if "tests" not in tcols:       # last test run result: passed | failed | NULL (not run)
            _conn.execute("ALTER TABLE tickets ADD COLUMN tests TEXT")
        if "shipped_at" not in tcols:  # when the ticket was deployed (status -> done)
            _conn.execute("ALTER TABLE tickets ADD COLUMN shipped_at REAL")
            _conn.execute("UPDATE tickets SET shipped_at=updated WHERE status='done'")
        if "files" not in tcols:       # report tasks: JSON list of the files they delivered
            _conn.execute("ALTER TABLE tickets ADD COLUMN files TEXT")
        if "result" not in tcols:      # report tasks: the agent's short summary
            _conn.execute("ALTER TABLE tickets ADD COLUMN result TEXT")
        if "platform_issue" not in tcols:  # PLATFORM: lines agents reported about A Team itself
            _conn.execute("ALTER TABLE tickets ADD COLUMN platform_issue TEXT")
        if "report_cfg" not in cols:   # JSON report settings of this floor (output_dir, work_dir, preflight...)
            _conn.execute("ALTER TABLE floors ADD COLUMN report_cfg TEXT")
        # How a floor goes live after A Team merges (engine.deploy):
        #   manual  = A Team merges, then shows you the commands; nothing is "shipped" until you say so
        #   command = run deploy_cmd after the merge    none = the merge is the deploy (e.g. A Team itself)
        if "deploy_mode" not in cols:
            _conn.execute("ALTER TABLE floors ADD COLUMN deploy_mode TEXT NOT NULL DEFAULT 'manual'")
            _conn.execute("UPDATE floors SET deploy_mode='command' WHERE deploy_cmd IS NOT NULL")
        if "deploy_steps" not in cols:   # JSON [{"name", "cmd", "when"?}] shown on the card for manual deploys
            _conn.execute("ALTER TABLE floors ADD COLUMN deploy_steps TEXT")
        if "work_path" not in cols:      # YOUR working clone of the repo (not A Team's floor clone)
            _conn.execute("ALTER TABLE floors ADD COLUMN work_path TEXT")
        if "reserved" not in cols:       # JSON list of paths agents may not change; NULL = default for the mode
            _conn.execute("ALTER TABLE floors ADD COLUMN reserved TEXT")
        if "deploy_plan" not in tcols:   # manual deploys: the commands to run, changed dirs, clone warnings (JSON)
            _conn.execute("ALTER TABLE tickets ADD COLUMN deploy_plan TEXT")
        if "tests_note" not in tcols:    # what the test run covered, e.g. "pytest · 0 of 1 changed files covered"
            _conn.execute("ALTER TABLE tickets ADD COLUMN tests_note TEXT")
        # Releases: tickets that ship together (one branch, one PR, one merge, one deploy).
        # Their tickets run one after another on the shared branch; approved ones wait as 'batched'.
        if "batch_id" not in tcols:
            _conn.execute("ALTER TABLE tickets ADD COLUMN batch_id INTEGER")
        if "base_sha" not in tcols:      # release tickets: the branch HEAD before this ticket's work (its diff starts here)
            _conn.execute("ALTER TABLE tickets ADD COLUMN base_sha TEXT")
        # (the batches table itself is in SCHEMA)
        # skills / connectors turned on for a floor, with optional per-floor settings
        _conn.execute("""CREATE TABLE IF NOT EXISTS floor_extras (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            floor_id       INTEGER NOT NULL,
            kind           TEXT NOT NULL CHECK (kind IN ('skill', 'connector')),
            name           TEXT NOT NULL,
            enabled        INTEGER NOT NULL DEFAULT 1,
            overrides_json TEXT,                 -- JSON settings that override the defaults
            UNIQUE (floor_id, kind, name))""")
    old = kv_get("plan_limits")                 # older versions kept one global plan-limit record
    if old and not kv_get("plan_limits:main"):
        kv_set("plan_limits:main", old)
    if not kv_get("seeded"):           # only ever seed a brand-new database
        if not q("SELECT id FROM floors"):
            seed()
        kv_set("seeded", True)
    # anything interrupted by a restart goes back to the queue.
    # (awaiting_hand_deploy is left alone: the merge really happened, re-merging would fail)
    ex("UPDATE tickets SET status='todo' WHERE status='in_progress'")
    ex("UPDATE tickets SET status='review' WHERE status='reviewing'")
    ex("UPDATE tickets SET status='batched' WHERE status='deploying' AND batch_id IS NOT NULL")
    ex("UPDATE batches SET status='open' WHERE status='releasing'")
    ex("UPDATE tickets SET status='awaiting_deploy' WHERE status='deploying'")
    ex("UPDATE tickets SET status='todo' WHERE status='answering'")


def seed():
    """First run: one practice floor with a Dev and a Reviewer."""
    now = time.time()
    fid = ex("INSERT INTO floors (name, path, main_branch, created) VALUES (?,?,?,?)",
             ("sandbox-repo", str(HERE / "floors" / "sandbox-repo"), "main", now))
    add_default_agents(fid)
    # Bring over T-2 from v0 (its branch still exists) so it can be reviewed + deployed
    ex("INSERT INTO tickets (id, floor_id, text, status, branch, attempts, created, updated) "
       "VALUES (2, ?, 'create a calorie calculator', 'review', 'agent/t-2', 1, ?, ?)", (fid, now, now))


def add_default_agents(floor_id):
    now = time.time()
    ex("INSERT INTO agents (name, role, floor_id, created) VALUES ('Dev 1', 'dev', ?, ?)", (floor_id, now))
    ex("INSERT INTO agents (name, role, floor_id, created) VALUES ('Reviewer 1', 'reviewer', ?, ?)", (floor_id, now))


# Secrets never reach the activity log: PASSWORD=..., PGPASSWORD: ..., postgres://user:pass@host
_SECRETS = [(re.compile(r"""(?i)(\b\w*PASSWORD\w*["']?\s*[=:]\s*)("[^"]*"|'[^']*'|\S+)"""), r"\1***"),
            (re.compile(r"(\w+://[^:/@\s]+:)[^@\s]+@"), r"\1***@")]


def redact(text):
    for pat, repl in _SECRETS:
        text = pat.sub(repl, text)
    return text


def log(ticket, kind, text, agent_id=None):
    """ticket: a ticket dict (or None for floor-less messages)."""
    text = redact(str(text))
    tid = ticket["id"] if ticket else None
    fid = ticket["floor_id"] if ticket else None
    try:
        print(f"[T-{tid}] {text}")
    except Exception:
        pass   # never let console printing break an agent
    ex("INSERT INTO logs (ticket_id, floor_id, agent_id, ts, kind, text) VALUES (?,?,?,?,?,?)",
       (tid, fid, agent_id, time.time(), kind, text))


# Called as on_status(ticket_id, old_status, new_status) whenever update_ticket changes a status.
# The engine sets it (phone notifications); a failing callback never breaks an update.
on_status = None


def update_ticket(tid, **fields):
    fields["updated"] = time.time()
    old = None
    if "status" in fields and on_status:
        r = one("SELECT status FROM tickets WHERE id=?", (tid,))
        old = r["status"] if r else None
    sets = ", ".join(f"{k}=?" for k in fields)
    ex(f"UPDATE tickets SET {sets} WHERE id=?", (*fields.values(), tid))
    if "status" in fields and on_status and old != fields["status"]:
        try:
            on_status(tid, old, fields["status"])
        except Exception:
            pass


# A release ticket waits until every earlier task in its release is approved ('batched'):
# they share one branch, so P2 builds on P1's code and two agents never edit it at once.
RELEASE_WAIT = """ AND NOT EXISTS (SELECT 1 FROM tickets e WHERE t.batch_id IS NOT NULL AND e.batch_id=t.batch_id
                   AND e.kind='task' AND e.id<t.id AND e.status NOT IN ('batched','backlog'))"""


def claim(floor_id, from_status, to_status, agent_id, kind="task"):
    """Atomically take the oldest ticket in `from_status` so two agents never grab the same one."""
    with _lock:
        row = _conn.execute(
            "SELECT * FROM tickets t WHERE floor_id=? AND status=? AND kind=?" + RELEASE_WAIT + " ORDER BY id LIMIT 1",
            (floor_id, from_status, kind)).fetchone()
        if not row:
            return None
        _conn.execute("UPDATE tickets SET status=?, agent_id=?, updated=? WHERE id=?",
                      (to_status, agent_id, time.time(), row["id"]))
        t = dict(row)
        t["status"], t["agent_id"] = to_status, agent_id
        return t


def add_tasks(floor_id, texts, kinds=None, batch_id=None):
    """Queue one ticket per text (used by "plan" tickets). kinds: one per text, 'task' or 'manual'
    (manual = for you to do by hand, never sent to an agent). batch_id: put the tasks in that release
    (manual ones stay out of it). Returns the new ticket ids."""
    now = time.time()
    kinds = kinds or ["task"] * len(texts)
    branch = release_branch(batch_id) if batch_id else None
    return [ex("INSERT INTO tickets (floor_id, text, kind, batch_id, branch, created, updated) VALUES (?,?,?,?,?,?,?)",
               (floor_id, text, kind, batch_id if kind == "task" else None, branch if kind == "task" else None, now, now))
            for text, kind in zip(texts, kinds)]


def release_branch(batch_id):
    return f"agent/release-{batch_id}"


def open_release(floor_id):
    """The floor's open release (new tasks with "Release together" join it), made if there is none."""
    with _lock:
        row = _conn.execute("SELECT id FROM batches WHERE floor_id=? AND status='open' ORDER BY id DESC LIMIT 1",
                            (floor_id,)).fetchone()
        if row:
            return row["id"]
        now = time.time()
        bid = _conn.execute("INSERT INTO batches (floor_id, status, created, updated) VALUES (?, 'open', ?, ?)",
                            (floor_id, now, now)).lastrowid
        _conn.execute("UPDATE batches SET branch=? WHERE id=?", (release_branch(bid), bid))
        return bid


def add_daily_drop(floor_id, day, text):
    """Remember one suggestion for `day` ("YYYY-MM-DD"); the same suggestion twice on one day is ignored."""
    now = time.time()
    ex("INSERT OR IGNORE INTO daily_drops (floor_id, day, text, status, created, updated) VALUES (?,?,?,'new',?,?)",
       (floor_id, day, text, now, now))


def set_daily_drop_status(drop_id, status):
    if status not in ("new", "tried", "skipped"):
        raise ValueError(f"bad daily drop status: {status}")
    ex("UPDATE daily_drops SET status=?, updated=? WHERE id=?", (status, time.time(), drop_id))


def extras(floor_id):
    """The skills / connectors of one floor, skills first, then by name."""
    return q("SELECT * FROM floor_extras WHERE floor_id=? ORDER BY kind DESC, name COLLATE NOCASE", (floor_id,))


def _overrides(raw):
    """'' / None -> None; otherwise it must be a JSON object, stored pretty-printed."""
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        val = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"Settings are not valid JSON: {e}")
    if not isinstance(val, dict):
        raise ValueError("Settings must be a JSON object, e.g. {\"key\": \"value\"}")
    return json.dumps(val, indent=2)


def add_extra(floor_id, kind, name, overrides=None):
    """Turn a skill / connector on for a floor. Returns the new row id."""
    name = (name or "").strip()
    if kind not in ("skill", "connector"):
        raise ValueError("Pick skill or connector")
    if not name:
        raise ValueError("Give it a name")
    if one("SELECT 1 FROM floor_extras WHERE floor_id=? AND kind=? AND name=?", (floor_id, kind, name)):
        raise ValueError(f"This workspace already has the {kind} {name}")
    return ex("INSERT INTO floor_extras (floor_id, kind, name, overrides_json) VALUES (?,?,?,?)",
              (floor_id, kind, name, _overrides(overrides)))


def update_extra(extra_id, enabled=None, overrides=...):
    """Change enabled and/or the JSON settings of one skill / connector (only what is given)."""
    if not one("SELECT 1 FROM floor_extras WHERE id=?", (extra_id,)):
        raise ValueError("Skill / connector not found")
    if enabled is not None:
        ex("UPDATE floor_extras SET enabled=? WHERE id=?", (1 if enabled else 0, extra_id))
    if overrides is not ...:
        ex("UPDATE floor_extras SET overrides_json=? WHERE id=?", (_overrides(overrides), extra_id))


def remove_extra(extra_id):
    ex("DELETE FROM floor_extras WHERE id=?", (extra_id,))


def daily_drop_stats(floor_id=None):
    """Per-day counts of new / tried / skipped, newest first -> how much you've caught up over time."""
    where, args = ("WHERE floor_id=?", (floor_id,)) if floor_id is not None else ("", ())
    return q(f"SELECT day, COUNT(*) AS total, "
             f"SUM(status='tried') AS tried, SUM(status='skipped') AS skipped, SUM(status='new') AS new "
             f"FROM daily_drops {where} GROUP BY day ORDER BY day DESC", args)


def _week(col):
    """SQL for the Monday ("YYYY-MM-DD", local time) of the week a unix timestamp falls in."""
    return f"date({col},'unixepoch','localtime','weekday 0','-6 days')"


def weekly_stats():
    """Per-week tickets added / shipped / failed, review rounds, and runs / tokens / cost
    (plus cost per model and per agent), newest week first."""
    tok = "r.input_tokens+r.output_tokens+r.cache_read+r.cache_write"
    weeks = {}

    def week(w):
        return weeks.setdefault(w, {"week": w, "added": 0, "shipped": 0, "failed": 0, "review_rounds": 0,
                                    "runs": 0, "tokens": 0, "cost": 0.0, "by_model": [], "by_agent": []})

    for r in q(f"SELECT {_week('created')} AS w, COUNT(*) AS n, COALESCE(SUM(attempts),0) AS rounds "
               f"FROM tickets WHERE created IS NOT NULL GROUP BY w"):
        week(r["w"]).update(added=r["n"], review_rounds=r["rounds"])
    for r in q(f"SELECT {_week('updated')} AS w, SUM(status='done') AS shipped, SUM(status='failed') AS failed "
               f"FROM tickets WHERE updated IS NOT NULL AND status IN ('done','failed') GROUP BY w"):
        week(r["w"]).update(shipped=r["shipped"], failed=r["failed"])
    for r in q(f"SELECT {_week('r.started')} AS w, COUNT(*) AS runs, COALESCE(SUM({tok}),0) AS tokens, "
               f"COALESCE(SUM(r.cost_usd),0) AS cost FROM runs r WHERE r.started IS NOT NULL GROUP BY w"):
        week(r["w"]).update(runs=r["runs"], tokens=r["tokens"], cost=r["cost"])
    for r in q(f"SELECT {_week('r.started')} AS w, COALESCE(r.model,'default') AS model, "
               f"COALESCE(SUM(r.cost_usd),0) AS cost FROM runs r WHERE r.started IS NOT NULL "
               f"GROUP BY w, COALESCE(r.model,'default') ORDER BY cost DESC"):
        week(r["w"])["by_model"].append({"model": r["model"], "cost": r["cost"]})
    for r in q(f"SELECT {_week('r.started')} AS w, COALESCE(a.name, 'agent ' || r.agent_id) AS agent, "
               f"COALESCE(SUM(r.cost_usd),0) AS cost FROM runs r LEFT JOIN agents a ON a.id=r.agent_id "
               f"WHERE r.started IS NOT NULL GROUP BY w, r.agent_id ORDER BY cost DESC"):
        week(r["w"])["by_agent"].append({"agent": r["agent"], "cost": r["cost"]})
    return sorted(weeks.values(), key=lambda w: w["week"], reverse=True)


def kv_set(key, value):
    ex("INSERT OR REPLACE INTO kv (key, value) VALUES (?,?)", (key, json.dumps(value)))


def kv_get(key, default=None):
    r = one("SELECT value FROM kv WHERE key=?", (key,))
    return json.loads(r["value"]) if r else default
