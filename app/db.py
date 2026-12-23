import json
import os
import sqlite3
import time
from contextlib import contextmanager

from . import config

METRICS = ["latency", "load1", "load5", "load15", "load_pct", "mem_pct", "swap_pct",
           "free_bytes", "db_bytes", "users", "active5", "active1h", "active24h",
           "files", "shares", "link_shares", "open_links",
           "opcache_hit", "opcache_pct", "apcu_pct", "fpm_active"]
STATES = ["up", "down", "maintenance", "auth"]
HOUR = 3600
PATH = os.path.join(config.DATA_DIR, "monitor.db")


@contextmanager
def connect():
    c = sqlite3.connect(PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    try:
        with c:
            yield c
    finally:
        c.close()


def init():
    os.makedirs(config.DATA_DIR, exist_ok=True)
    os.close(os.open(PATH, os.O_CREAT | os.O_RDWR, 0o600))
    os.chmod(PATH, 0o600)  # holds the server tokens
    cols = ", ".join(f"{m} REAL" for m in METRICS)
    maxes = ", ".join(f"{m}_max REAL" for m in METRICS)
    counts = ", ".join(f"n_{s} INTEGER NOT NULL" for s in STATES)
    with connect() as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.executescript(f"""
        CREATE TABLE IF NOT EXISTS servers(
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL UNIQUE,
            token TEXT NOT NULL, verify_tls INTEGER NOT NULL DEFAULT 1,
            state TEXT, error TEXT, last_poll REAL, last_ok REAL,
            info TEXT, updates TEXT, updates_at REAL);
        CREATE TABLE IF NOT EXISTS samples(
            server_id INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
            ts REAL NOT NULL, state TEXT NOT NULL, {cols}, PRIMARY KEY(server_id, ts)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS hourly(
            server_id INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
            ts REAL NOT NULL, {counts}, {cols}, {maxes}, PRIMARY KEY(server_id, ts)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS alerts(
            id INTEGER PRIMARY KEY,
            server_id INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
            kind TEXT NOT NULL, severity TEXT NOT NULL, message TEXT NOT NULL,
            opened REAL NOT NULL, closed REAL);
        CREATE UNIQUE INDEX IF NOT EXISTS one_open ON alerts(server_id, kind) WHERE closed IS NULL;
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS outbox(
            id INTEGER PRIMARY KEY, channel TEXT NOT NULL, subject TEXT NOT NULL, body TEXT NOT NULL,
            report_id INTEGER, tries INTEGER NOT NULL DEFAULT 0, next_try REAL NOT NULL, error TEXT);
        CREATE TABLE IF NOT EXISTS reports(
            id INTEGER PRIMARY KEY, title TEXT NOT NULL, kind TEXT NOT NULL,
            start REAL NOT NULL, end REAL NOT NULL, created REAL NOT NULL, html TEXT NOT NULL);
        DROP VIEW IF EXISTS raw_v;
        CREATE VIEW raw_v AS SELECT server_id, ts,
            {", ".join(f"state='{s}' AS n_{s}" for s in STATES)},
            {", ".join(METRICS)}, {", ".join(f"{m} AS {m}_max" for m in METRICS)} FROM samples;
        """)
        have = {r["name"] for r in c.execute("PRAGMA table_info(servers)")}
        for col in ("log_key TEXT", "agent_seen REAL", "agent_files TEXT", "scan_id INTEGER"):  # added in 1.1 and 1.2
            if col.split()[0] not in have:
                c.execute(f"ALTER TABLE servers ADD COLUMN {col}")
        from . import logs, security
        logs.init(c)
        security.init(c)


def settings():
    with connect() as c:
        stored = {r["key"]: json.loads(r["value"]) for r in c.execute("SELECT * FROM settings")}
    return {k: stored[k] if k in stored else config.from_env(k) for k in config.BY_KEY}


def save_settings(values):
    with connect() as c:
        c.executemany("INSERT OR REPLACE INTO settings VALUES(?,?)",
                      [(k, json.dumps(v)) for k, v in values.items()])


def servers():
    with connect() as c:
        return [dict(r) for r in c.execute("SELECT * FROM servers ORDER BY name COLLATE NOCASE, id")]


def server(sid):
    with connect() as c:
        r = c.execute("SELECT * FROM servers WHERE id=?", (sid,)).fetchone()
    return dict(r) if r else None


def add_sample(sid, ts, state, metrics):
    keys = [m for m in METRICS if metrics.get(m) is not None]
    with connect() as c:
        c.execute(f"INSERT OR REPLACE INTO samples(server_id,ts,state{''.join(',' + k for k in keys)}) "
                  f"VALUES(?,?,?{',?' * len(keys)})", [sid, ts, state] + [metrics[k] for k in keys])


def rollup(sid, now=None):
    """Rebuild hourly rows from the last stored hour up to now."""
    now = now or time.time()
    with connect() as c:
        last = c.execute("SELECT MAX(ts) FROM hourly WHERE server_id=?", (sid,)).fetchone()[0]
        since = (last - HOUR) if last else 0
        c.execute(f"""INSERT OR REPLACE INTO hourly
            SELECT server_id, CAST(ts/{HOUR} AS INTEGER)*{HOUR} AS h,
              {",".join(f"SUM(n_{s})" for s in STATES)},
              {",".join(f"AVG({m})" for m in METRICS)},
              {",".join(f"MAX({m})" for m in METRICS)}
            FROM raw_v WHERE server_id=? AND ts>=? AND ts<=? GROUP BY h""", (sid, since, now))


def prune(raw_days, hourly_days, now=None):
    now = now or time.time()
    with connect() as c:
        c.execute("DELETE FROM samples WHERE ts<?", (now - raw_days * 86400,))
        c.execute("DELETE FROM hourly WHERE ts<?", (now - hourly_days * 86400,))
        c.execute("DELETE FROM alerts WHERE closed<?", (now - hourly_days * 86400,))


def _source(start, end, raw_days):
    fresh = start >= time.time() - raw_days * 86400
    return "raw_v" if fresh and end - start <= 8.1 * 86400 else "hourly"


def series(sid, start, end, raw_days, poll=60, points=240):
    """Bucketed averages. Buckets without data come back as None so gaps show."""
    src = _source(start, end, raw_days)
    step = max((end - start) / points, HOUR if src == "hourly" else poll * 1.5)
    n = max(1, int((end - start) / step + 0.999))
    avgs = ",".join(f"SUM({m}*n_up)/NULLIF(SUM(CASE WHEN {m} IS NOT NULL THEN n_up END),0)" for m in METRICS)
    with connect() as c:
        rows = c.execute(f"""SELECT CAST((ts-?)/? AS INTEGER) b, {",".join(f"SUM(n_{s})" for s in STATES)}, {avgs}
            FROM {src} WHERE server_id=? AND ts>=? AND ts<? GROUP BY b""",
                         (start, step, sid, start, end)).fetchall()
    out = {k: [None] * n for k in STATES + METRICS}
    for r in rows:
        if 0 <= r[0] < n:
            for i, k in enumerate(STATES + METRICS):
                out[k][r[0]] = r[i + 1]
    out["t"] = [round(start + i * step) for i in range(n)]
    out["step"] = step
    return out


def summary(sid, start, end, raw_days):
    """Uptime plus average, peak, first and last value of every metric."""
    src = _source(start, end, raw_days)
    args = (sid, start, end)
    where = f"FROM {src} WHERE server_id=? AND ts>=? AND ts<?"
    out = {}
    with connect() as c:
        for s, v in zip(STATES, c.execute(f"SELECT {','.join(f'SUM(n_{s})' for s in STATES)} {where}", args).fetchone()):
            out[s] = v or 0
        sel = ",".join(f"SUM({m}*n_up)/NULLIF(SUM(CASE WHEN {m} IS NOT NULL THEN n_up END),0), MAX({m}_max)" for m in METRICS)
        row = c.execute(f"SELECT {sel} {where}", args).fetchone()
        for i, m in enumerate(METRICS):
            ends = [c.execute(f"SELECT {m} {where} AND {m} IS NOT NULL ORDER BY ts {d} LIMIT 1", args).fetchone()
                    for d in ("ASC", "DESC")]
            out[m] = {"avg": row[2 * i], "max": row[2 * i + 1],
                      "first": ends[0][0] if ends[0] else None, "last": ends[1][0] if ends[1] else None}
    polled = out["up"] + out["down"]
    out["uptime"] = 100 * out["up"] / polled if polled else None
    return out


def days_until_full(sid, raw_days, days=7, now=None, min_days=2):
    """Straight-line projection of free disk space. None when it isn't shrinking
    or there is less than two days of history."""
    now = now or time.time()
    s = series(sid, now - days * 86400, now, raw_days, points=days * 24)
    pts = [(t, v) for t, v in zip(s["t"], s["free_bytes"]) if v is not None]
    if len(pts) < 12 or pts[-1][0] - pts[0][0] < min_days * 86400:
        return None
    mt = sum(p[0] for p in pts) / len(pts)
    mv = sum(p[1] for p in pts) / len(pts)
    slope = sum((t - mt) * (v - mv) for t, v in pts) / sum((t - mt) ** 2 for t, _ in pts)
    if slope >= 0:
        return None
    left = pts[-1][1] / -slope / 86400
    return left if left < 3650 else None


def alerts(sid=None, start=None, end=None, limit=200):
    q, a = "SELECT a.*, s.name server FROM alerts a JOIN servers s ON s.id=a.server_id WHERE 1", []
    if sid:
        q, a = q + " AND server_id=?", a + [sid]
    if start is not None:
        q, a = q + " AND opened<? AND (closed IS NULL OR closed>=?)", a + [end, start]
    with connect() as c:
        return [dict(r) for r in c.execute(q + " ORDER BY closed IS NOT NULL, opened DESC LIMIT ?", a + [limit])]
