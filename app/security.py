"""Finds sign-ins worth a look. Runs over new log entries in the order they arrive."""
import re
import time

from . import db, geo, logs, notify, report

RULES = {
    "guessed": ("critical", "Signed in after many failures"),
    "second_factor": ("critical", "Right password, failed second step"),
    "country_block": ("critical", "Sign-in from an unexpected country"),
    "travel": ("warning", "Two places too far apart"),
    "new_country": ("warning", "First sign-in from a new country"),
    "spray": ("warning", "One address trying many accounts"),
}
FAILS_BEFORE, SPRAY_USERS, MFA_FAILS = 5, 4, 3
TRAVEL_KM, TRAVEL_KMH = 1000, 1000  # location data for mobile networks is easily a few hundred km off


def init(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS findings(
        id INTEGER PRIMARY KEY, server_id INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
        ts REAL NOT NULL, rule TEXT NOT NULL, severity TEXT NOT NULL, user TEXT, ip TEXT, code TEXT,
        message TEXT NOT NULL, dedupe TEXT NOT NULL, verdict TEXT, UNIQUE(server_id, dedupe));
    CREATE TABLE IF NOT EXISTS places(
        server_id INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
        user TEXT NOT NULL, code TEXT NOT NULL, first REAL NOT NULL, trusted INTEGER NOT NULL,
        PRIMARY KEY(server_id, user, code)) WITHOUT ROWID;
    """)


def countries(text):
    return {x.upper() for x in re.split(r"[\s,;]+", text or "") if x}


def scan(srv, st):
    """Check sign-ins stored since the last scan. Waits for the location database, unless it can't be had."""
    if not srv["log_key"] or not (geo.ready() or geo.status["error"]):
        return
    sid = srv["id"]
    with db.connect() as c:
        rows = [dict(r) for r in c.execute("""SELECT id, ts, action, user, ip FROM logs WHERE server_id=? AND id>? AND kind='signin'
            ORDER BY id LIMIT 5000""", (sid, srv["scan_id"] or 0))]
    if not rows:
        return
    found = []
    with db.connect() as c:
        for r in sorted(rows, key=lambda r: r["ts"]):
            for rule, key, msg in check(c, sid, r, countries(st["expected_countries"])):
                place = geo.lookup(r["ip"]) if r["ip"] else None
                sev = RULES[rule][0]
                # one finding per case and day, however many entries it produces
                n = c.execute("""INSERT OR IGNORE INTO findings(server_id,ts,rule,severity,user,ip,code,message,dedupe) VALUES(?,?,?,?,?,?,?,?,?)""",
                              (sid, r["ts"], rule, sev, r["user"], r["ip"], (place or {}).get("code"), msg, f"{rule}|{key}|{int(r['ts'] // 86400)}")).rowcount
                if n:
                    found.append((r["ts"], sev, RULES[rule][1], msg))
        c.execute("UPDATE servers SET scan_id=? WHERE id=?", (max(r["id"] for r in rows), sid))
    for ts, sev, title, msg in found:
        # history sent on first contact is shown, but doesn't set off notifications
        if ts > time.time() - 3600 and notify.wanted(sev, st):
            notify.queue(f"{srv['name']}: {title}", msg)


def failures(c, sid, where, args, ts, seconds):
    """Largest count of any log source, since both logs can hold the same failure."""
    r = c.execute(f"""SELECT COUNT(*) n, COUNT(DISTINCT user) u FROM logs WHERE server_id=? AND kind='signin' AND action='Failed sign-in'
        AND ts>? AND ts<=? AND {where} GROUP BY source ORDER BY n DESC LIMIT 1""", (sid, ts - seconds, ts, *args)).fetchone()
    return (r["n"], r["u"]) if r else (0, 0)


def check(c, sid, r, expected):
    ip, user, ts = r["ip"], r["user"], r["ts"]
    place = geo.lookup(ip) if ip else None
    at = f"{ip} ({geo.label(place)})" if place else ip or "an unknown address"
    if r["action"] == "Failed sign-in" and ip:
        n, users = failures(c, sid, "ip=?", (ip,), ts, 3600)
        if users >= SPRAY_USERS:
            yield "spray", ip, f"{at} tried {users} different accounts within an hour."
    elif r["action"] == "Failed two-factor" and user:
        n = c.execute("""SELECT COUNT(*) FROM logs WHERE server_id=? AND kind='signin' AND source='audit' AND action='Failed two-factor'
            AND user=? AND ts>? AND ts<=?""", (sid, user, ts - 3600, ts)).fetchone()[0]
        if n >= MFA_FAILS:
            yield "second_factor", user, f"{user}: the password was right but the second step failed {n} times within an hour, last from {at}. The password may be known to someone else."
    elif r["action"] == "Signed in" and user:
        if ip:
            n, _ = failures(c, sid, "ip=? AND user=?", (ip, user), ts, 3600)
            if n >= FAILS_BEFORE:
                yield "guessed", f"{user}|{ip}", f"{user} signed in from {at} after {n} failed attempts in the hour before."
        code = (place or {}).get("code")
        if not code:
            return
        if expected and code not in expected:
            yield "country_block", f"{user}|{code}", f"{user} signed in from {at}. That country is not on your list."
        known = {x["code"]: x["trusted"] for x in c.execute("SELECT code, trusted FROM places WHERE server_id=? AND user=?", (sid, user))}
        if code not in known:
            c.execute("INSERT INTO places VALUES(?,?,?,?,?)", (sid, user, code, ts, int(not known)))  # the first country is the starting point
        if known and not known.get(code) and not (expected and code not in expected):
            yield "new_country", f"{user}|{code}", f"{user} signed in from {at}. Earlier sign-ins came from {', '.join(sorted(k for k, t in known.items() if t)) or 'elsewhere'}."
        prev = c.execute("""SELECT ip, ts FROM logs WHERE server_id=? AND kind='signin' AND action='Signed in' AND user=? AND id!=? AND ts<=? AND ts>? AND ip IS NOT NULL
            ORDER BY ts DESC LIMIT 10""", (sid, user, r["id"], ts, ts - 86400)).fetchall()
        for p in prev:
            q = geo.lookup(p["ip"])
            if q and q.get("code"):
                dist = geo.km(place, q)
                if dist > TRAVEL_KM and dist / max((ts - p["ts"]) / 3600, 1 / 60) > TRAVEL_KMH:
                    yield "travel", f"{user}|{'|'.join(sorted((ip, p['ip'])))}", (f"{user} signed in from {geo.label(q)} and then {geo.label(place)}, "
                        f"{dist:,.0f} km apart, within {report.duration(ts - p['ts'])}. A VPN can also cause this.")
                break  # compare with the previous located sign-in only


def review(fid, verdict):
    """verdict 'mine' also trusts that country for that user."""
    with db.connect() as c:
        f = c.execute("SELECT * FROM findings WHERE id=?", (fid,)).fetchone()
        if not f:
            return False
        c.execute("UPDATE findings SET verdict=? WHERE id=?", (verdict, fid))
        if verdict == "mine" and f["user"] and f["code"]:
            c.execute("""INSERT INTO places VALUES(?,?,?,?,1) ON CONFLICT(server_id,user,code) DO UPDATE SET trusted=1""",
                      (f["server_id"], f["user"], f["code"], f["ts"]))
    return True


def listing(sid, start=0, end=None, open_only=False, limit=200):
    with db.connect() as c:
        rows = [dict(r) for r in c.execute(f"""SELECT id,ts,rule,severity,user,ip,code,message,verdict FROM findings
            WHERE server_id=? AND ts>=? AND ts<? {'AND verdict IS NULL' if open_only else ''} ORDER BY verdict IS NOT NULL, ts DESC LIMIT ?""",
                                           (sid, start, end or time.time() + 600, limit))]
    return [r | {"title": RULES[r["rule"]][1]} for r in rows]


def origins(sid, start, end):
    """Sign-ins grouped by place, with map positions."""
    with db.connect() as c:
        src = logs.signin_source(c, sid, start, end)
        rows = c.execute("""SELECT ip, SUM(action='Signed in') ok, SUM(action IN ('Failed sign-in','Failed two-factor')) bad, MAX(ts) last, GROUP_CONCAT(DISTINCT user) users
            FROM logs WHERE server_id=? AND kind='signin' AND source=? AND ts>=? AND ts<? AND ip IS NOT NULL GROUP BY ip""", (sid, src, start, end)).fetchall()
        last = c.execute("""SELECT user, ip, MAX(ts) ts, COUNT(*) n FROM logs WHERE server_id=? AND kind='signin' AND action='Signed in' AND ts>=? AND ts<?
            AND user IS NOT NULL GROUP BY user ORDER BY ts DESC LIMIT 50""", (sid, start, end)).fetchall()
    spots, by_country = {}, {}
    for r in rows:
        if not r["ok"] and not r["bad"]:
            continue
        p = geo.lookup(r["ip"])
        name = geo.label(p) or "Unknown"
        s = spots.setdefault(name, {"name": name, "ok": 0, "bad": 0, "last": 0, "ips": []})
        if p and p.get("lat") is not None:
            s["x"], s["y"] = geo.project(p["lat"], p["lon"])
        k = by_country.setdefault((p or {}).get("code") or name, {"ok": 0, "bad": 0, "ips": 0})
        for t in (s, k):
            t["ok"] += r["ok"]
            t["bad"] += r["bad"]
        k["ips"] += 1
        s["last"] = max(s["last"], r["last"])
        s["ips"].append({"ip": r["ip"], "ok": r["ok"], "bad": r["bad"], "users": sorted((r["users"] or "").split(","))[:6]})
    out = sorted(spots.values(), key=lambda s: -(s["ok"] + s["bad"]))
    for s in out:
        s["addresses"] = len(s["ips"])
        s["ips"] = sorted(s["ips"], key=lambda i: -(i["ok"] + i["bad"]))[:20]
    return {"spots": out[:400],
            "countries": sorted(({"code": k, **v} for k, v in by_country.items()), key=lambda x: -(x["ok"] + x["bad"])),
            "users": [{"user": u["user"], "ip": u["ip"], "ts": u["ts"], "n": u["n"], "place": geo.label(geo.lookup(u["ip"])) if u["ip"] else None} for u in last]}
