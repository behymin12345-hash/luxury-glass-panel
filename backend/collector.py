#!/usr/bin/env python3
"""Destinations collector for the Pasargard custom panel.

Tails the xray access log written by the `node` container
(/var/lib/pg-node/access.log, host path) and aggregates it into
SQLite (/opt/panel/destinations.db) for the panel backend to serve.

Only traffic through node 1 ("main", this server) is logged by xray;
other nodes are not visible here. Only domains/IPs are visible,
never full URLs (HTTPS hides the path).

Python stdlib only. Logs to stdout/stderr (journald).
"""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import time
from datetime import datetime, timezone

LOG_PATH = os.environ.get("XRAY_ACCESS_LOG", "/var/lib/pg-node/access.log")
LOG_ROTATED = LOG_PATH + ".1"
STATE_PATH = os.path.join(os.environ.get("PANEL_DATA_DIR", "/opt/luxury-panel"), "destinations.state")
DB_PATH = os.path.join(os.environ.get("PANEL_DATA_DIR", "/opt/luxury-panel"), "destinations.db")
POLL_SECONDS = 5
MAX_LOG_BYTES = 200 * 1024 * 1024  # 200 MB
MAX_RECENT_ROWS = 5000
ROTATE_WAIT_SECONDS = 10

# 2026/11/26 14:38:37.882678 from 127.0.0.1:36052 accepted tcp:one.one.one.one:443
#   [USA-Chain -> out-usa] email: 1120
# Timestamps are UTC. `email:` is the numeric Pasargard user id.
LINE_RE = re.compile(
    r"^(\d{4})/(\d{2})/(\d{2}) (\d{2}):(\d{2}):(\d{2})(?:\.\d+)? "
    r"from \S+ (accepted|rejected) (tcp|udp):(.+):(\d+) \[.*?\] email: (\d+)\s*$"
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS destinations(
  user_id INTEGER NOT NULL,
  domain TEXT NOT NULL,
  hits INTEGER NOT NULL DEFAULT 0,
  first_seen INTEGER NOT NULL,
  last_seen INTEGER NOT NULL,
  PRIMARY KEY(user_id, domain)
);
CREATE TABLE IF NOT EXISTS recent(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts INTEGER NOT NULL,
  user_id INTEGER NOT NULL,
  dest TEXT NOT NULL,
  proto TEXT NOT NULL,
  accepted INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_recent_ts ON recent(ts);
CREATE INDEX IF NOT EXISTS idx_dest_user ON destinations(user_id);
"""


def log(msg):
    print("[%s] %s" % (datetime.now(timezone.utc).isoformat(), msg), flush=True)


def load_state():
    try:
        with open(STATE_PATH, "r") as f:
            st = json.load(f)
        return {
            "inode": st.get("inode"),
            "offset": int(st.get("offset", 0)),
            "mode": st.get("mode", "rename"),
        }
    except Exception:
        return {"inode": None, "offset": 0, "mode": "rename"}


def save_state(st):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f)
    os.replace(tmp, STATE_PATH)


def db_connect():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    return conn


def parse_line(line):
    """Return (ts_epoch, user_id, dest, proto, accepted) or None."""
    m = LINE_RE.match(line)
    if not m:
        return None
    year, mon, day, hh, mm, ss = (int(m.group(i)) for i in range(1, 7))
    try:
        ts = int(datetime(year, mon, day, hh, mm, ss,
                          tzinfo=timezone.utc).timestamp())
    except ValueError:
        return None
    accepted = 1 if m.group(7) == "accepted" else 0
    proto = m.group(8)
    dest = m.group(9).strip()
    if not dest:
        return None
    try:
        user_id = int(m.group(11))
    except ValueError:
        return None
    return ts, user_id, dest, proto, accepted


def store_batch(conn, rows):
    """rows: list of parsed tuples. One transaction per poll cycle."""
    if not rows:
        return
    cur = conn.cursor()
    cur.executemany(
        "INSERT INTO destinations(user_id, domain, hits, first_seen, last_seen)"
        " VALUES (?, ?, 1, ?, ?)"
        " ON CONFLICT(user_id, domain) DO UPDATE"
        " SET hits = hits + 1, last_seen = excluded.last_seen",
        [(uid, dest, ts, ts) for (ts, uid, dest, proto, acc) in rows],
    )
    cur.executemany(
        "INSERT INTO recent(ts, user_id, dest, proto, accepted)"
        " VALUES (?, ?, ?, ?, ?)",
        [(ts, uid, dest, proto, acc) for (ts, uid, dest, proto, acc) in rows],
    )
    cur.execute(
        "DELETE FROM recent WHERE id <= "
        "(SELECT MAX(id) FROM recent) - ?",
        (MAX_RECENT_ROWS,),
    )
    conn.commit()


def xray_pid():
    """PID of xray inside the node container, or None."""
    try:
        r = subprocess.run(
            ["docker", "exec", "node", "pgrep", "-f", "xray -c stdin"],
            capture_output=True, text=True, timeout=15,
        )
        for line in r.stdout.splitlines():
            line = line.strip()
            if line.isdigit():
                return int(line)
    except Exception as e:
        log("xray pid lookup failed: %r" % e)
    return None


def wait_for_new_log(timeout=ROTATE_WAIT_SECONDS):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(LOG_PATH):
            return True
        time.sleep(0.5)
    return False


def rotate_log(state):
    """Rotate when the log exceeds MAX_LOG_BYTES. Returns updated state."""
    try:
        size = os.path.getsize(LOG_PATH)
    except FileNotFoundError:
        return state
    if size <= MAX_LOG_BYTES:
        return state
    log("log size %d > %d, rotating" % (size, MAX_LOG_BYTES))
    if state.get("mode", "rename") == "copytruncate":
        return rotate_copytruncate(state)
    # Preferred: rename + SIGUSR1 so xray reopens a fresh file.
    try:
        os.rename(LOG_PATH, LOG_ROTATED)
    except OSError as e:
        log("rename for rotation failed: %r" % e)
        return rotate_copytruncate(state)
    pid = xray_pid()
    if pid:
        try:
            subprocess.run(["docker", "exec", "node", "kill", "-USR1", str(pid)],
                           capture_output=True, timeout=15)
        except Exception as e:
            log("SIGUSR1 to xray pid %d failed: %r" % (pid, e))
    else:
        log("xray pid not found, cannot SIGUSR1")
    if wait_for_new_log():
        log("rotation ok: new access.log appeared")
        return {"inode": None, "offset": 0, "mode": "rename"}
    # Fallback: xray did not reopen; restore and copytruncate instead.
    log("no new access.log after SIGUSR1, falling back to copytruncate")
    try:
        os.rename(LOG_ROTATED, LOG_PATH)
    except OSError as e:
        log("restore after failed rotation failed: %r" % e)
        return {"inode": None, "offset": 0, "mode": "copytruncate"}
    state = rotate_copytruncate(state)
    state["mode"] = "copytruncate"
    return state


def rotate_copytruncate(state):
    """Copy the log aside, then truncate it in place (xray keeps its fd).
    Truncation can leave a sparse file with leading NUL bytes, which the
    tailer skips when reading."""
    try:
        shutil.copyfile(LOG_PATH, LOG_ROTATED)
        with open(LOG_PATH, "r+b") as f:
            f.truncate(0)
        log("copytruncate rotation ok")
    except OSError as e:
        log("copytruncate rotation failed: %r" % e)
    return {"inode": None, "offset": 0, "mode": "copytruncate"}


def tail_once(conn, state, partial):
    """Read new data since state offset; parse complete lines and store.
    Returns (new_state, new_partial)."""
    try:
        st = os.stat(LOG_PATH)
    except FileNotFoundError:
        return state, partial
    inode, size = st.st_ino, st.st_size
    offset = state.get("offset", 0)
    if state.get("inode") is not None and state["inode"] != inode:
        log("inode changed (%s -> %s), restarting from 0" % (state["inode"], inode))
        offset = 0
    if size < offset:
        log("log shrank (%d < %d), restarting from 0" % (size, offset))
        offset = 0
    if size == offset:
        return dict(state, inode=inode, offset=offset), partial
    with open(LOG_PATH, "rb") as f:
        f.seek(offset)
        chunk = f.read(size - offset)
    # Skip leading NUL bytes (sparse file after copytruncate races).
    chunk = chunk.lstrip(b"\x00")
    if not chunk:
        return dict(state, inode=inode, offset=size), partial
    text = chunk.decode("utf-8", "replace")
    data = partial + text
    lines = data.split("\n")
    if data.endswith("\n"):
        complete, partial = lines[:-1], ""
        consumed = size
    else:
        complete, partial = lines[:-1], lines[-1]
        consumed = size - len(lines[-1].encode("utf-8", "replace"))
    rows = []
    for line in complete:
        parsed = parse_line(line.strip("\r"))
        if parsed:
            rows.append(parsed)
    store_batch(conn, rows)
    if rows:
        log("stored %d connections (offset %d -> %d)" % (len(rows), offset, consumed))
    new_state = dict(state, inode=inode, offset=consumed)
    save_state(new_state)
    return new_state, partial


def main():
    log("destinations collector starting; log=%s db=%s" % (LOG_PATH, DB_PATH))
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    conn = db_connect()
    state = load_state()
    partial = ""
    while True:
        try:
            state = rotate_log(state)
            state, partial = tail_once(conn, state, partial)
        except Exception as e:
            log("cycle error: %r" % e)
            try:
                conn.rollback()
            except Exception:
                pass
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
