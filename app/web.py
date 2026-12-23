import hmac
import json
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta

from flask import Flask, Response, abort, jsonify, request, send_from_directory

from . import __version__, config, db, monitor, nextcloud, notify, report

app = Flask(__name__, static_folder="static", static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 256 * 1024
USER = os.environ.get("ADMIN_USER") or "admin"
PASSWORD = os.environ.get("ADMIN_PASSWORD") or ""
API_TOKEN = os.environ.get("API_TOKEN") or ""
TOKEN_PATHS = ("/metrics", "/api/status")


def ensure_password():
    global PASSWORD
    if PASSWORD:
        return
    path = os.path.join(config.DATA_DIR, "admin_password")
    if not os.path.exists(path):
        with os.fdopen(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600), "w") as f:
            f.write(secrets.token_urlsafe(15))
    with open(path) as f:
        PASSWORD = f.read().strip()
    print(f"ADMIN_PASSWORD is not set. Sign in as {USER} with: {PASSWORD}", flush=True)


def same(a, b):
    return hmac.compare_digest((a or "").encode(), b.encode())


@app.before_request
def guard():
    if request.path == "/healthz":
        return
    if API_TOKEN and request.path in TOKEN_PATHS:
        if same(request.headers.get("Authorization"), f"Bearer {API_TOKEN}"):
            return
    a = request.authorization
    ok = a and a.type == "basic" and same(a.username, USER) & same(a.password, PASSWORD)
    if not ok:
        if a:
            time.sleep(0.5)
        return Response("Sign in required", 401, {"WWW-Authenticate": 'Basic realm="NextMonitoring", charset="UTF-8"'})
    # Other sites can't add this header, so they can't act with the saved sign-in
    if request.method not in ("GET", "HEAD") and request.headers.get("X-Monitor") != "1":
        abort(403)


