"""Log entries sent by the forwarder: parsing, storage and queries."""
import re
import time
from datetime import datetime

from . import db

KINDS = ["signin", "file", "preview", "share", "admin", "system", "web"]
Q = r'"(.*)"'
FILE = [(re.compile(r'File with id "[^"]*" %s: "(.*)"$' % verb, re.S), label) for verb, label in
        (("accessed", "Opened"), ("written to", "Changed"), ("created", "Created"), ("deleted", "Deleted"))] + [
    (re.compile(r'File renamed with id "[^"]*" from "(.*)" to "(.*)"$', re.S), "Renamed"),
    (re.compile(r'File id copied from: "[^"]*" to "[^"]*", path from "(.*)" to "(.*)"$', re.S), "Copied"),
    (re.compile(r'File "(.*)" deleted from trash bin\.$', re.S), "Deleted from trash"),
    (re.compile(r'File "(.*)" restored from trash bin\.$', re.S), "Restored from trash"),
    (re.compile(r'Version "[^"]*" of "(.*)" was restored\.$', re.S), "Restored version"),
]
SIGNIN = [(re.compile(r'Login successful: "(.*)"$'), "Signed in"),
          (re.compile(r"""Login failed: ["']?(.*?)["']?(?: \(Remote IP: ['"]?([^'")]*)['"]?\))?$"""), "Failed sign-in"),
          (re.compile(r"Successful two factor attempt by user (\S+)"), "Passed two-factor"),
          (re.compile(r"Failed two factor attempt by user (\S+)"), "Failed two-factor"),
          (re.compile(r"Logout occurred()"), "Signed out")]
FAILED = ("Failed sign-in", "Failed two-factor")
SHARED = re.compile(r'The (?:\S+) "(.*?)" with ID "[^"]*" has been (shared|unshared)(.*?)(?: with permissions.*)?(?: \(Share ID: .*\))?$', re.S)
SHARE_USED = re.compile(r'The shared (\S+) with the token "[^"]*" by "(.*)" has been accessed\.')
WEB = re.compile(r'^(\S+) \S+ (.+?) \[([^\]]+)\] "(\S+) (.*?)(?: HTTP/[\d.]+)?" (\d{3}) (\d+|-)(?: "[^"]*" "([^"]*)")?')
PREVIEW = re.compile(r'Preview accessed: .*path: "(.*)"\)$', re.S)
LEVEL = {0: "Debug", 1: "Info", 2: "Warning", 3: "Error", 4: "Fatal"}


