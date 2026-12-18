#!/usr/bin/env python3
"""Luxury Glass Admin — PasarGuard panel backend (Python stdlib only).

Binds 127.0.0.1:18080 and proxies the PasarGuard panel API using a
server-side admin API key. The API key never leaves the server and is
never logged. Configure via environment variables (see .env.example).
"""
import json
import os
import re
import secrets
import sqlite3
import ssl
import subprocess
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlreq

HOST = os.environ.get("PANEL_HOST", "127.0.0.1")
PORT = int(os.environ.get("PANEL_PORT", "18080"))
PG_BASE = os.environ.get("PG_BASE_URL", "https://127.0.0.1:8000").rstrip("/")
KEY_FILE = os.environ.get("PG_API_KEY_FILE", "/root/.pg_api_key")
DATA_DIR = os.environ.get("PANEL_DATA_DIR", "/opt/luxury-panel")
PG_DB_CONTAINER = os.environ.get("PG_DB_CONTAINER", PG_DB_CONTAINER)
PG_NODE_CONTAINER = os.environ.get("PG_NODE_CONTAINER", "node")
VOLUME_LOG = os.path.join(DATA_DIR, "logs", "volume.log")
DEST_DB = os.path.join(DATA_DIR, "destinations.db")
USERS_CACHE_TTL = 60  # seconds
SESSION_TTL = 12 * 3600  # seconds
MAX_BODY = 1024 * 1024
GB = 1024 ** 3

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
HWID_RE = re.compile(r"^[A-Za-z0-9_\-:.]{1,128}$")


def load_api_key():
    with open(KEY_FILE, "r") as f:
        key = f.read().strip()
    if not key:
        raise RuntimeError("API key file is empty: %s" % KEY_FILE)
    return key


API_KEY = load_api_key()
SESSIONS = {}          # token -> {"admin": str, "exp": float}
SESSIONS_LOCK = threading.Lock()
FAILED_LOGINS = {}     # ip -> [timestamps]
FAILED_LOCK = threading.Lock()


def log(msg):
    print("[%s] %s" % (datetime.now(timezone.utc).isoformat(), msg), flush=True)


def parse_json_bytes(raw):
    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return {"raw": raw.decode("utf-8", "replace")[:500]}


def pg_request(method, path, body=None, form=None, timeout=25):
    """Call the Pasargard panel API. Returns (status, parsed_json)."""
    url = PG_BASE + path
    data = None
    headers = {"X-API-Key": API_KEY, "Accept": "application/json"}
    if form is not None:
        data = urlparse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urlreq.Request(url, data=data, method=method, headers=headers)
    ctx = ssl._create_unverified_context()
    try:
        with urlreq.urlopen(req, timeout=timeout, context=ctx) as resp:
            return resp.status, parse_json_bytes(resp.read())
    except urlerror.HTTPError as e:
        return e.code, parse_json_bytes(e.read())
    except Exception as e:  # connection refused, timeout, ...
        return 0, {"error": "upstream_unreachable", "detail": str(e)[:200]}


def valid_username(name):
    return isinstance(name, str) and USERNAME_RE.match(name) is not None


def gb_to_bytes(gb):
    """Validate a GB amount (0..10000) and return integer bytes."""
    if isinstance(gb, bool):
        raise ValueError("gb must be a number")
    val = float(gb)
    if val < 0 or val > 10000:
        raise ValueError("gb out of range 0..10000")
    return int(round(val * GB))


def bytes_to_gb(n):
    if n is None:
        return None
    return round(n / GB, 3)


def append_volume_log(entry):
    os.makedirs(os.path.dirname(VOLUME_LOG), exist_ok=True)
    entry["ts"] = datetime.now(timezone.utc).isoformat()
    with open(VOLUME_LOG, "a") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


_USERS_MAP_CACHE = {"ts": 0.0, "map": {}}
_USERS_MAP_LOCK = threading.Lock()


def get_user_id_map(force=False):
    """Pasargard user id -> username, cached 60 s (via the panel API).
    force=True bypasses the cache (a user created seconds ago may not be
    in the cached map yet)."""
    now = time.time()
    with _USERS_MAP_LOCK:
        if not force and now - _USERS_MAP_CACHE["ts"] < USERS_CACHE_TTL and _USERS_MAP_CACHE["map"]:
            return _USERS_MAP_CACHE["map"]
    mapping = {}
    offset = 0
    while True:
        status, data = pg_request("GET", "/api/users?limit=200&offset=%d" % offset)
        if status != 200 or not isinstance(data, dict):
            break
        users = data.get("users") or []
        for u in users:
            if isinstance(u, dict) and isinstance(u.get("id"), int):
                mapping[u["id"]] = u.get("username")
        total = data.get("total")
        offset += len(users)
        if not users or (isinstance(total, int) and offset >= total):
            break
        if offset > 10000:
            break
    if mapping:
        with _USERS_MAP_LOCK:
            _USERS_MAP_CACHE["ts"] = time.time()
            _USERS_MAP_CACHE["map"] = mapping
    else:
        with _USERS_MAP_LOCK:
            return _USERS_MAP_CACHE["map"]
    return mapping


def dest_db_rows(query, params=()):
    """Read-only query against the destinations SQLite DB (written by the
    collector). Returns [] when the DB does not exist yet / on any error."""
    try:
        conn = sqlite3.connect("file:%s?mode=ro" % DEST_DB, uri=True, timeout=5)
    except Exception:
        return []
    try:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(query, params).fetchall()]
    except Exception:
        return []
    finally:
        conn.close()


def db_query(sql):
    """Run one psql statement batch; return (ok, stdout)."""
    r = subprocess.run(
        ["docker", "exec", PG_DB_CONTAINER, "psql",
         "-U", "pasarguard", "-d", "pasarguard", "-t", "-A", "-c", sql],
        capture_output=True, text=True, timeout=30,
    )
    return r.returncode == 0, (r.stdout + r.stderr).strip()[:500]


def db_set_used_traffic(username, new_bytes):
    """Direct DB update of a user's used_traffic AND the creator admin's
    used_traffic. Pasargard's record_usages job adds a user's traffic to
    its creator admin too; a manual edit must mirror that, otherwise the
    admin total stalls. username is regex-validated; new_bytes is an int.
    Returns (ok, info_dict_or_error_string)."""
    ok, out = db_query(
        "SELECT id, admin_id, used_traffic FROM users WHERE username='%s'" % username)
    if not ok:
        return False, out
    parts = out.strip().split("|")
    if len(parts) != 3 or not parts[0].isdigit():
        return False, "user_not_found_in_db"
    user_id = int(parts[0])
    admin_id = int(parts[1]) if parts[1].isdigit() else None
    old_used = int(parts[2])
    delta = new_bytes - old_used
    sql = "BEGIN; UPDATE users SET used_traffic=%d WHERE id=%d; " % (new_bytes, user_id)
    if admin_id is not None and delta != 0:
        sql += ("UPDATE admins SET used_traffic = GREATEST(0, used_traffic + %d) "
                "WHERE id=%d; " % (delta, admin_id))
    if admin_id is not None:
        sql += "SELECT username, used_traffic FROM admins WHERE id=%d; " % admin_id
    sql += "COMMIT;"
    ok, out = db_query(sql)
    if not ok:
        return False, out
    info = {"old_used": old_used, "delta": delta, "admin_id": admin_id,
            "admin_username": None, "admin_new_used": None}
    if admin_id is not None:
        for line in out.strip().splitlines():
            if "|" in line:
                a_user, a_used = line.rsplit("|", 1)
                if a_used.strip().lstrip("-").isdigit():
                    info["admin_username"] = a_user.strip()
                    info["admin_new_used"] = int(a_used.strip())
    return True, info


# ---- per-user usage coefficient (ضریب مصرف) ---------------------------
# Pasargard only has a per-node usage_coefficient, so per-user coefficients
# live here: a checker thread runs every minute and, for each user with
# coefficient != 1, adds (coefficient - 1) * (usage since last check) to
# used_traffic. Coefficient 2 => 1 GB real usage deducts 2 GB; 0.5 => half.
# Applies only from when the coefficient is set (baseline = used_traffic at
# set time); a usage reset/renewal (used_traffic drops) just re-baselines.
COEFF_DB = os.path.join(DATA_DIR, "coefficients.db")
COEFF_CHECK_SECONDS = 60
COEFF_LOCK = threading.Lock()


