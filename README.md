# A-Team

**Your own AI agent team.** You describe work in a chat box; a team of Claude Code agents picks it up,
does it in its own git branch, reviews each other's work, opens a Pull Request, and waits for **you**
to press **Deploy**.

Each project is a **floor**. Each floor has its own **agents** (developers, reviewers).
Every ticket starts a fresh Claude session, so there's no context window filling up: the ticket and
the git history are the memory.

```
 You ──► Ticket ──► Dev agent ──► Reviewer ──► Awaiting deploy ──► You press Deploy ──► merged
                     (own branch)   (approve / reject → back to dev)
```

## Features

- **Board**: chat box + Kanban (Todo → In progress → Review → Awaiting deploy → Done) + live activity log
- **Team**: see which agent is working on what right now, hire/pause/remove agents, pick a model per agent (Haiku / Sonnet / Opus)
- **Usage**: tokens, API-equivalent cost, 14-day chart, per agent / floor / model, and your Claude plan's 5-hour / 7-day limits
- **Floors from GitHub**: pick a repo, it's cloned and gets a Dev + Reviewer; agents open real PRs
- **Multiple GitHub accounts**: each floor pushes and opens PRs as the account you choose
- **Multiple Claude accounts**: e.g. Pro + Max; each floor's agents run as the account you pick, with plan limits tracked per account
- **R&D mode**: read-only Q&A with follow-ups; suggested tasks become tickets in one click
- Light / dark / auto theme

## Requirements

- Python 3.10+ (standard library only, nothing to `pip install`)
- [Claude Code](https://claude.com/claude-code) CLI, signed in (`claude auth login`)
- git, and the [GitHub CLI](https://cli.github.com/) (`gh auth login`) for GitHub floors

## Run

```bash
python server.py
```

Open http://localhost:8000, then go to **Settings → Add a floor**.

### Keep it running (Windows)

`keepalive.py` starts A Team and starts it again within about 20 seconds if it stops: after a crash,
when it updates itself, or when it stops answering. A scheduled task runs it at sign-in, with no window:

```powershell
$dir = (Get-Location).Path
$pyw = (Get-Command pythonw).Source
Register-ScheduledTask -TaskName 'A Team' -Force `
  -Action (New-ScheduledTaskAction -Execute $pyw -Argument "`"$dir\keepalive.py`"" -WorkingDirectory $dir) `
  -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME) `
  -Settings (New-ScheduledTaskSettingsSet -ExecutionTimeLimit 0 -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries)
Start-ScheduledTask -TaskName 'A Team'
```

Logs: `logs/server.log` (A Team's output) and `logs/keepalive.log` (starts and restarts).
To stop A Team: `Stop-ScheduledTask -TaskName 'A Team'`, then end the `pythonw` and `python server.py` processes.
Only one A Team can run at a time: a second `server.py` sees port 8000 taken and exits.

## How it's built

| File | What it does |
|------|--------------|
| `store.py` | SQLite database: floors, agents, tickets, runs (token usage), logs |
| `engine.py` | The heartbeat loop, Dev/Reviewer jobs, git worktrees, deploy, GitHub accounts |
| `server.py` | Small HTTP server: dashboard + JSON API |
| `public/` | The dashboard (plain HTML/CSS/JS) |

Agents run as headless Claude Code: `claude -p --output-format stream-json`. Developers may
Read/Edit/Write files; reviewers may only read. Nothing is merged until you approve it.

Runtime data (`team.db`, `floors/`, `worktrees/`) stays local and is not committed.