def init(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS logs(
        id INTEGER PRIMARY KEY, server_id INTEGER NOT NULL REFERENCES servers(id) ON DELETE CASCADE,
        ts REAL NOT NULL, source TEXT NOT NULL, pos TEXT NOT NULL, kind TEXT NOT NULL, action TEXT NOT NULL,
        level INTEGER, user TEXT, ip TEXT, target TEXT, detail TEXT, agent TEXT,
        UNIQUE(server_id, source, pos, ts));
    CREATE INDEX IF NOT EXISTS logs_time ON logs(server_id, ts);
    CREATE INDEX IF NOT EXISTS logs_kind ON logs(server_id, kind, ts);
    """)


def path(p):
    """/andy/files/Photos/a.jpg -> Photos/a.jpg"""
    m = re.match(r"^/?[^/]+/files/(.+)$", p, re.S)
    return m.group(1) if m else p


def when(text, fmt=None):
    try:
        d = datetime.strptime(text, fmt) if fmt else datetime.fromisoformat(text)
        return min(d.timestamp(), time.time() + 300)
    except (ValueError, TypeError, OverflowError):
        return None


def blank(v):
    return None if v in (None, "", "--", "-") else str(v)


def parse(source, e):
    """One forwarded entry -> row dict, or None when it can't be read."""
    if source == "web":
        m = WEB.match(e) if isinstance(e, str) else None
        ts = m and when(m[3], "%d/%b/%Y:%H:%M:%S %z")
        if not ts:
            return None
        return dict(ts=ts, kind="web", action=m[4][:20], level=3 if m[6] >= "500" else 2 if m[6] >= "400" else 1,
                    user=blank(m[2]), ip=m[1], target=m[5], detail=f"HTTP {m[6]}, {m[7] if m[7] != '-' else 0} bytes", agent=blank(m[8]))
    if not isinstance(e, dict):
        return None
    ts, msg = when(e.get("time")), str(e.get("message") or "")
    if ts is None:
        return None
    lvl = e.get("level") if isinstance(e.get("level"), int) else None
    method, url = blank(e.get("method")), blank(e.get("url"))
    row = dict(ts=ts, kind="admin" if source == "audit" else "system", level=lvl, user=blank(e.get("user")),
               ip=blank(e.get("remoteAddr")), action="Admin change" if source == "audit" else LEVEL.get(lvl, "Entry"),
               target=msg, detail=" ".join(x for x in (method, url) if x), agent=blank(e.get("userAgent")))
    for rx, label in SIGNIN:
        m = rx.match(msg)
        if m:
            return row | dict(kind="signin", action=label, user=m[1] or row["user"], target=None,
                              ip=row["ip"] or (blank(m[2]) if rx.groups > 1 else None))
    if source == "audit":
        for rx, label in FILE:
            m = rx.match(msg)
            if m:
                return row | dict(kind="file", action=label, target=" to ".join(path(g) for g in m.groups()))
        m = PREVIEW.match(msg)
        if m:
            return row | dict(kind="preview", action="Previewed", target=path(m[1]))
        m = SHARED.match(msg)
        if m:
            how = m[3].replace('"', "").strip()
            return row | dict(kind="share", action=m[2].capitalize(), target=path(m[1]) + (f" ({how})" if how else ""))
        m = SHARE_USED.match(msg)
        if m:
            return row | dict(kind="share", action="Shared link opened", target=f"{m[1].capitalize()} shared by {m[2]}")
        if "publicly shared" in msg or msg.startswith("The permissions of the shared"):
            return row | dict(kind="share", action="Share changed")
    elif e.get("exception"):
        row["detail"] = f"{e['exception']}. {row['detail']}"
    if source != "audit" and blank(e.get("app")):
        row["detail"] = f"{e['app']}: {row['detail']}"
    return row


def store(sid, entries):
    rows = []
    for x in entries:
        if not isinstance(x, dict) or x.get("kind") not in ("audit", "nextcloud", "web"):
            continue
        r = parse(x["kind"], x.get("entry"))
        if r:
            cut = lambda k, n: r[k][:n] if r[k] else None
            rows.append((sid, r["ts"], x["kind"], str(x.get("pos"))[:80], r["kind"], r["action"], r["level"],
                         cut("user", 120), cut("ip", 60), cut("target", 1500), cut("detail", 900), cut("agent", 300)))
    with db.connect() as c:
        c.executemany("""INSERT OR IGNORE INTO logs(server_id,ts,source,pos,kind,action,level,user,ip,target,detail,agent)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
    return len(rows)


def prune(days, max_rows=2_000_000):
    with db.connect() as c:
        c.execute("DELETE FROM logs WHERE ts<?", (time.time() - days * 86400,))
        c.execute("DELETE FROM logs WHERE id<=(SELECT MAX(id) FROM logs)-?", (max_rows,))


def device(agent):
    """Readable name for a user agent: 'Nextcloud desktop on macOS', 'Firefox on Windows'."""
    if not agent:
        return None
    has = lambda *w: any(x in agent for x in w)
    system = next((name for name, words in (("iPhone", ("iPhone",)), ("iPad", ("iPad",)), ("Android", ("Android",)), ("Windows", ("Windows",)),
                  ("macOS", ("Macintosh", "Mac OS", "macOS")), ("Linux", ("Linux", "X11"))) if has(*words)), None)
    app = ("Nextcloud desktop" if has("mirall") else "Nextcloud for iOS" if has("Nextcloud-iOS") else "Nextcloud for Android" if has("Nextcloud-android") else
           "Nextcloud Talk" if has("Nextcloud-Talk") else "NextSync" if has("NextSync") else "DAVx5" if has("DAVx5") else "Edge" if has("Edg/", "EdgA/", "EdgiOS") else
           "Opera" if has("OPR/") else "Firefox" if has("Firefox/", "FxiOS") else "Chrome" if has("Chrome/", "CriOS") else
           "Safari" if has("Safari/") and has("Version/") else None)
    if not app:
        app = re.split(r"[/ (]", agent, maxsplit=1)[0][:40] or agent[:40]
        app = "Unknown app" if app == "Mozilla" else app
    return app if not system or system in app or "for iOS" in app else f"{app} on {system}"


def has_audit(c, sid):
    return bool(c.execute("SELECT 1 FROM logs WHERE server_id=? AND source='audit' LIMIT 1", (sid,)).fetchone())


def signin_source(c, sid, start, end):
    """The audit log if it is there. Without it, the main log still has the failures."""
    return "audit" if has_audit(c, sid) else "nextcloud"


def where(sid, start, end, kind=None, q=None, failed=False, tab=None, level=None, ip=None, previews=False):
    sql, a = "server_id=? AND ts>=? AND ts<?", [sid, start, end]
    if tab == "logs":  # what Nextcloud and the web server logged themselves
        sql += " AND source IN ('nextcloud','web')"
    elif tab == "activity":  # what people did
        with db.connect() as c:
            sql += " AND source='audit'" if has_audit(c, sid) else " AND source='nextcloud' AND kind='signin'"
    if ip:
        sql, a = sql + " AND ip=?", a + [ip]
    if level is not None:
        sql, a = sql + " AND level>=?", a + [level]
    if kind == "anyfile":
        sql += " AND kind IN ('file','preview')"
    elif tab == "activity" and kind not in KINDS and not previews:
        sql += " AND kind!='preview'"  # shown only on request, a photo gallery makes hundreds
    if kind in KINDS:
        sql, a = sql + " AND kind=?", a + [kind]
    if failed:
        sql, a = sql + " AND action IN (?,?)", a + list(FAILED)
    if q:
        like = "%" + re.sub(r"([\\%_])", r"\\\1", q) + "%"
        sql += " AND (" + " OR ".join(f"{f} LIKE ? ESCAPE '\\'" for f in ("user", "ip", "action", "target", "detail")) + ")"
        a += [like] * 5
    return sql, a


def find(sid, start, end, before=None, limit=100, **f):
    sql, a = where(sid, start, end, **f)
    if before:
        sql, a = sql + " AND (ts,id)<(?,?)", a + list(before)
    with db.connect() as c:
        return [dict(r) for r in c.execute(
            f"SELECT id,ts,kind,action,level,user,ip,target,detail,agent FROM logs WHERE {sql} ORDER BY ts DESC, id DESC LIMIT ?", a + [limit])]


def histogram(sid, start, end, n=80, **f):
    sql, a = where(sid, start, end, **f)
    step, out = (end - start) / n, [0] * n
    with db.connect() as c:
        for b, k in c.execute(f"SELECT CAST((ts-?)/? AS INTEGER), COUNT(*) FROM logs WHERE {sql} GROUP BY 1", [start, step] + a):
            if 0 <= b < n:
                out[b] = k
    return {"start": start, "step": step, "counts": out}


def failed_count(c, sid, start, end):
    """The same failure can be in both the audit and the main log, so take the larger count."""
    r = c.execute("""SELECT COUNT(*) FROM logs WHERE server_id=? AND kind='signin' AND ts>=? AND ts<? AND action IN (?,?)
                     GROUP BY source ORDER BY 1 DESC LIMIT 1""", (sid, start, end, *FAILED)).fetchone()
    return r[0] if r else 0


def addresses(sid, start, end, q=None):
    """Who came from where and how much they did, busiest and most recent first."""
    sql, a = where(sid, start, end, q=q, tab="activity", previews=True)
    with db.connect() as c:
        rows = c.execute(f"""SELECT ip, GROUP_CONCAT(DISTINCT CASE WHEN action NOT LIKE 'Failed%' THEN user END) users,
            SUM(action='Signed in') signins, SUM(action IN ('Failed sign-in','Failed two-factor')) failed,
            SUM(kind='file') files, SUM(kind='preview') previews, SUM(kind='share') shares, MAX(ts) last
            FROM logs WHERE {sql} AND ip IS NOT NULL GROUP BY ip ORDER BY files+previews>0 DESC, last DESC LIMIT 500""", a).fetchall()
        devices = {}
        for ip, agent in c.execute(f"SELECT DISTINCT ip, agent FROM logs WHERE {sql} AND ip IS NOT NULL AND agent IS NOT NULL LIMIT 5000", a):
            devices.setdefault(ip, set()).add(device(agent))
    return [dict(r) | {"users": sorted(x for x in (r["users"] or "").split(",") if x), "devices": sorted(devices.get(r["ip"], ()))[:6]} for r in rows]


def overview(sid, start, end):
    a = (sid, start, end)
    base = "FROM logs WHERE server_id=? AND ts>=? AND ts<?"
    with db.connect() as c:
        kinds = {r[0]: r[1] for r in c.execute(f"SELECT kind, COUNT(*) {base} GROUP BY kind", a)}
        one = lambda cond: c.execute(f"SELECT COUNT(*) {base} AND {cond}", a).fetchone()[0]
        top = lambda col, cond, order="n": [dict(r) for r in c.execute(
            f"SELECT {col} name, COUNT(*) n {base} AND {cond} AND {col} IS NOT NULL GROUP BY 1 ORDER BY {order} DESC LIMIT 6", a)]
        src = signin_source(c, *a)
        return {"audit": has_audit(c, sid), "kinds": kinds, "signins": one("kind='signin' AND action='Signed in'"), "failed": failed_count(c, *a),
                "errors": one("source='nextcloud' AND level>=3"), "warnings": one("source='nextcloud' AND level=2"),
                "requests": one("source='web'"), "entries": one("source='nextcloud'"),
                "problems": top("COALESCE(target, action)", "source='nextcloud' AND level>=2"),
                "users": top("user", "kind='file'"),
                "failed_ips": top("ip", f"kind='signin' AND source='{src}' AND action IN ('Failed sign-in','Failed two-factor')")}
