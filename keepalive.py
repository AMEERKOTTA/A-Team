"""
keepalive.py - keeps A Team running on http://localhost:8000, on its own (no console, no Claude app).

Started at Windows sign-in by the "A Team" scheduled task (see README). Every 10 seconds it checks
that something answers on the port. If nothing does, it starts `server.py` again. It doesn't track
the server's process id, because when A Team updates itself, `os.execv` swaps in a new process.
Checking the port covers crashes, self-update restarts and a server that hangs.

Only one copy runs at a time (it holds 127.0.0.1:8001 as a lock). And server.py owns its port
exclusively and starts handing out work only once it has it, so a stray second server just exits.
Server output goes to logs/server.log; this script's own notes go to logs/keepalive.log.

    pythonw keepalive.py          # what the scheduled task runs
    python keepalive.py --once    # start A Team if it isn't running, then exit
"""

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PORT = 8000
LOCK_PORT = 8001
CHECK_EVERY = 10          # seconds between checks
HUNG_AFTER = 6            # this many failed checks in a row while our server still runs = hung, restart it
LOGS = HERE / "logs"
MAX_LOG = 5 * 1024 * 1024


def note(msg):
    LOGS.mkdir(exist_ok=True)
    with open(LOGS / "keepalive.log", "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")


def up():
    """Does anything accept connections on the A Team port?"""
    try:
        with socket.create_connection(("127.0.0.1", PORT), timeout=3):
            return True
    except OSError:
        return False


def python_exe():
    """The console python next to the pythonw running us. server.py needs a real stdout,
    which pythonw doesn't have."""
    exe = Path(sys.executable)
    console = exe.with_name("python.exe")
    return str(console if console.exists() else exe)


def start():
    LOGS.mkdir(exist_ok=True)
    log = LOGS / "server.log"
    if log.exists() and log.stat().st_size > MAX_LOG:      # keep one old log, start a fresh one
        log.replace(LOGS / "server.log.1")
    out = open(log, "a", encoding="utf-8")
    out.write(time.strftime("\n===== %Y-%m-%d %H:%M:%S starting A Team =====\n"))
    out.flush()
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
    p = subprocess.Popen([python_exe(), "server.py"], cwd=HERE, stdout=out, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, env=env,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    note(f"started A Team (pid {p.pid})")
    return p


def main():
    lock = socket.socket()
    try:
        lock.bind(("127.0.0.1", LOCK_PORT))
    except OSError:
        if "--once" not in sys.argv:
            return                       # another keepalive is already on duty
    if "--once" in sys.argv:
        if not up():
            start()
        return
    note("keepalive on duty")
    child, misses, seen = None, 0, False
    while True:
        if up():
            misses, seen = 0, True
        else:
            misses += 1
            alive = child is not None and child.poll() is None
            if not alive and seen and misses < 2:
                pass   # it was up a moment ago: give a self-update restart (os.execv) time to come back
            elif not alive:
                if child is not None:
                    note(f"A Team stopped (exit code {child.returncode}); starting it again")
                child, misses = start(), 0
            elif misses >= HUNG_AFTER:
                note("A Team isn't answering; restarting it")
                child.kill()
                child, misses = start(), 0
        time.sleep(CHECK_EVERY)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:      # pythonw has no console: leave a trace
        note(f"keepalive crashed: {e!r}")
        raise
