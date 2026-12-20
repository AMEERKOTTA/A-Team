# A Team

A local, multi-agent dev team. Each **workspace** (called `floor` in the code) is a project
(a GitHub repo or a local folder). Agents (headless Claude Code sessions) pick up tickets from
the board, work in parallel in their own git worktrees, review each other's work, and wait for
the owner to press **Deploy**.

Owner: AMEERKOTTA. Repo: https://github.com/AMEERKOTTA/A-Team. Runs on Windows, at http://localhost:8000.

## Run

```powershell
python server.py          # http://localhost:8000
python -m unittest discover tests
```

- Python 3.10+, **standard library only**: never add a pip dependency.
- Needs the `claude` CLI (signed in), `git`, and `gh` (for GitHub workspaces).
- Preview config: `.claude/launch.json` in the parent folder, name `a-team`.

## Files

| File | What it holds |
|---|---|
| `server.py` | `ThreadingHTTPServer`, JSON API (`/api/...`, `match` routing), `state()` for the UI, usage stats, Claude/GitHub login handling. `ValueError` / `StepError` → HTTP 400. |
| `engine.py` | Everything agents do: `run_claude`, worktrees, `dev_job`, `review_job`, `ask_job`, `plan_job`, `report_job`, `deploy`, self-update, the `heartbeat` loop, GitHub / Claude accounts, attachments. |
| `store.py` | SQLite (`team.db`): tables, migrations, `claim()`, `log()`, `kv`. |
| `public/` | `index.html`, `style.css`, `app.js`: a vanilla JS dashboard that polls `/api/state` every 1.5 s. No build step, no framework. |
| `tests/` | `unittest` tests (in-memory SQLite by swapping `store._conn`). |

Runtime data, which is gitignored and never committed: `team.db*`, `floors/` (workspace clones),
`worktrees/`, `attachments/`, `shots/`.

## Core concepts

- **Ticket flow**: `todo → in_progress → review → reviewing → awaiting_deploy → deploying → done`
  (also `failed`, `backlog`). Ask tickets: `todo → answering → answered`.
  On startup `store.init()` moves any in-flight status back (e.g. `in_progress → todo`).
- **Heartbeat** (every 3 s): for each enabled, idle agent whose workspace's Claude account is signed in,
  it claims work atomically with `store.claim()`. Ask tickets come first, then dev `todo` or reviewer `review`.
- **Roles and tools** (`TOOLS` in `engine.py`): dev = edit and run tests/git inspect; reviewer = read only;
  ask = read + web. Agents run headless (`claude -p --output-format stream-json`), so **a tool that
  needs approval simply fails**: nobody is there to approve it.
- **Worktrees**: one per ticket at `worktrees/floor-<id>/T-<id>`, branch `agent/t-<id>`. Use the
  per-floor `git_lock(floor_id)` around worktree, merge and rebase operations.
- **Review**: `git diff main...HEAD`. APPROVED → `awaiting_deploy`, otherwise back to `todo` with
  feedback (at most `MAX_ATTEMPTS`). Limits: `CLAUDE_TIMEOUT` per run and `MAX_ATTEMPTS` per ticket.
  There is deliberately no per-ticket token cap (the plan's own limits are the budget).
- **Deploy**: `gh pr merge --squash --delete-branch` + pull (or a local merge), then by the workspace's
  `deploy_mode`: `command` runs `deploy_cmd`, `none` goes to `done`, `manual` (the default for every
  workspace except A Team's own) stops at `awaiting_hand_deploy` until the owner marks it deployed.
- **Self-update**: deploying to the workspace whose GitHub matches this repo's origin pulls into
  the running app and restarts it (`os.execv`) if any `.py` changed. The UI reloads when
  `app_version` changes.
- **Accounts**:
  - Multiple GitHub accounts: each workspace has a `gh_account`. Remote git operations use
    `GH_TOKEN` + `GIT_VIA_GH`.
  - Multiple Claude accounts: each has its own `CLAUDE_CONFIG_DIR` under `~/.a-team/claude-accounts`;
    `main` = `~/.claude`.
  - Plan limits are stored per account in `kv` (`plan_limits:<account>`).

## Rules for changes

- Keep it dependency-free (Python stdlib, vanilla JS/CSS).
- DB changes go through migrations in `store.init()` (check `PRAGMA table_info` before `ALTER TABLE`).
  Never drop or rewrite existing user data.
- Every bug fix comes with a `unittest` in `tests/` that would have caught it.
- Keep `print`/log output UTF-8 safe. Windows `cp1252` once crashed a review: stdout is reconfigured
  to UTF-8, and `store.log` wraps its print in a try.
- UI words: say "Workspace", not "Floor" (internal names stay `floor`). Support light, dark and auto themes.
- The app is called **Office** in everything the owner sees (title, header, notifications, messages), with a
  name of the day under it (`DAILY_NAMES` in `app.js`). The repo, folder and code names stay `a-team`.
- Don't re-render a view while the user is typing in it (`setHTML` guard in `app.js`).
- Agents that are blocked must say so plainly (a `NEEDS:` line), never loop through workarounds.
- Never commit secrets, `.env`, `team.db`, or anything under `floors/`, `worktrees/` or `attachments/`.
- Commits and pushes happen only when the owner approves.

## Known gaps and next work

- **Security**: any website the owner visits can POST to `localhost:8000`. Add a same-origin
  (`Origin`/`Host`) check in `do_POST`.
- **Attachments**: `.docx`/`.xlsx`/`.pptx` can't be read by Claude's Read tool. Extract their text at
  upload with `zipfile` + `xml.etree` into a `<name>.txt` sidecar.
- Run the test suite as a gate before Deploy, not only in the reviewer's head.
- The folder lives in OneDrive: "Permission denied" on `.git/worktrees` pruning is harmless, but
  moving it to e.g. `C:\dev\a-team` is better.

## How A Team is developed

Dogfooding: the owner uses A Team for real projects (my.mbal.ae, iO Kitchens reports, …). When
something breaks, they file it as a ticket on the **A-Team** workspace. Keep each ticket small
and about one problem. Fix the type of failure rather than the one case, and add a test.
