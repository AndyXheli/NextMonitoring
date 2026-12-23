"""Background work: polling, alert rules, hourly roll-ups, scheduled reports."""
import json
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from . import db, geo, logs, nextcloud, notify, report, security

AUTH_BACKOFF = 900  # repeated bad tokens trip Nextcloud's brute-force protection
_locks, _fails, _forecast, _next = {}, {}, {}, {}
_guard = threading.Lock()


def lock_for(sid):
    with _guard:
        return _locks.setdefault(sid, threading.Lock())


def poke(sid):
    """Poll this server on the next tick."""
    _next.pop(sid, None)
    _fails.pop(sid, None)


def poll(srv):
    sid, st = srv["id"], db.settings()
    lock = lock_for(sid)
    if not lock.acquire(blocking=False):
        return
    try:
        now = time.time()
        _next[sid] = now + st["poll_seconds"]
        try:
            data, ms = nextcloud.fetch(srv["url"], srv["token"], bool(srv["verify_tls"]))
            metrics, info = nextcloud.parse(data, ms)
            state, error = "up", None
        except nextcloud.ApiError as e:
            metrics, info, state, error = {}, None, e.state, str(e)
        if state == "auth":
            _next[sid] = now + max(AUTH_BACKOFF, st["poll_seconds"])
        if not store(srv, now, state, error, metrics, info):
            return  # deleted or edited while the request was running
        updates = json.loads(srv["updates"] or "{}")
        if state == "up" and now - (srv["updates_at"] or 0) > st["updates_hours"] * 3600:
            updates = poll_updates(srv, st) or updates
        evaluate(srv, now, state, error, metrics, info, updates, st)
    finally:
        lock.release()


def store(srv, now, state, error, metrics, info):
    with db.connect() as c:
        same = "WHERE id=? AND url=? AND token=?"
        key = (srv["id"], srv["url"], srv["token"])
        n = c.execute(f"UPDATE servers SET state=?, error=?, last_poll=? {same}", (state, error, now, *key)).rowcount
        if n and info:
            c.execute(f"UPDATE servers SET info=?, last_ok=? {same}", (json.dumps(info), now, *key))
    if n:
        db.add_sample(srv["id"], now, state, metrics)
    return bool(n)


def poll_updates(srv, st):
    """Slower call that includes app store checks. A failure here never marks the server offline."""
    updates, at = None, time.time()
    try:
        data, _ = nextcloud.fetch(srv["url"], srv["token"], bool(srv["verify_tls"]), updates=True)
        updates = nextcloud.parse_updates(data)
    except nextcloud.ApiError as e:
        print(f"{srv['name']}: update check failed: {e}", flush=True)
        at -= st["updates_hours"] * 3600 - 1800  # try again in 30 minutes
    with db.connect() as c:
        c.execute("UPDATE servers SET updates=COALESCE(?,updates), updates_at=? WHERE id=?",
                  (json.dumps(updates) if updates else None, at, srv["id"]))
    return updates


def recent_avg(sid, metric, minutes, now):
    with db.connect() as c:
        return c.execute(f"SELECT AVG({metric}) FROM samples WHERE server_id=? AND ts>?", (sid, now - minutes * 60)).fetchone()[0]