def _coeff_conn():
    conn = sqlite3.connect(COEFF_DB, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE IF NOT EXISTS coefficients ("
        " username TEXT PRIMARY KEY,"
        " coefficient REAL NOT NULL,"
        " baseline_used BIGINT NOT NULL,"
        " updated_at TEXT NOT NULL)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS admin_coefficients ("
        " admin_username TEXT PRIMARY KEY,"
        " coefficient REAL NOT NULL,"
        " updated_at TEXT NOT NULL)")
    cols = [r[1] for r in conn.execute("PRAGMA table_info(coefficients)")]
    if "own" not in cols:
        conn.execute(
            "ALTER TABLE coefficients ADD COLUMN own INTEGER NOT NULL DEFAULT 1")
    return conn


def coeff_all():
    """{username: coefficient} for users with a non-default coefficient."""
    try:
        with COEFF_LOCK:
            conn = _coeff_conn()
            try:
                return {r["username"]: r["coefficient"] for r in
                        conn.execute("SELECT username, coefficient FROM coefficients"
                                     " WHERE own=1")}
            finally:
                conn.close()
    except Exception as e:
        log("coeff_all error: %r" % e)
        return {}


def admin_coeff_all():
    """{admin_username: coefficient} for operators with a coefficient."""
    try:
        with COEFF_LOCK:
            conn = _coeff_conn()
            try:
                return {r["admin_username"]: r["coefficient"] for r in
                        conn.execute("SELECT admin_username, coefficient"
                                     " FROM admin_coefficients")}
            finally:
                conn.close()
    except Exception as e:
        log("admin_coeff_all error: %r" % e)
        return {}


def admin_coeff_set(admin_username, coefficient):
    ok, out = db_query(
        "SELECT id FROM admins WHERE username='%s'" % admin_username)
    if not ok or not out.strip().isdigit():
        return False, "admin_not_found_in_db"
    with COEFF_LOCK:
        conn = _coeff_conn()
        try:
            if coefficient == 1:
                conn.execute("DELETE FROM admin_coefficients WHERE admin_username=?",
                             (admin_username,))
            else:
                conn.execute(
                    "INSERT INTO admin_coefficients (admin_username, coefficient, updated_at)"
                    " VALUES (?, ?, ?)"
                    " ON CONFLICT(admin_username) DO UPDATE SET"
                    " coefficient=excluded.coefficient, updated_at=excluded.updated_at",
                    (admin_username, coefficient,
                     datetime.now(timezone.utc).isoformat()))
            conn.commit()
        finally:
            conn.close()
    return True, None


def effective_coefficient(username, creator_admin):
    """User's own coefficient wins; otherwise the operator's."""
    own = coeff_all().get(username)
    if own:
        return own, "user"
    if creator_admin:
        ac = admin_coeff_all().get(creator_admin)
        if ac:
            return ac, "admin"
    return 1, None


def db_add_used_traffic(username, extra):
    """Atomically add `extra` bytes (may be negative) to a user's
    used_traffic and mirror the delta to the creator admin, like
    db_set_used_traffic. Returns (ok, new_used_or_error)."""
    ok, out = db_query(
        "SELECT id, admin_id FROM users WHERE username='%s'" % username)
    if not ok:
        return False, out
    parts = out.strip().split("|")
    if len(parts) != 2 or not parts[0].isdigit():
        return False, "user_not_found_in_db"
    user_id = int(parts[0])
    admin_id = int(parts[1]) if parts[1].isdigit() else None
    sql = ("BEGIN; UPDATE users SET used_traffic = GREATEST(0, used_traffic + %d) "
           "WHERE id=%d; " % (extra, user_id))
    if admin_id is not None and extra != 0:
        sql += ("UPDATE admins SET used_traffic = GREATEST(0, used_traffic + %d) "
                "WHERE id=%d; " % (extra, admin_id))
    sql += "SELECT used_traffic FROM users WHERE id=%d; COMMIT;" % user_id
    ok, out = db_query(sql)
    if not ok:
        return False, out
    for line in out.strip().splitlines():
        if line.strip().lstrip("-").isdigit():
            return True, int(line.strip())
    return False, "no_result"


def coeff_apply_one(username, coefficient, baseline):
    """Apply pending coefficient extra for one user; return new baseline
    (or None if the user no longer exists)."""
    ok, out = db_query(
        "SELECT used_traffic FROM users WHERE username='%s'" % username)
    if not ok or not out.strip().lstrip("-").isdigit():
        return None
    current = int(out.strip())
    delta = current - baseline
    if delta < 0:
        # usage was reset / renewed / manually set: re-baseline, no charge
        return current
    if delta == 0 or coefficient == 1:
        return baseline
    extra = int(round(delta * (coefficient - 1)))
    if extra == 0:
        return baseline
    ok, new_used = db_add_used_traffic(username, extra)
    if not ok:
        log("coefficient apply failed for %s: %s" % (username, new_used))
        return baseline
    log("coefficient %s x%g: real +%d bytes, extra %+d, used now %d"
        % (username, coefficient, delta, extra, new_used))
    return new_used


def coeff_checker_loop():
    while True:
        time.sleep(COEFF_CHECK_SECONDS)
        try:
            with COEFF_LOCK:
                conn = _coeff_conn()
                try:
                    rows = [dict(r) for r in conn.execute(
                        "SELECT username, coefficient, baseline_used FROM coefficients"
                        " WHERE own=1")]
                finally:
                    conn.close()
            for row in rows:
                new_baseline = coeff_apply_one(
                    row["username"], row["coefficient"], row["baseline_used"])
                with COEFF_LOCK:
                    conn = _coeff_conn()
                    try:
                        if new_baseline is None:
                            conn.execute("DELETE FROM coefficients WHERE username=?",
                                         (row["username"],))
                        elif new_baseline != row["baseline_used"]:
                            conn.execute(
                                "UPDATE coefficients SET baseline_used=?, updated_at=?"
                                " WHERE username=?",
                                (new_baseline,
                                 datetime.now(timezone.utc).isoformat(),
                                 row["username"]))
                        conn.commit()
                    finally:
                        conn.close()
            coeff_admin_tracking()
        except Exception as e:
            log("coefficient checker error: %r" % e)


def coeff_admin_tracking():
    """Apply operator coefficients to every user they created (unless the
    user has their own coefficient). Tracking rows have own=0."""
    admin_coeffs = admin_coeff_all()
    with COEFF_LOCK:
        conn = _coeff_conn()
        try:
            own_users = {r["username"] for r in conn.execute(
                "SELECT username FROM coefficients WHERE own=1")}
            tracking = {r["username"]: dict(r) for r in conn.execute(
                "SELECT username, coefficient, baseline_used FROM coefficients"
                " WHERE own=0")}
        finally:
            conn.close()
    current = {}
    if admin_coeffs:
        names = ",".join("'%s'" % n.replace("'", "''") for n in admin_coeffs)
        ok, out = db_query(
            "SELECT u.username, a.username FROM users u"
            " JOIN admins a ON a.id = u.admin_id"
            " WHERE a.username IN (%s)" % names)
        if ok:
            for line in out.strip().splitlines():
                parts = line.split("|")
                if len(parts) == 2:
                    current[parts[0]] = admin_coeffs[parts[1]]
    # users no longer covered: settle pending, drop tracking row
    for username, row in tracking.items():
        if username in current or username in own_users:
            continue
        coeff_apply_one(username, row["coefficient"], row["baseline_used"])
        with COEFF_LOCK:
            conn = _coeff_conn()
            try:
                conn.execute("DELETE FROM coefficients WHERE username=? AND own=0",
                             (username,))
                conn.commit()
            finally:
                conn.close()
    for username, eff in current.items():
        if username in own_users:
            continue
        row = tracking.get(username)
        if row is None:
            ok, out = db_query(
                "SELECT used_traffic FROM users WHERE username='%s'" % username)
            if not ok or not out.strip().lstrip("-").isdigit():
                continue
            with COEFF_LOCK:
                conn = _coeff_conn()
                try:
                    conn.execute(
                        "INSERT OR IGNORE INTO coefficients"
                        " (username, coefficient, baseline_used, updated_at, own)"
                        " VALUES (?, ?, ?, ?, 0)",
                        (username, eff, int(out.strip()),
                         datetime.now(timezone.utc).isoformat()))
                    conn.commit()
                finally:
                    conn.close()
        else:
            new_baseline = coeff_apply_one(
                username, row["coefficient"], row["baseline_used"])
            with COEFF_LOCK:
                conn = _coeff_conn()
                try:
                    if new_baseline is None:
                        conn.execute(
                            "DELETE FROM coefficients WHERE username=? AND own=0",
                            (username,))
                    else:
                        conn.execute(
                            "UPDATE coefficients SET coefficient=?, baseline_used=?,"
                            " updated_at=? WHERE username=? AND own=0",
                            (eff, new_baseline,
                             datetime.now(timezone.utc).isoformat(), username))
                    conn.commit()
                finally:
                    conn.close()


def coeff_set(username, coefficient):
    """Set (or clear, when coefficient == 1) a user's coefficient.
    Pending extra under the old coefficient is applied first so a change
    never retro-charges or forgives usage. Returns (ok, error)."""
    ok, out = db_query(
        "SELECT used_traffic FROM users WHERE username='%s'" % username)
    if not ok or not out.strip().lstrip("-").isdigit():
        return False, "user_not_found_in_db"
    current = int(out.strip())
    with COEFF_LOCK:
        conn = _coeff_conn()
        try:
            row = conn.execute(
                "SELECT coefficient, baseline_used FROM coefficients WHERE username=?",
                (username,)).fetchone()
        finally:
            conn.close()
    if row is not None:
        applied = coeff_apply_one(username, row["coefficient"], row["baseline_used"])
        if applied is not None:
            current = applied
    with COEFF_LOCK:
        conn = _coeff_conn()
        try:
            if coefficient == 1:
                conn.execute("DELETE FROM coefficients WHERE username=?", (username,))
            else:
                conn.execute(
                    "INSERT INTO coefficients (username, coefficient, baseline_used, updated_at, own)"
                    " VALUES (?, ?, ?, ?, 1)"
                    " ON CONFLICT(username) DO UPDATE SET coefficient=excluded.coefficient,"
                    " baseline_used=excluded.baseline_used, updated_at=excluded.updated_at, own=1",
                    (username, coefficient, current,
                     datetime.now(timezone.utc).isoformat()))
            conn.commit()
        finally:
            conn.close()
    return True, None




# ---- real host resources (PasarGuard container numbers can mislead) -----
_HOST_CPU_LAST = {"t": 0.0, "total": 0, "idle": 0, "pct": 0.0}
_HOST_CPU_LOCK = threading.Lock()


def host_cpu_percent():
    """CPU % from /proc/stat delta since the previous call."""
    try:
        with open("/proc/stat") as f:
            parts = f.readline().split()[1:]
        vals = [int(x) for x in parts]
        total = sum(vals)
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
    except Exception:
        return None
    now = time.time()
    with _HOST_CPU_LOCK:
        last = _HOST_CPU_LAST
        dt = now - last["t"]
        if last["total"] and dt >= 0.5:
            d_total = total - last["total"]
            d_idle = idle - last["idle"]
            if d_total > 0:
                last["pct"] = round(100.0 * (1 - d_idle / d_total), 1)
            last.update(t=now, total=total, idle=idle)
        elif not last["total"]:
            last.update(t=now, total=total, idle=idle)
        return last["pct"]


def host_resources():
    """Accurate CPU/RAM/disk of the host itself."""
    out = {}
    cpu = host_cpu_percent()
    if cpu is not None:
        out["cpu_usage"] = cpu
    try:
        out["cpu_cores"] = os.cpu_count() or out.get("cpu_cores")
    except Exception:
        pass
    try:
        info = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, _, v = line.partition(":")
                info[k] = int(v.split()[0]) * 1024
        total = info.get("MemTotal", 0)
        avail = info.get("MemAvailable", info.get("MemFree", 0))
        if total:
            out["mem_total"] = total
            out["mem_used"] = total - avail
    except Exception:
        pass
    try:
        st = os.statvfs("/")
        out["disk_total"] = st.f_blocks * st.f_frsize
        out["disk_used"] = (st.f_blocks - st.f_bfree) * st.f_frsize
    except Exception:
        pass
    return out

# ---- per-admin panel settings (appearance/language/etc.) ---------------
SETTINGS_DB = os.path.join(DATA_DIR, "panel_settings.db")
SETTINGS_LOCK = threading.Lock()


def _settings_conn():
    conn = sqlite3.connect(SETTINGS_DB, timeout=10)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS panel_settings ("
        " admin TEXT PRIMARY KEY,"
        " settings TEXT NOT NULL,"
        " updated_at TEXT NOT NULL)")
    return conn


def settings_get(admin):
    try:
        with SETTINGS_LOCK:
            conn = _settings_conn()
            try:
                row = conn.execute(
                    "SELECT settings FROM panel_settings WHERE admin=?",
                    (admin,)).fetchone()
            finally:
                conn.close()
        if row:
            data = json.loads(row[0])
            if isinstance(data, dict):
                return data
    except Exception as e:
        log("settings_get error: %r" % e)
    return {}


def settings_set(admin, data):
    with SETTINGS_LOCK:
        conn = _settings_conn()
        try:
            conn.execute(
                "INSERT INTO panel_settings (admin, settings, updated_at)"
                " VALUES (?, ?, ?)"
                " ON CONFLICT(admin) DO UPDATE SET settings=excluded.settings,"
                " updated_at=excluded.updated_at",
                (admin, json.dumps(data, ensure_ascii=False),
                 datetime.now(timezone.utc).isoformat()))
            conn.commit()
        finally:
            conn.close()

# ---- per-user routing / site restrictions (xray core configs) ---------
# One rule per user (mutually exclusive modes). Rules are stored in SQLite
# and compiled into the routing rules of EVERY in-use core config (one per
# node). Generated rules are the only rules with a `user` field, so they
# can always be stripped and rebuilt without touching the panel's own rules.
RESTRICTIONS_DB = os.path.join(DATA_DIR, "restrictions.db")
BACKUP_DIR = os.path.join(DATA_DIR, "backups")
CORE_PUT_TIMEOUT = 120
ROUTING_MODES = ("allowlist", "blocklist", "warp", "outbound")
DOMAIN_RE = re.compile(r"^[a-z0-9\-\.\*]+$")
ROLLOUT = {"running": False, "job": None}
ROLLOUT_LOCK = threading.Lock()


def normalize_domain(raw):
    """One user-entered line -> a bare domain ('' if unusable)."""
    d = (raw or "").strip().lower()
    d = re.sub(r"^[a-z][a-z0-9+.\-]*://", "", d)  # scheme
    d = d.split("/")[0].split("?")[0].split("#")[0]  # path/query/fragment
    d = d.split(":")[0]  # port
    d = d.rstrip(".")
    if d.startswith("www."):
        d = d[4:]
    return d


def normalize_domains(lines):
    """List of raw lines -> (domains, bad_lines)."""
    domains, bad = [], []
    seen = set()
    for line in lines or []:
        d = normalize_domain(line)
        if not d or "." not in d or not DOMAIN_RE.match(d) \
                or d.startswith(("-", ".")) or ".." in d:
            if (line or "").strip():
                bad.append(line.strip())
            continue
        if d not in seen:
            seen.add(d)
            domains.append(d)
    return domains, bad


def build_routing_rules(config, rules):
    """Pure function: rebuild one core config's routing rules from the stored
    per-user rules. Returns (new_rules, applied) where applied maps user_id
    -> {"applied": bool, "reason": str|None}. Existing rules without a `user`
    field are preserved untouched and keep their order; generated rules are
    inserted at index 0 (so they win over the panel's own domain/inbound
    rules). The inbound->outbound map and the fallback outbound are derived
    from THIS config's own rules/outbounds."""
    existing = (config.get("routing") or {}).get("rules") or []
    base = [r for r in existing if isinstance(r, dict) and "user" not in r]
    outbounds = config.get("outbounds") or []
    tags = [o.get("tag") for o in outbounds if isinstance(o, dict) and o.get("tag")]
    first_out = tags[0] if tags else "DIRECT"
    has_block = "BLOCK" in tags
    inbound_map = {}
    for r in base:
        if r.get("inboundTag") and r.get("outboundTag"):
            for t in r["inboundTag"]:
                inbound_map.setdefault(t, r["outboundTag"])
    generated = []
    applied = {}
    for rule in sorted(rules, key=lambda x: x["user_id"]):
        uid = str(rule["user_id"])
        mode = rule["mode"]
        doms = ["domain:%s" % d for d in (rule.get("domains") or [])]
        if mode == "blocklist":
            if not has_block:
                applied[rule["user_id"]] = {"applied": False,
                                            "reason": "no BLOCK outbound on this node"}
                continue
            generated.append({"type": "field", "user": [uid], "domains": doms,
                              "outboundTag": "BLOCK"})
        elif mode == "warp":
            if "warp-socks" not in tags:
                applied[rule["user_id"]] = {"applied": False,
                                            "reason": "no warp-socks outbound on this node"}
                continue
            generated.append({"type": "field", "user": [uid], "outboundTag": "warp-socks"})
        elif mode == "outbound":
            if rule.get("outbound") not in tags:
                applied[rule["user_id"]] = {"applied": False,
                                            "reason": "outbound %s is not on this node" % rule.get("outbound")}
                continue
            generated.append({"type": "field", "user": [uid], "outboundTag": rule["outbound"]})
        elif mode == "allowlist":
            if not has_block:
                applied[rule["user_id"]] = {"applied": False,
                                            "reason": "no BLOCK outbound on this node"}
                continue
            for tag, out in inbound_map.items():
                generated.append({"type": "field", "user": [uid], "inboundTag": [tag],
                                  "domains": doms, "outboundTag": out})
            generated.append({"type": "field", "user": [uid], "domains": doms,
                              "outboundTag": first_out})
            generated.append({"type": "field", "user": [uid], "outboundTag": "BLOCK"})
        else:
            applied[rule["user_id"]] = {"applied": False, "reason": "unknown mode %s" % mode}
            continue
        applied[rule["user_id"]] = {"applied": True, "reason": None}
    return generated + base, applied


# ---- restrictions storage ---------------------------------------------
def _restrictions_conn():
    os.makedirs(os.path.dirname(RESTRICTIONS_DB), exist_ok=True)
    conn = sqlite3.connect(RESTRICTIONS_DB, timeout=10)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS user_rules ("
        "user_id INTEGER PRIMARY KEY, mode TEXT NOT NULL, "
        "domains TEXT NOT NULL DEFAULT '[]', outbound TEXT, "
        "status TEXT NOT NULL DEFAULT 'live', updated_at INTEGER NOT NULL)")
    return conn


def list_stored_rules():
    try:
        conn = _restrictions_conn()
    except Exception:
        return []
    try:
        rows = conn.execute(
            "SELECT user_id, mode, domains, outbound, status, updated_at "
            "FROM user_rules ORDER BY user_id").fetchall()
        out = []
        for uid, mode, doms, outbound, status, ts in rows:
            try:
                domains = json.loads(doms or "[]")
            except Exception:
                domains = []
            out.append({"user_id": uid, "mode": mode, "domains": domains,
                        "outbound": outbound, "status": status, "updated_at": ts})
        return out
    except Exception:
        return []
    finally:
        conn.close()


def store_rule(rule):
    conn = _restrictions_conn()
    try:
        conn.execute(
            "INSERT INTO user_rules (user_id, mode, domains, outbound, status, updated_at) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET mode=excluded.mode, "
            "domains=excluded.domains, outbound=excluded.outbound, "
            "status=excluded.status, updated_at=excluded.updated_at",
            (rule["user_id"], rule["mode"],
             json.dumps(rule.get("domains") or [], ensure_ascii=False),
             rule.get("outbound"), rule.get("status", "live"), int(time.time())))
        conn.commit()
    finally:
        conn.close()


def delete_stored_rule(user_id):
    conn = _restrictions_conn()
    try:
        conn.execute("DELETE FROM user_rules WHERE user_id=?", (user_id,))
        conn.commit()
    finally:
        conn.close()


def set_rule_status(user_id, status):
    conn = _restrictions_conn()
    try:
        conn.execute("UPDATE user_rules SET status=? WHERE user_id=?", (status, user_id))
        conn.commit()
    finally:
        conn.close()


# ---- core config access (DB, full output — db_query truncates) ---------
def _psql_text(sql):
    r = subprocess.run(
        ["docker", "exec", PG_DB_CONTAINER, "psql",
         "-U", "pasarguard", "-d", "pasarguard", "-t", "-A", "-F", "\x1f", "-c", sql],
        capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError("psql failed: %s" % (r.stdout + r.stderr)[:300])
    return r.stdout


def db_fetch_core_config(core_id):
    out = _psql_text("SELECT config::text FROM core_configs WHERE id=%d" % int(core_id))
    text = out.strip()
    if not text:
        return None
    return json.loads(text)


def db_fetch_core_meta(core_id):
    out = _psql_text(
        "SELECT name, COALESCE(exclude_inbound_tags,''), "
        "COALESCE(fallbacks_inbound_tags,'') FROM core_configs WHERE id=%d" % int(core_id))
    parts = out.strip().split("\x1f")
    if len(parts) < 3:
        return None
    return {"name": parts[0], "exclude": parts[1], "fallbacks": parts[2]}


def db_fetch_in_use_cores():
    """Cores actually used by a node: [{core_id, core_name, node_id, node_name, node_status}]."""
    out = _psql_text(
        "SELECT n.core_config_id, cc.name, n.id, n.name, n.status::text FROM nodes n "
        "JOIN core_configs cc ON cc.id=n.core_config_id "
        "WHERE n.core_config_id IS NOT NULL ORDER BY n.core_config_id")
    cores = []
    for line in out.strip().splitlines():
        parts = line.split("\x1f")
        if len(parts) == 5 and parts[0].isdigit():
            cores.append({"core_id": int(parts[0]), "core_name": parts[1],
                          "node_id": int(parts[2]), "node_name": parts[3],
                          "node_status": parts[4]})
    return cores


def db_fetch_core_lists():
    """core_id -> {"outbounds": [tags], "inbounds": [tags]} for in-use cores."""
    cores = db_fetch_in_use_cores()
    if not cores:
        return {}
    ids = ",".join(str(c["core_id"]) for c in cores)
    out = _psql_text(
        "SELECT id, "
        "(SELECT json_agg(o->'tag') FROM json_array_elements(config->'outbounds') o), "
        "(SELECT json_agg(i->'tag') FROM json_array_elements(config->'inbounds') i) "
        "FROM core_configs WHERE id IN (%s)" % ids)
    result = {}
    for line in out.strip().splitlines():
        parts = line.split("\x1f")
        if len(parts) != 3 or not parts[0].isdigit():
            continue
        try:
            obs = json.loads(parts[1]) if parts[1] not in ("", "null") else []
            ibs = json.loads(parts[2]) if parts[2] not in ("", "null") else []
        except Exception:
            continue
        result[int(parts[0])] = {"outbounds": [t for t in (obs or []) if t],
                                 "inbounds": [t for t in (ibs or []) if t]}
    return result


def db_fetch_live_user_rules():
    """core_id -> set of user ids that have a `user`-field routing rule in the
    LIVE config (ground truth for what is actually applied where)."""
    cores = db_fetch_in_use_cores()
    if not cores:
        return {}
    ids = ",".join(str(c["core_id"]) for c in cores)
    out = _psql_text(
        "SELECT id, config->'routing'->'rules' FROM core_configs WHERE id IN (%s)" % ids)
    live = {}
    for line in out.strip().splitlines():
        if "\x1f" not in line:
            continue
        cid, rules_json = line.split("\x1f", 1)
        try:
            rules = json.loads(rules_json)
        except Exception:
            continue
        users = set()
        for r in (rules or []):
            if isinstance(r, dict) and isinstance(r.get("user"), list):
                for u in r["user"]:
                    try:
                        users.add(int(u))
                    except (TypeError, ValueError):
                        pass
        try:
            live[int(cid)] = users
        except ValueError:
            pass
    return live


_LIVE_RULES_CACHE = {"ts": 0.0, "data": {}}
_LIVE_RULES_LOCK = threading.Lock()


def live_user_rules_cached():
    now = time.time()
    with _LIVE_RULES_LOCK:
        if now - _LIVE_RULES_CACHE["ts"] < 30 and _LIVE_RULES_CACHE["data"]:
            return _LIVE_RULES_CACHE["data"]
    try:
        data = db_fetch_live_user_rules()
    except Exception as e:
        log("live rules fetch failed: %r" % e)
        with _LIVE_RULES_LOCK:
            return _LIVE_RULES_CACHE["data"]
    with _LIVE_RULES_LOCK:
        _LIVE_RULES_CACHE["ts"] = time.time()
        _LIVE_RULES_CACHE["data"] = data
    return data


def db_fetch_tag_cores():
    """inbound tag -> sorted list of core ids containing it (all cores)."""
    out = _psql_text(
        "SELECT id, (SELECT json_agg(i->'tag') FROM json_array_elements(config->'inbounds') i) "
        "FROM core_configs")
    tag_cores = {}
    for line in out.strip().splitlines():
        if "\x1f" not in line:
            continue
        cid, tags_json = line.split("\x1f", 1)
        try:
            tags = json.loads(tags_json)
        except Exception:
            continue
        for tag in (tags or []):
            if tag:
                try:
                    tag_cores.setdefault(tag, set()).add(int(cid))
                except ValueError:
                    pass
    return {t: sorted(s) for t, s in tag_cores.items()}


# ---- core config apply (backup -> validate -> PUT -> verify) -----------
def validate_config(cfg):
    """Run xray -test inside the node container (it only parses the config,
    so it works for any core's JSON). Returns (ok, output)."""
    path = "/tmp/panel-test-config-%d.json" % os.getpid()
    with open(path, "w") as f:
        json.dump(cfg, f)
    try:
        r = subprocess.run(["docker", "cp", path, PG_NODE_CONTAINER + ":/tmp/test-config.json"],
                           capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            return False, "docker cp failed: %s" % (r.stdout + r.stderr)[:300]
        r = subprocess.run(["docker", "exec", PG_NODE_CONTAINER, "/usr/local/bin/xray", "-test",
                            "-c", "/tmp/test-config.json"],
                           capture_output=True, text=True, timeout=90)
        return r.returncode == 0, (r.stdout + r.stderr)[-800:]
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def put_core_config(core_id, name, cfg, exclude="", fallbacks=""):
    def _tags(val):
        if not val:
            return None
        try:
            parsed = json.loads(val)
            if isinstance(parsed, list):
                return [str(t) for t in parsed if str(t).strip()]
        except Exception:
            pass
        return [t.strip() for t in str(val).split(",") if t.strip()]
    body = {"name": name, "config": cfg, "type": "xray",
            "exclude_inbound_tags": _tags(exclude),
            "fallbacks_inbound_tags": _tags(fallbacks)}
    return pg_request("PUT", "/api/core/%d?restart_nodes=true" % core_id,
                      body=body, timeout=CORE_PUT_TIMEOUT)


def _node_xray_restarted_since(since_ts, tail=8):
    """True when the node container log shows an 'xray started' line newer
    than since_ts (epoch seconds, UTC)."""
    r = subprocess.run(["docker", "logs", PG_NODE_CONTAINER, "--tail", str(tail)],
                       capture_output=True, text=True, timeout=30)
    for line in (r.stdout + r.stderr).splitlines():
        m = re.match(r"(\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}) xray started", line)
        if m:
            try:
                ts = datetime.strptime(m.group(1), "%Y/%m/%d %H:%M:%S").replace(
                    tzinfo=timezone.utc).timestamp()
            except ValueError:
                continue
            if ts >= since_ts - 5:
                return True
    return False


def verify_node_main(before_size, since_ts):
    """Node 1 (main): wait for xray to restart, then for the access log to grow."""
    deadline = time.time() + 75
    while time.time() < deadline:
        if _node_xray_restarted_since(since_ts):
            break
        time.sleep(5)
    else:
        return False, "node 1 (main): xray did not restart within 75s"
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            size = os.path.getsize("/var/lib/pg-node/access.log")
        except OSError:
            size = 0
        if size > before_size:
            return True, "node 1 (main) restarted, access log growing"
        time.sleep(5)
    return True, ("node 1 (main) restarted (xray started) but the access log "
                  "did not grow within 60s — possibly quiet traffic")


def verify_remote_node(node_id, status_before, timeout=120):
    """Remote node: poll GET /api/nodes until the node is connected again.
    A node that was already error/disabled before and stays that way is a
    warning (config applied, pre-existing problem), not a failure."""
    deadline = time.time() + timeout
    bad_since = None
    last = status_before
    while time.time() < deadline:
        status, data = pg_request("GET", "/api/nodes")
        if status == 200 and isinstance(data, dict):
            node = None
            for n in (data.get("nodes") or []):
                if n.get("id") == node_id:
                    node = n
                    break
            if node is not None:
                last = node.get("status")
                if last == "connected":
                    return True, "node %d connected" % node_id
                if last in ("error", "disabled", "limited"):
                    if last == status_before:
                        return True, ("node %d status unchanged (%s, pre-existing) — "
                                      "config applied but the node was already %s"
                                      % (node_id, last, last))
                    if bad_since is None:
                        bad_since = time.time()
                    elif time.time() - bad_since >= 20:
                        return False, ("node %d went %s (was %s) and stayed that way"
                                       % (node_id, last, status_before))
        time.sleep(5)
    return False, "node %d status did not settle (last=%s, was %s)" % (node_id, last, status_before)


def apply_one_core(core, rules):
    """Apply the rule set to ONE core config. Returns a result dict; rolls
    this core back from its backup on failure."""
    core_id = core["core_id"]
    result = {"core_id": core_id, "core_name": core["core_name"],
              "node_id": core["node_id"], "node_name": core["node_name"],
              "ok": False, "note": "", "skipped": [], "backup": None}
    try:
        cfg = db_fetch_core_config(core_id)
        if cfg is None:
            result["note"] = "could not fetch config from DB"
            return result
        meta = db_fetch_core_meta(core_id) or {"name": core["core_name"],
                                               "exclude": "", "fallbacks": ""}
        os.makedirs(BACKUP_DIR, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        backup_path = os.path.join(BACKUP_DIR, "core%d-%s.json" % (core_id, ts))
        with open(backup_path, "w") as f:
            json.dump(cfg, f)
        result["backup"] = backup_path
        new_rules, applied = build_routing_rules(cfg, rules)
        result["skipped"] = [{"user_id": uid, "reason": info["reason"]}
                             for uid, info in applied.items() if not info["applied"]]
        cfg.setdefault("routing", {})["rules"] = new_rules
        ok, out = validate_config(cfg)
        if not ok:
            result["note"] = "xray -test failed: %s" % out[-300:]
            return result
        before_size = 0
        if core_id == 37:
            try:
                before_size = os.path.getsize("/var/lib/pg-node/access.log")
            except OSError:
                before_size = 0
        since_ts = time.time()
        status, data = put_core_config(core_id, meta["name"], cfg,
                                       meta["exclude"], meta["fallbacks"])
        if status != 200:
            result["note"] = "core PUT failed HTTP %s: %s" % (status, str(data)[:200])
            return result
        if core_id == 37:
            ok, note = verify_node_main(before_size, since_ts)
        else:
            ok, note = verify_remote_node(core["node_id"], core["node_status"])
        result["note"] = note
        if not ok:
            try:
                back_cfg = json.load(open(backup_path))
                st2, _ = put_core_config(core_id, meta["name"], back_cfg,
                                         meta["exclude"], meta["fallbacks"])
                result["note"] += " | rolled back (PUT %s)" % st2
            except Exception as e:
                result["note"] += " | ROLLBACK FAILED: %r" % e
            return result
        result["ok"] = True
        return result
    except Exception as e:
        result["note"] = "exception: %r" % e
        return result


def run_rollout(job, rules, core_ids, action, user_id):
    """Background rollout over the given core configs, one at a time, node
    main (37) first. On the first failed core: that core is rolled back and
    the rollout stops. On full success the stored rule is finalized."""
    try:
        cores = db_fetch_in_use_cores()
    except Exception as e:
        job["status"] = "failed"
        job["error"] = "could not list in-use cores: %r" % e
        job["finished_at"] = int(time.time())
        with ROLLOUT_LOCK:
            ROLLOUT["running"] = False
        return
    by_id = {c["core_id"]: c for c in cores}
    ordered = [by_id[c] for c in core_ids if c in by_id]
    ordered.sort(key=lambda c: (0 if c["core_id"] == 37 else 1, c["core_id"]))
    job["total"] = len(ordered)
    job["results"] = []
    for core in ordered:
        job["current"] = core["core_id"]
        res = apply_one_core(core, rules)
        job["results"].append(res)
        if not res["ok"]:
            job["status"] = "failed"
            job["error"] = "core %d (%s): %s" % (core["core_id"], core["node_name"], res["note"])
            break
    else:
        job["status"] = "done"
    job["current"] = None
    job["finished_at"] = int(time.time())
    if job["status"] == "done":
        try:
            if action == "set":
                set_rule_status(user_id, "live")
            elif action == "delete":
                delete_stored_rule(user_id)
        except Exception as e:
            log("rollout finalize failed: %r" % e)
    with ROLLOUT_LOCK:
        ROLLOUT["running"] = False
    log("rollout %s: %s" % (job["id"], job["status"]))


def start_rollout(rules, core_ids, action, user_id):
    """Start a background rollout if none is running. Returns (job, error)."""
    with ROLLOUT_LOCK:
        if ROLLOUT["running"]:
            return None, "rollout_in_progress"
        ROLLOUT["running"] = True
    job = {"id": secrets.token_hex(4), "action": action, "user_id": user_id,
           "status": "running", "started_at": int(time.time()), "current": None,
           "results": [], "total": len(core_ids), "error": None, "finished_at": None}
    with ROLLOUT_LOCK:
        ROLLOUT["job"] = job
    try:
        t = threading.Thread(target=run_rollout,
                             args=(job, rules, core_ids, action, user_id), daemon=True)
        t.start()
    except Exception as e:
        with ROLLOUT_LOCK:
            ROLLOUT["running"] = False
        return None, "could not start rollout: %r" % e
    return job, None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    # ---- plumbing -------------------------------------------------
    def log_message(self, fmt, *args):  # keep journal clean
        pass

    def send_json(self, status, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > MAX_BODY:
            raise ValueError("body too large")
        raw = self.rfile.read(length)
        if not raw:
            return {}
        obj = json.loads(raw.decode("utf-8"))
        if not isinstance(obj, dict):
            raise ValueError("body must be a JSON object")
        return obj

    def client_ip(self):
        return self.headers.get("X-Real-IP") or self.client_address[0]

    def current_admin(self):
        auth = self.headers.get("Authorization") or ""
        if not auth.startswith("Bearer "):
            return None
        token = auth[7:].strip()
        with SESSIONS_LOCK:
            sess = SESSIONS.get(token)
            if not sess:
                return None
            if sess["exp"] < time.time():
                del SESSIONS[token]
                return None
            return sess["admin"]

    # ---- dispatch -------------------------------------------------
    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _dispatch(self, method):
        parsed = urlparse.urlparse(self.path)
        path = parsed.path
        query = urlparse.parse_qs(parsed.query)
        try:
            if method == "POST" and path == "/api/panel/login":
                return self.handle_login()
            if method == "GET" and path == "/api/panel/health":
                return self.send_json(200, {"ok": True})
            admin = self.current_admin()
            if admin is None:
                return self.send_json(401, {"error": "unauthorized"})
            self.admin = admin
            if method == "GET" and path == "/api/panel/me":
                return self.send_json(200, {"admin": admin})
            if method == "GET" and path == "/api/panel/system":
                return self.handle_system()
            if method == "GET" and path == "/api/panel/admins":
                return self.handle_admins(query)
            if method == "GET" and path == "/api/panel/destinations":
                return self.handle_destinations(query)
            if method == "GET" and path == "/api/panel/destinations/recent":
                return self.handle_destinations_recent(query)
            if method == "GET" and path == "/api/panel/destinations/users":
                return self.handle_destinations_users()
            if method == "GET" and path == "/api/panel/users":
                return self.handle_users(query)
            if method == "GET" and path == "/api/panel/settings":
                return self.send_json(200, {"settings": settings_get(admin)})
            if method == "POST" and path == "/api/panel/settings":
                return self.handle_settings_save()
            if method == "GET" and path == "/api/panel/coefficients":
                return self.send_json(200, {"coefficients": coeff_all()})
            if method == "GET" and path == "/api/panel/nodes":
                return self.handle_nodes()
            if method == "GET" and path == "/api/panel/admin-roles":
                return self.handle_admin_roles()
            if method == "GET" and path == "/api/panel/hosts":
                return self.passthrough("GET", "/api/hosts")
            if method == "POST" and path == "/api/panel/admin-create":
                return self.handle_admin_create()
            m = re.fullmatch(r"/api/panel/admin/([^/]+)/coefficient", path)
            if method == "POST" and m:
                return self.handle_admin_coefficient(m.group(1))
            m = re.fullmatch(r"/api/panel/admin/([^/]+)", path)
            if method == "PUT" and m:
                return self.handle_admin_modify(m.group(1))
            if method == "DELETE" and m:
                return self.handle_admin_delete(m.group(1))
            if method == "GET" and path == "/api/panel/inbounds":
                return self.passthrough("GET", "/api/inbounds/details")
            if method == "GET" and path == "/api/panel/groups":
                return self.passthrough("GET", "/api/groups")
            if method == "GET" and path == "/api/panel/volume-history":
                return self.handle_volume_history(query)
            if method == "GET" and path == "/api/panel/user-routing":
                return self.handle_user_routing()
            if method == "GET" and path == "/api/panel/user-routing/status":
                return self.handle_user_routing_status()
            if method == "GET" and path == "/api/panel/user-routing/outbounds":
                return self.handle_user_routing_outbounds()
            if method == "POST" and path == "/api/panel/user-routing":
                return self.handle_user_routing_set()
            if method == "GET" and path == "/api/panel/locations":
                return self.handle_locations()
            m = re.fullmatch(r"/api/panel/user-routing/(\d+)", path)
            if method == "DELETE" and m:
                return self.handle_user_routing_delete(int(m.group(1)))
            m = re.fullmatch(r"/api/panel/user/(\d+)/hwids", path)
            if method == "GET" and m:
                return self.passthrough("GET", "/api/user/%s/hwids" % m.group(1))
            m = re.fullmatch(r"/api/panel/user/(\d+)/hwids/reset", path)
            if method == "POST" and m:
                return self.passthrough("POST", "/api/user/%s/hwids/reset" % m.group(1))
            m = re.fullmatch(r"/api/panel/user/(\d+)/hwids/([^/]+)", path)
            if method == "DELETE" and m:
                hwid = urlparse.unquote(m.group(2))
                if not HWID_RE.match(hwid):
                    return self.send_json(400, {"error": "invalid hwid"})
                return self.passthrough("DELETE", "/api/user/%s/hwids/%s" % (
                    m.group(1), urlparse.quote(hwid, safe="")))
            m = re.fullmatch(r"/api/panel/user/([^/]+)/volume", path)
            if method == "POST" and m:
                return self.handle_volume(m.group(1))
            m = re.fullmatch(r"/api/panel/user/([^/]+)/coefficient", path)
            if method == "POST" and m:
                return self.handle_coefficient(m.group(1))
            m = re.fullmatch(r"/api/panel/user/([^/]+)/reset", path)
            if method == "POST" and m:
                return self.user_action(m.group(1), "reset")
            m = re.fullmatch(r"/api/panel/user/([^/]+)/revoke-sub", path)
            if method == "POST" and m:
                return self.user_action(m.group(1), "revoke-sub")
            m = re.fullmatch(r"/api/panel/user/([^/]+)/disabled", path)
            if method == "PUT" and m:
                return self.handle_disabled(m.group(1))
            m = re.fullmatch(r"/api/panel/user/([^/]+)", path)
            if m:
                username = urlparse.unquote(m.group(1))
                if not valid_username(username):
                    return self.send_json(400, {"error": "invalid username"})
                if method == "GET":
                    status, data = pg_request(
                        "GET", "/api/user/%s" % urlparse.quote(username, safe=""))
                    if status == 0:
                        return self.send_json(502, data)
                    if status == 200 and isinstance(data, dict):
                        creator = (data.get("admin") or {}).get("username")
                        eff, source = effective_coefficient(username, creator)
                        data["coefficient"] = eff
                        data["coefficient_source"] = source
                    return self.send_json(status, data)
                if method == "PUT":
                    return self.handle_modify(username)
                if method == "DELETE":
                    return self.passthrough("DELETE", "/api/user/%s" % urlparse.quote(username, safe=""))
            if method == "POST" and path == "/api/panel/user":
                return self.handle_create()
            return self.send_json(404, {"error": "not_found"})
        except ValueError as e:
            return self.send_json(400, {"error": str(e)[:200]})
        except Exception as e:  # never leak internals
            log("ERROR %s %s: %r" % (method, path, e))
            return self.send_json(500, {"error": "internal_error"})

    # ---- helpers --------------------------------------------------
    def passthrough(self, method, upstream_path, body=None):
        status, data = pg_request(method, upstream_path, body=body)
        if status == 0:
            return self.send_json(502, data)
        return self.send_json(status, data)

    def user_action(self, raw_username, action):
        username = urlparse.unquote(raw_username)
        if not valid_username(username):
            return self.send_json(400, {"error": "invalid username"})
        return self.passthrough("POST", "/api/user/%s/%s" % (
            urlparse.quote(username, safe=""), action))

    # ---- endpoints ------------------------------------------------
    def handle_login(self):
        ip = self.client_ip()
        now = time.time()
        with FAILED_LOCK:
            attempts = [t for t in FAILED_LOGINS.get(ip, []) if now - t < 300]
            FAILED_LOGINS[ip] = attempts
            if len(attempts) >= 5:
                return self.send_json(429, {"error": "too_many_attempts"})
        try:
            body = self.read_json_body()
        except Exception:
            return self.send_json(400, {"error": "invalid_json"})
        username = body.get("username")
        password = body.get("password")
        if not isinstance(username, str) or not isinstance(password, str) \
                or not username or len(password) > 256:
            return self._login_failed(ip)
        status, data = pg_request("POST", "/api/admin/token",
                                  form={"username": username, "password": password})
        if status != 200 or not isinstance(data, dict) or "access_token" not in data:
            return self._login_failed(ip)
        token = secrets.token_urlsafe(32)
        with SESSIONS_LOCK:
            SESSIONS[token] = {"admin": username, "exp": now + SESSION_TTL}
        with FAILED_LOCK:
            FAILED_LOGINS.pop(ip, None)
        log("login ok: admin=%s ip=%s" % (username, ip))
        return self.send_json(200, {"token": token, "admin": username})

    def _login_failed(self, ip):
        with FAILED_LOCK:
            FAILED_LOGINS.setdefault(ip, []).append(time.time())
        return self.send_json(401, {"error": "invalid_credentials"})

    def handle_system(self):
        s1, d1 = pg_request("GET", "/api/system")
        s2, d2 = pg_request("GET", "/api/system/resources")
        if s1 == 0 or s2 == 0:
            return self.send_json(502, {"error": "upstream_unreachable"})
        merged = {}
        if isinstance(d1, dict):
            merged.update(d1)
        if isinstance(d2, dict):
            merged.update(d2)
        merged.update(host_resources())  # real host numbers win
        return self.send_json(max(s1, s2), merged)

    def handle_admins(self, query):
        params = {}
        for key in ("limit", "offset"):
            vals = query.get(key)
            if vals:
                try:
                    params[key] = str(max(1, min(200, int(vals[0])))) if key == "limit" \
                        else str(max(0, int(vals[0])))
                except ValueError:
                    pass
        qs = urlparse.urlencode(params)
        path = "/api/admins" + ("?" + qs if qs else "")
        status, data = pg_request("GET", path)
        if isinstance(data, dict) and isinstance(data.get("admins"), list):
            coeffs = admin_coeff_all()
            for a in data["admins"]:
                if isinstance(a, dict):
                    a["coefficient"] = coeffs.get(a.get("username"), 1)
                    a.pop("password", None)
        return self.send_json(status if status else 502, data or {})

    def handle_admin_roles(self):
        status, data = pg_request("GET", "/api/admin-roles")
        roles = []
        if isinstance(data, dict):
            for r in data.get("roles") or []:
                if isinstance(r, dict):
                    roles.append({"id": r.get("id"), "name": r.get("name"),
                                  "is_owner": r.get("is_owner")})
        return self.send_json(status if status else 502, {"roles": roles})

    def handle_nodes(self):
        status, data = pg_request("GET", "/api/nodes")
        if isinstance(data, dict):
            nodes = data.get("nodes") or []
        elif isinstance(data, list):
            nodes = data
        else:
            nodes = []
        safe = []
        for n in nodes:
            if isinstance(n, dict):
                safe.append({k: n.get(k) for k in (
                    "id", "name", "address", "port", "status", "message",
                    "usage_coefficient", "xray_version", "node_version",
                    "uplink", "downlink", "data_limit")})
        return self.send_json(status if status else 502, safe)

    def handle_admin_create(self):
        body = self.read_json_body()
        username = str(body.get("username") or "").strip()
        password = str(body.get("password") or "")
        if not username or not password:
            return self.send_json(400, {"error": "username and password required"})
        payload = {"username": username, "password": password,
                   "role_id": int(body.get("role_id") or 3)}
        limit_gb = body.get("data_limit_gb")
        if limit_gb not in (None, ""):
            payload["data_limit"] = int(float(limit_gb) * 1024 ** 3)
        status, data = pg_request("POST", "/api/admin", payload)
        if isinstance(data, dict):
            data.pop("password", None)
        return self.send_json(status if status else 502, data or {})

    def handle_admin_modify(self, raw_username):
        from urllib.parse import unquote
        username = unquote(raw_username)
        body = self.read_json_body()
        payload = {}
        if "data_limit_gb" in body:
            v = body.get("data_limit_gb")
            payload["data_limit"] = None if v in (None, "") else int(float(v) * 1024 ** 3)
        if body.get("status") in ("active", "disabled"):
            payload["status"] = body["status"]
        if body.get("password"):
            payload["password"] = str(body["password"])
        if not payload:
            return self.send_json(400, {"error": "nothing to change"})
        status, data = pg_request("PUT", "/api/admin/" + username, payload)
        if isinstance(data, dict):
            data.pop("password", None)
        return self.send_json(status if status else 502, data or {})

    def handle_admin_delete(self, raw_username):
        from urllib.parse import unquote
        username = unquote(raw_username)
        if username == self.admin:
            return self.send_json(400, {"error": "cannot delete yourself"})
        status, data = pg_request("DELETE", "/api/admin/" + username)
        return self.send_json(status if status else 502, data or {"ok": True})

    def handle_admin_coefficient(self, raw_username):
        from urllib.parse import unquote
        username = unquote(raw_username)
        body = self.read_json_body()
        try:
            coefficient = float(body.get("coefficient"))
        except (TypeError, ValueError):
            return self.send_json(400, {"error": "coefficient must be a number"})
        if not (0.01 <= coefficient <= 100):
            return self.send_json(400, {"error": "coefficient out of range"})
        ok, err = admin_coeff_set(username, coefficient)
        if not ok:
            return self.send_json(404, {"error": err})
        return self.send_json(200, {"ok": True, "admin": username,
                                    "coefficient": coefficient})

    # ---- destinations (xray access log, node "main" only) --------------
    def _parse_dest_query(self, query, default_limit, max_limit):
        user_id = None
        vals = query.get("user_id")
        if vals:
            try:
                user_id = int(vals[0])
            except ValueError:
                raise ValueError("invalid user_id")
        limit = default_limit
        vals = query.get("limit")
        if vals:
            try:
                limit = max(1, min(max_limit, int(vals[0])))
            except ValueError:
                pass
        return user_id, limit

    def handle_destinations(self, query):
        user_id, limit = self._parse_dest_query(query, 50, 500)
        sql = "SELECT user_id, domain, hits, last_seen FROM destinations"
        params = []
        if user_id is not None:
            sql += " WHERE user_id=?"
            params.append(user_id)
        sql += " ORDER BY hits DESC LIMIT ?"
        params.append(limit)
        rows = dest_db_rows(sql, params)
        names = get_user_id_map()
        return self.send_json(200, {"destinations": [
            {"user_id": r["user_id"], "username": names.get(r["user_id"]),
             "domain": r["domain"], "hits": r["hits"], "last_seen": r["last_seen"]}
            for r in rows]})

    def handle_destinations_recent(self, query):
        user_id, limit = self._parse_dest_query(query, 100, 500)
        sql = "SELECT ts, user_id, dest, proto, accepted FROM recent"
        params = []
        if user_id is not None:
            sql += " WHERE user_id=?"
            params.append(user_id)
        sql += " ORDER BY ts DESC, id DESC LIMIT ?"
        params.append(limit)
        rows = dest_db_rows(sql, params)
        names = get_user_id_map()
        return self.send_json(200, {"recent": [
            {"ts": r["ts"], "user_id": r["user_id"], "username": names.get(r["user_id"]),
             "dest": r["dest"], "proto": r["proto"], "accepted": bool(r["accepted"])}
            for r in rows]})

    def handle_destinations_users(self):
        rows = dest_db_rows(
            "SELECT user_id, SUM(hits) AS total_hits, MAX(last_seen) AS last_seen"
            " FROM destinations GROUP BY user_id ORDER BY last_seen DESC")
        names = get_user_id_map()
        return self.send_json(200, {"users": [
            {"user_id": r["user_id"], "username": names.get(r["user_id"]),
             "total_hits": r["total_hits"], "last_seen": r["last_seen"]}
            for r in rows]})

    def handle_users(self, query):
        params = {}
        for key in ("limit", "offset", "search", "status", "sort"):
            vals = query.get(key)
            if vals:
                params[key] = vals[0]
        if "limit" in params:
            try:
                params["limit"] = str(max(1, min(200, int(params["limit"]))))
            except ValueError:
                params["limit"] = "50"
        if "offset" in params:
            try:
                params["offset"] = str(max(0, int(params["offset"])))
            except ValueError:
                params["offset"] = "0"
        qs = urlparse.urlencode(params)
        path = "/api/users" + ("?" + qs if qs else "")
        status, data = pg_request("GET", path)
        if status == 0:
            return self.send_json(502, data)
        if status == 200 and isinstance(data, dict) and isinstance(data.get("users"), list):
            coeffs = coeff_all()
            admin_coeffs = admin_coeff_all()
            for u in data["users"]:
                if isinstance(u, dict):
                    creator = (u.get("admin") or {}).get("username")
                    u["coefficient"] = coeffs.get(u.get("username")) or \
                        admin_coeffs.get(creator, 1)
        return self.send_json(status, data)

    def handle_settings_save(self):
        body = self.read_json_body()
        data = body.get("settings")
        if not isinstance(data, dict):
            return self.send_json(400, {"error": "settings must be an object"})
        if len(json.dumps(data)) > 20000:
            return self.send_json(400, {"error": "settings too large"})
        settings_set(self.admin, data)
        return self.send_json(200, {"ok": True})

    def handle_coefficient(self, raw_username):
        username = urlparse.unquote(raw_username)
        if not valid_username(username):
            return self.send_json(400, {"error": "invalid username"})
        body = self.read_json_body()
        try:
            coefficient = float(body.get("coefficient"))
        except (TypeError, ValueError):
            return self.send_json(400, {"error": "invalid coefficient"})
        if coefficient < 0.01 or coefficient > 100:
            return self.send_json(400, {"error": "coefficient out of range (0.01-100)"})
        status, user = pg_request("GET", "/api/user/%s" % urlparse.quote(username, safe=""))
        if status != 200 or not isinstance(user, dict) or "username" not in user:
            return self.send_json(status if status else 502,
                                  {"error": "user_not_found", "detail": user})
        ok, err = coeff_set(username, coefficient)
        if not ok:
            return self.send_json(500, {"error": "coefficient_failed", "detail": str(err)[:200]})
        append_volume_log({
            "admin": self.admin, "user": username, "mode": "coefficient",
            "coefficient": coefficient, "applied": True,
        })
        return self.send_json(200, {"ok": True, "username": username,
                                    "coefficient": coefficient})

    def handle_create(self):
        body = self.read_json_body()
        username = body.get("username")
        if not valid_username(username):
            return self.send_json(400, {"error": "invalid username"})
        upstream = {"username": username, "status": "active"}
        if body.get("data_limit_gb") not in (None, ""):
            upstream["data_limit"] = gb_to_bytes(body["data_limit_gb"])
        if body.get("expire_days") not in (None, ""):
            try:
                days = float(body["expire_days"])
            except (TypeError, ValueError):
                raise ValueError("invalid expire_days")
            if days < 0 or days > 3650:
                raise ValueError("expire_days out of range")
            exp = datetime.now(timezone.utc) + timedelta(days=days)
            upstream["expire"] = exp.strftime("%Y-%m-%dT%H:%M:%SZ")
        if body.get("group_ids") is not None:
            gids = body["group_ids"]
            if not isinstance(gids, list) or not all(isinstance(g, int) for g in gids):
                raise ValueError("invalid group_ids")
            upstream["group_ids"] = gids
        else:
            upstream["group_ids"] = []
        if body.get("hwid_limit") not in (None, ""):
            hl = int(body["hwid_limit"])
            if hl < 0 or hl > 100:
                raise ValueError("hwid_limit out of range")
            upstream["hwid_limit"] = hl
        if body.get("note") not in (None, ""):
            note = str(body["note"])[:500]
            upstream["note"] = note
        return self.passthrough("POST", "/api/user", body=upstream)

    def handle_modify(self, username):
        body = self.read_json_body()
        upstream = {}
        if "data_limit_gb" in body:
            v = body["data_limit_gb"]
            upstream["data_limit"] = None if v in (None, "") else gb_to_bytes(v)
        if "expire_days" in body:
            v = body["expire_days"]
            if v in (None, ""):
                upstream["expire"] = None
            else:
                days = float(v)
                if days < 0 or days > 3650:
                    raise ValueError("expire_days out of range")
                exp = datetime.now(timezone.utc) + timedelta(days=days)
                upstream["expire"] = exp.strftime("%Y-%m-%dT%H:%M:%SZ")
        if "status" in body:
            if body["status"] not in ("active", "disabled", "on_hold"):
                raise ValueError("invalid status")
            upstream["status"] = body["status"]
        if "note" in body:
            upstream["note"] = None if body["note"] in (None, "") else str(body["note"])[:500]
        if "hwid_limit" in body:
            v = body["hwid_limit"]
            upstream["hwid_limit"] = None if v in (None, "") else int(v)
        if "group_ids" in body:
            gids = body["group_ids"]
            if not isinstance(gids, list) or not all(isinstance(g, int) for g in gids):
                raise ValueError("invalid group_ids")
            upstream["group_ids"] = gids
        if not upstream:
            return self.send_json(400, {"error": "nothing to update"})
        return self.passthrough("PUT", "/api/user/%s" % urlparse.quote(username, safe=""),
                                body=upstream)

    def handle_disabled(self, raw_username):
        username = urlparse.unquote(raw_username)
        if not valid_username(username):
            return self.send_json(400, {"error": "invalid username"})
        body = self.read_json_body()
        if not isinstance(body.get("disabled"), bool):
            return self.send_json(400, {"error": "disabled must be boolean"})
        return self.passthrough("PUT", "/api/user/%s/disabled" % urlparse.quote(username, safe=""),
                                body={"disabled": body["disabled"]})

    def handle_volume(self, raw_username):
        username = urlparse.unquote(raw_username)
        if not valid_username(username):
            return self.send_json(400, {"error": "invalid username"})
        body = self.read_json_body()
        mode = body.get("mode")
        if mode not in ("add_limit", "set_used"):
            return self.send_json(400, {"error": "invalid mode"})
        new_bytes = gb_to_bytes(body.get("gb"))
        status, user = pg_request("GET", "/api/user/%s" % urlparse.quote(username, safe=""))
        if status != 200 or not isinstance(user, dict) or "username" not in user:
            return self.send_json(status if status else 502,
                                  {"error": "user_not_found", "detail": user})
        if mode == "add_limit":
            old_limit = user.get("data_limit")
            new_limit = (old_limit or 0) + new_bytes
            st, data = pg_request("PUT", "/api/user/%s" % urlparse.quote(username, safe=""),
                                  body={"data_limit": new_limit})
            if st != 200:
                return self.send_json(st if st else 502,
                                      {"error": "update_failed", "detail": data})
            st2, fresh = pg_request("GET", "/api/user/%s" % urlparse.quote(username, safe=""))
            applied = st2 == 200 and isinstance(fresh, dict) \
                and fresh.get("data_limit") == new_limit
            append_volume_log({
                "admin": self.admin, "user": username, "mode": mode,
                "gb": body.get("gb"),
                "old_limit_gb": bytes_to_gb(old_limit),
                "new_limit_gb": bytes_to_gb(new_limit),
                "applied": applied,
            })
            return self.send_json(200, {
                "ok": applied, "mode": mode,
                "old_limit_gb": bytes_to_gb(old_limit),
                "new_limit_gb": bytes_to_gb(new_limit),
                "verified": applied,
            })
        # mode == "set_used": direct DB update (API has no used_traffic field).
        # The DB update also propagates the delta to the creator admin's
        # used_traffic, mirroring what Pasargard's record_usages job does.
        old_used = user.get("used_traffic")
        ok, res = db_set_used_traffic(username, new_bytes)
        if not ok:
            append_volume_log({
                "admin": self.admin, "user": username, "mode": mode,
                "gb": body.get("gb"),
                "old_used_gb": bytes_to_gb(old_used),
                "new_used_gb": bytes_to_gb(new_bytes),
                "applied": False, "error": str(res)[:100],
            })
            return self.send_json(500, {"error": "db_update_failed", "detail": str(res)[:200]})
        st2, fresh = pg_request("GET", "/api/user/%s" % urlparse.quote(username, safe=""))
        applied = st2 == 200 and isinstance(fresh, dict) \
            and fresh.get("used_traffic") == new_bytes
        info = res if isinstance(res, dict) else {}
        append_volume_log({
            "admin": self.admin, "user": username, "mode": mode,
            "gb": body.get("gb"),
            "old_used_gb": bytes_to_gb(old_used),
            "new_used_gb": bytes_to_gb(new_bytes),
            "delta_gb": bytes_to_gb(info.get("delta")),
            "creator_admin": info.get("admin_username"),
            "creator_admin_new_used_gb": bytes_to_gb(info.get("admin_new_used")),
            "applied": applied,
        })
        return self.send_json(200, {
            "ok": applied, "mode": mode,
            "old_used_gb": bytes_to_gb(old_used),
            "new_used_gb": bytes_to_gb(new_bytes),
            "delta_gb": bytes_to_gb(info.get("delta")),
            "creator_admin": info.get("admin_username"),
            "creator_admin_new_used_gb": bytes_to_gb(info.get("admin_new_used")),
            "verified": applied,
        })

    def handle_volume_history(self, query):
        user = (query.get("user") or [None])[0]
        entries = []
        try:
            with open(VOLUME_LOG, "r") as f:
                lines = f.readlines()[-500:]
        except FileNotFoundError:
            lines = []
        for line in lines:
            try:
                e = json.loads(line)
            except Exception:
                continue
            if user and e.get("user") != user:
                continue
            entries.append(e)
        return self.send_json(200, {"history": entries[-100:][::-1]})

    # ---- per-user routing / restrictions ------------------------------
    def handle_user_routing(self):
        rules = list_stored_rules()
        names = get_user_id_map()
        live = live_user_rules_cached()
        cores = db_fetch_in_use_cores()
        core_names = {c["core_id"]: c["node_name"] for c in cores}
        out = []
        for r in rules:
            uid = r["user_id"]
            applies = sorted(cid for cid, users in live.items() if uid in users)
            missing = sorted(set(core_names) - set(applies))
            out.append({**r, "username": names.get(uid),
                        "applies_to": applies,
                        "applies_to_names": [core_names.get(c, str(c)) for c in applies],
                        "missing_on": missing,
                        "missing_on_names": [core_names.get(c, str(c)) for c in missing]})
        return self.send_json(200, {"rules": out, "cores": cores})

    def handle_user_routing_status(self):
        with ROLLOUT_LOCK:
            job = ROLLOUT.get("job")
            running = ROLLOUT.get("running")
        return self.send_json(200, {"running": running, "job": job})

    def handle_user_routing_outbounds(self):
        cores = db_fetch_in_use_cores()
        lists = db_fetch_core_lists()
        by_tag = {}
        for c in cores:
            node_name = c["node_name"]
            for tag in lists.get(c["core_id"], {}).get("outbounds", []):
                entry = by_tag.setdefault(tag, {"tag": tag, "core_ids": [], "node_names": []})
                entry["core_ids"].append(c["core_id"])
                entry["node_names"].append(node_name)
        outbounds = sorted(by_tag.values(), key=lambda x: x["tag"])
        return self.send_json(200, {"outbounds": outbounds})

    def handle_user_routing_set(self):
        body = self.read_json_body()
        try:
            user_id = int(body.get("user_id"))
        except (TypeError, ValueError):
            return self.send_json(400, {"error": "invalid user_id"})
        mode = body.get("mode")
        if mode not in ROUTING_MODES:
            return self.send_json(400, {"error": "invalid mode"})
        domains = []
        if mode in ("allowlist", "blocklist"):
            raw = body.get("domains")
            if not isinstance(raw, list):
                return self.send_json(400, {"error": "domains must be a list"})
            domains, bad = normalize_domains(raw)
            if bad:
                return self.send_json(400, {"error": "invalid domains: %s" % ", ".join(bad[:5])})
            if not domains:
                return self.send_json(400, {"error": "at least one domain is required"})
        outbound = None
        if mode == "outbound":
            outbound = body.get("outbound")
            if not isinstance(outbound, str) or not outbound:
                return self.send_json(400, {"error": "outbound is required"})
        names = get_user_id_map()
        if user_id not in names:
            # the user may have been created seconds ago — refresh once
            names = get_user_id_map(force=True)
        if user_id not in names:
            return self.send_json(404, {"error": "user_not_found"})
        core_ids = body.get("core_ids")
        if core_ids is None:
            core_ids = [c["core_id"] for c in db_fetch_in_use_cores()]
        elif not isinstance(core_ids, list) or not all(isinstance(c, int) for c in core_ids):
            return self.send_json(400, {"error": "invalid core_ids"})
        rules = list_stored_rules()
        new_rules = [r for r in rules if r["user_id"] != user_id]
        new_rule = {"user_id": user_id, "mode": mode, "domains": domains,
                    "outbound": outbound, "status": "pending",
                    "updated_at": int(time.time())}
        new_rules.append(new_rule)
        store_rule(new_rule)
        job, err = start_rollout(new_rules, core_ids, "set", user_id)
        if err:
            return self.send_json(409, {"error": err})
        return self.send_json(202, {"ok": True, "applying": True, "job_id": job["id"],
                                    "note": "در حال اعمال روی %d نود — وضعیت را از تب محدودیت‌ها دنبال کنید"
                                            % len(core_ids)})

    def handle_user_routing_delete(self, user_id):
        rules = list_stored_rules()
        if not any(r["user_id"] == user_id for r in rules):
            return self.send_json(404, {"error": "no_rule_for_user"})
        try:
            body = self.read_json_body()
        except Exception:
            body = {}
        core_ids = (body or {}).get("core_ids")
        if core_ids is None:
            core_ids = [c["core_id"] for c in db_fetch_in_use_cores()]
        elif not isinstance(core_ids, list) or not all(isinstance(c, int) for c in core_ids):
            return self.send_json(400, {"error": "invalid core_ids"})
        new_rules = [r for r in rules if r["user_id"] != user_id]
        job, err = start_rollout(new_rules, core_ids, "delete", user_id)
        if err:
            return self.send_json(409, {"error": err})
        return self.send_json(202, {"ok": True, "applying": True, "job_id": job["id"],
                                    "note": "در حال حذف محدودیت از %d نود" % len(core_ids)})

    def handle_locations(self):
        s1, nodes_data = pg_request("GET", "/api/nodes")
        s2, groups_data = pg_request("GET", "/api/groups")
        if s1 != 200 or s2 != 200:
            return self.send_json(502, {"error": "upstream_unreachable"})
        nodes = nodes_data.get("nodes") or []
        groups = groups_data.get("groups") or []
        core_to_node = {}
        for n in nodes:
            if n.get("core_config_id"):
                core_to_node[n["core_config_id"]] = {
                    "node_id": n["id"], "node_name": n.get("name"),
                    "node_status": n.get("status")}
        tag_cores = db_fetch_tag_cores()
        out_groups = []
        for g in groups:
            node_ids = set()
            for tag in (g.get("inbound_tags") or []):
                for cid in tag_cores.get(tag, []):
                    if cid in core_to_node:
                        node_ids.add(core_to_node[cid]["node_id"])
            node_names = sorted({core_to_node[cid]["node_name"]
                                 for tag in (g.get("inbound_tags") or [])
                                 for cid in tag_cores.get(tag, [])
                                 if cid in core_to_node and core_to_node[cid]["node_name"]})
            out_groups.append({"id": g["id"], "name": g.get("name"),
                               "is_disabled": bool(g.get("is_disabled")),
                               "node_ids": sorted(node_ids),
                               "node_names": node_names,
                               "clean": len(node_ids) == 1})
        return self.send_json(200, {
            "nodes": [{"id": n["id"], "name": n.get("name"), "status": n.get("status"),
                       "core_config_id": n.get("core_config_id")} for n in nodes],
            "groups": out_groups})


def main():
    log("starting panel backend on %s:%d" % (HOST, PORT))
    threading.Thread(target=coeff_checker_loop, daemon=True,
                     name="coefficient-checker").start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