@app.after_request
def headers(r):
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "no-referrer"
    r.headers["Content-Security-Policy"] = ("default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                                            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
    if request.path.startswith("/api"):
        r.headers["Cache-Control"] = "no-store"
    return r


@app.errorhandler(ValueError)
def bad(e):
    return jsonify(error=str(e)), 400


@app.get("/")
def index():
    r = send_from_directory(app.static_folder, "index.html")
    r.headers["Cache-Control"] = "no-cache"
    return r


@app.get("/healthz")
def healthz():
    with db.connect() as c:
        c.execute("SELECT 1")
    return "ok"


def body():
    v = request.get_json(silent=True)
    if not isinstance(v, dict):
        raise ValueError("Invalid request")
    return v


def need(sid):
    return db.server(sid) or abort(404)


def period():
    """Range from ?hours=, or ?from=&to= as whole local days (both included)."""
    if request.args.get("from"):
        try:
            a = datetime.strptime(request.args["from"], "%Y-%m-%d").replace(tzinfo=config.TZ)
            b = datetime.strptime(request.args.get("to") or "", "%Y-%m-%d").replace(tzinfo=config.TZ) + timedelta(days=1)
        except ValueError:
            raise ValueError("Choose a start and end date")
        start, end = a.timestamp(), min(b.timestamp(), time.time())
        if start >= end:
            raise ValueError("The start date must be before the end date and not in the future")
        return start, end
    hours = min(max(request.args.get("hours", 24, float), 1), 24 * 3650)
    now = time.time()
    return now - hours * 3600, now


def public(s):
    latest = {}
    with db.connect() as c:
        r = c.execute("SELECT * FROM samples WHERE server_id=? AND state='up' ORDER BY ts DESC LIMIT 1", (s["id"],)).fetchone()
        if r:
            latest = {m: r[m] for m in db.METRICS}
    return {k: s[k] for k in ("id", "name", "url", "state", "error", "last_poll", "last_ok", "updates_at")} | {
        "verify_tls": bool(s["verify_tls"]), "info": json.loads(s["info"] or "{}"),
        "updates": json.loads(s["updates"] or "null"), "latest": latest}


@app.get("/api/status")
def status():
    return jsonify(version=__version__, tz=str(config.TZ), servers=[public(s) for s in db.servers()],
                   alerts=[a for a in db.alerts() if not a["closed"]])


@app.get("/api/servers/<int:sid>/history")
def history(sid):
    need(sid)
    st, (start, end) = db.settings(), period()
    s = db.summary(sid, start, end, st["raw_days"])
    return jsonify(series=db.series(sid, start, end, st["raw_days"], st["poll_seconds"]),
                   uptime=s["uptime"], days_left=db.days_until_full(sid, st["raw_days"]))


@app.get("/api/servers/<int:sid>/export.csv")
def export(sid):
    s, (start, end) = need(sid), period()
    name = re.sub(r"[^A-Za-z0-9]+", "-", s["name"]).strip("-").lower() or "nextcloud"
    return Response(report.to_csv(sid, start, end, db.settings()), mimetype="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{name}-{config.local(start):%Y%m%d}-{config.local(end):%Y%m%d}.csv"'})


def server_input(old=None):
    b = body()
    url = nextcloud.clean_url(b.get("url"))
    token = str(b.get("token") or "").strip()
    if not token and old:
        if url != old["url"]:
            raise ValueError("Enter the token again when you change the address")
        token = old["token"]
    if not token or not token.isascii() or not token.isprintable():
        raise ValueError("Enter the monitoring token")
    name = str(b.get("name") or "").strip()[:80] or url.split("://")[1]
    return name, url, token, int(bool(b.get("verify_tls", True)))


@app.post("/api/servers/test")
def test_server():
    sid = request.args.get("id", type=int)
    _, url, token, tls = server_input(need(sid) if sid else None)
    try:
        data, ms = nextcloud.fetch(url, token, bool(tls))
    except nextcloud.ApiError as e:
        return jsonify(error=str(e)), 400
    return jsonify(ok=True, message=f"Connected to Nextcloud {data['nextcloud']['system']['version']} in {ms:.0f} ms")


@app.post("/api/servers")
def add_server():
    v = server_input()
    try:
        with db.connect() as c:
            sid = c.execute("INSERT INTO servers(name,url,token,verify_tls) VALUES(?,?,?,?)", v).lastrowid
    except sqlite3.IntegrityError:
        raise ValueError("That server is already monitored")
    monitor.poke(sid)
    return jsonify(id=sid)


@app.put("/api/servers/<int:sid>")
def edit_server(sid):
    v = server_input(need(sid))
    try:
        with db.connect() as c:
            c.execute("UPDATE servers SET name=?,url=?,token=?,verify_tls=? WHERE id=?", (*v, sid))
    except sqlite3.IntegrityError:
        raise ValueError("That server is already monitored")
    monitor.poke(sid)
    return jsonify(ok=True)


@app.delete("/api/servers/<int:sid>")
def delete_server(sid):
    need(sid)
    with db.connect() as c:
        c.execute("DELETE FROM servers WHERE id=?", (sid,))
    return jsonify(ok=True)


@app.post("/api/servers/<int:sid>/poll")
def poll_now(sid):
    s = need(sid)
    if s["state"] != "auth":  # keep the back-off after a rejected token
        monitor.poll(s)
    return jsonify(ok=True)


@app.get("/api/alerts")
def alerts():
    with db.connect() as c:
        stuck = [dict(r) for r in c.execute("SELECT channel, subject, tries, error FROM outbox WHERE error IS NOT NULL ORDER BY id DESC LIMIT 10")]
    return jsonify(alerts=db.alerts(), undelivered=stuck)


@app.get("/api/settings")
def get_settings():
    st = db.settings()
    return jsonify([{"key": k, "label": l, "type": t, "group": g, "help": x if isinstance(x, str) else "",
                     "options": x if isinstance(x, list) else None,
                     "value": None if t == "secret" else st[k], "is_set": st[k] is not None}
                    for k, l, t, d, g, x in config.SCHEMA])


@app.put("/api/settings")
def put_settings():
    b, values = body(), {}
    for k, v in b.items():
        if k in config.BY_KEY:
            values[k] = config.coerce(k, v)
    db.save_settings(values)
    return jsonify(ok=True)


@app.post("/api/notify/test")
def notify_test():
    st = db.settings()
    chans = notify.channels(st)
    if not chans:
        raise ValueError("Save a webhook URL, or an SMTP host with From and Send to addresses, first")
    failed = []
    for ch in chans:
        try:
            notify.send(ch, st, "NextMonitoring test", "Notifications are working.")
        except Exception as e:
            failed.append(f"{ch}: {notify.describe(e)}")
    if failed:
        raise ValueError("; ".join(failed))
    return jsonify(message=f"Test sent by {' and '.join(chans)}")


@app.get("/api/reports")
def reports():
    with db.connect() as c:
        return jsonify([dict(r) for r in c.execute("SELECT id,title,kind,start,end,created FROM reports ORDER BY created DESC LIMIT 200")])


@app.post("/api/reports")
def make_report():
    start, end = period()
    sid = request.args.get("server", type=int)
    if sid:
        need(sid)
    elif not db.servers():
        raise ValueError("Add a server first")
    for s in db.servers():
        db.rollup(s["id"])
    return jsonify(id=report.create(start, end, "manual", server_id=sid)[0])


@app.get("/reports/<int:rid>")
def view_report(rid):
    with db.connect() as c:
        r = c.execute("SELECT * FROM reports WHERE id=?", (rid,)).fetchone() or abort(404)
    h = {"Content-Disposition": f'attachment; filename="{notify.filename(r)}"'} if request.args.get("download") else {}
    return Response(r["html"], mimetype="text/html", headers=h)


@app.delete("/api/reports/<int:rid>")
def delete_report(rid):
    with db.connect() as c:
        c.execute("DELETE FROM reports WHERE id=?", (rid,))
    return jsonify(ok=True)


@app.get("/metrics")
def metrics():
    esc = lambda v: str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    lines, items = [], [(s, public(s)) for s in db.servers()]

    def gauge(name, helptext, values):
        lines.append(f"# HELP nextcloud_{name} {helptext}\n# TYPE nextcloud_{name} gauge")
        lines.extend(f'nextcloud_{name}{{server="{esc(s["name"])}"}} {v:.10g}' for s, v in values if v is not None)

    gauge("up", "1 if the last poll got an answer", [(s, int(s["state"] == "up")) for s, _ in items if s["state"]])
    for m in db.METRICS:  # stale values are left out while a server is not answering
        gauge(m, m.replace("_", " "), [(s, p["latest"].get(m)) for s, p in items if s["state"] == "up"])
    gauge("app_updates", "app updates waiting", [(s, len(p["updates"]["apps"])) for s, p in items if p["updates"]])
    gauge("core_update", "1 if a Nextcloud update is available", [(s, int(bool(p["updates"]["core"]))) for s, p in items if p["updates"]])
    return Response("\n".join(lines) + "\n", mimetype="text/plain; version=0.0.4")


def seed_from_env():
    url, token = os.environ.get("NEXTCLOUD_URL"), os.environ.get("NEXTCLOUD_TOKEN")
    if not url or not token:
        return
    url = nextcloud.clean_url(url)
    with db.connect() as c:
        c.execute("""INSERT INTO servers(name,url,token,verify_tls) VALUES(?,?,?,?)
            ON CONFLICT(url) DO UPDATE SET token=excluded.token""",
                  (os.environ.get("NEXTCLOUD_NAME") or url.split("://")[1], url, token.strip(),
                   int(os.environ.get("NEXTCLOUD_VERIFY_TLS", "true").lower() not in ("false", "0", "no"))))