def evaluate(srv, now, state, error, m, info, updates, st):
    sid = srv["id"]
    # rule -> (is it firing, severity, message); None leaves an open alert as it is
    rules = {}
    _fails[sid] = _fails.get(sid, 0) + 1 if state == "down" else 0
    rules["offline"] = (True if _fails[sid] >= st["down_after"] else (None if state == "down" else False),
                        "critical", f"Not reachable: {error}")
    rules["token"] = (None if state == "down" else state == "auth", "critical", error)
    if srv["log_key"]:
        lim = st["failed_logins"]
        with db.connect() as c:
            n = logs.failed_count(c, sid, now - 600, now + 300)
        rules["failed_logins"] = (lim is not None and n > lim, "warning", f"{n} failed sign-ins in 10 minutes")
    if state == "maintenance":
        with db.connect() as c:
            since = c.execute("""SELECT MIN(ts) FROM samples WHERE server_id=? AND ts>COALESCE(
                (SELECT MAX(ts) FROM samples WHERE server_id=? AND state!='maintenance'),0)""", (sid, sid)).fetchone()[0] or now
        lim = st["maintenance_minutes"]
        rules["maintenance"] = (lim is not None and now - since >= lim * 60, "warning",
                                f"In maintenance mode for more than {lim or 0:g} minutes")
    elif state == "up":
        rules["maintenance"] = (False, "", "")

    if state == "up":
        def above(kind, value, limit, sev, text):
            firing = False if limit is None else None if value is None else value > limit
            rules[kind] = (firing, sev, text(value) if value is not None else "")

        gb, lim = m.get("free_bytes"), st["disk_free_gb"]
        rules["disk"] = (False if lim is None else None if gb is None else gb < lim * 1e9, "critical",
                         f"{(gb or 0) / 1e9:.1f} GB of disk space left (limit {lim or 0:g} GB)")
        if now - _forecast.get(sid, (0, None))[0] > 3600:
            _forecast[sid] = (now, db.days_until_full(sid, st["raw_days"]))
        left, lim = _forecast[sid][1], st["disk_days"]
        rules["disk_trend"] = (lim is not None and left is not None and left < lim, "warning",
                               f"Disk projected full in about {left or 0:.0f} days at the current rate")
        above("memory", recent_avg(sid, "mem_pct", 10, now), st["mem_pct"], "warning", lambda v: f"Memory at {v:.0f}% (10-minute average)")
        above("load", m.get("load_pct"), st["load_pct"], "warning", lambda v: f"CPU load at {v:.0f}% of available cores")
        above("open_links", m.get("open_links"), st["open_links"], "warning", lambda v: f"{v:.0f} public links have no password")
        if updates:
            rules["core_update"] = (bool(updates.get("core")), "info", f"Nextcloud {updates.get('core')} is available")
            apps = updates.get("apps") or {}
            rules["app_updates"] = (bool(apps), "info", f"{len(apps)} app update{'s' * (len(apps) != 1)}: " + ", ".join(sorted(apps)))
        os_ = (info or {}).get("os")
        if os_ and os_.get("state") == "ok":
            sec = nextcloud.num(nextcloud.get(os_, "updates", "security"))
            rules["os_security"] = (None if sec is None else sec > 0, "warning", f"{sec or 0:.0f} operating system security updates pending")
            boot = os_.get("rebootRequired")
            rules["reboot"] = (boot if isinstance(boot, bool) else None, "info", "The server needs a reboot")

    for kind, (firing, sev, text) in rules.items():
        if firing is not None:
            set_alert(srv, kind, firing, sev, text, now, st)


def set_alert(srv, kind, firing, sev, text, now, st):
    with db.connect() as c:
        row = c.execute("SELECT * FROM alerts WHERE server_id=? AND kind=? AND closed IS NULL", (srv["id"], kind)).fetchone()
        if firing and row:
            c.execute("UPDATE alerts SET message=? WHERE id=?", (text, row["id"]))
            return
        if firing:
            c.execute("INSERT INTO alerts(server_id,kind,severity,message,opened) VALUES(?,?,?,?,?)", (srv["id"], kind, sev, text, now))
        elif row:
            c.execute("UPDATE alerts SET closed=? WHERE id=?", (now, row["id"]))
            sev, text = row["severity"], f"{row['message']}\nLasted {report.duration(now - row['opened'])}."
        else:
            return
    if notify.wanted(sev, st):
        notify.queue(f"{srv['name']}: {'resolved' if not firing else sev}", text)


def housekeeping(st):
    for s in db.servers():
        db.rollup(s["id"])
    db.prune(st["raw_days"], st["hourly_days"])
    logs.prune(st["log_days"])


def loop(stop):
    pool, last_house, last_scan = ThreadPoolExecutor(8), 0, 0

    def guarded(fn, *a):
        try:
            fn(*a)
        except Exception:
            traceback.print_exc()

    while not stop.is_set():
        now = time.time()

        def tick():
            nonlocal last_house, last_scan
            servers = db.servers()
            for s in servers:
                if now >= _next.get(s["id"], 0):
                    _next[s["id"]] = now + 30  # poll() sets the real time
                    pool.submit(guarded, poll, s)
            if now - last_house > 300:
                last_house = now
                st = db.settings()
                guarded(housekeeping, st)
                guarded(report.scheduled, st)
            if now - last_scan > 20 and any(s["log_key"] for s in servers):
                last_scan = now
                pool.submit(guarded, geo.refresh)  # returns at once unless a new edition is due
                st = db.settings()
                if st["watch_signins"] == "yes":
                    for s in servers:
                        guarded(security.scan, s, st)
            guarded(notify.drain)
        guarded(tick)
        stop.wait(2)


def start():
    stop = threading.Event()
    threading.Thread(target=loop, args=(stop,), daemon=True).start()
    return stop
