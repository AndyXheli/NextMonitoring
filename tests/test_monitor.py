import os
import sys
import tempfile
import threading
import time
from datetime import datetime

os.environ.update(DATA_DIR=tempfile.mkdtemp(), ADMIN_PASSWORD="pw", API_TOKEN="tok", TZ="America/Chicago")
sys.path[:0] = [os.path.dirname(os.path.dirname(os.path.abspath(__file__))), os.path.dirname(os.path.abspath(__file__))]
import pytest
from werkzeug.serving import make_server

import mock_nextcloud as mock
from app import config, db, monitor, nextcloud, notify, report, web

H = {"X-Monitor": "1"}
AUTH = ("admin", "pw")


@pytest.fixture(scope="session")
def base():
    s = make_server("127.0.0.1", 0, mock.app, threaded=True)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{s.port}"


@pytest.fixture
def srv(base):
    if os.path.exists(db.PATH):
        for x in ("", "-wal", "-shm"):
            if os.path.exists(db.PATH + x):
                os.remove(db.PATH + x)
    db.init()
    for d in (monitor._fails, monitor._next, monitor._forecast):
        d.clear()
    mock.mode["v"] = "up"
    r = web.app.test_client().post("/api/servers", json={"name": "Home", "url": base, "token": "test-token"}, headers=H, auth=AUTH)
    return r.json["id"]


def poll(sid):
    monitor.poll(db.server(sid))
    return db.server(sid)


def open_alerts():
    return {a["kind"] for a in db.alerts() if not a["closed"]}


def test_clean_url():
    for u in ("https://c.example.com/", "c.example.com", "https://c.example.com/index.php/apps/files",
              "https://c.example.com/ocs/v2.php/apps/serverinfo/api/v1/info?format=json"):
        assert nextcloud.clean_url(u) == "https://c.example.com"
    assert nextcloud.clean_url("https://x.org/nextcloud/") == "https://x.org/nextcloud"
    for bad in ("", "ftp://x", "https://u:p@x.org"):
        with pytest.raises(ValueError):
            nextcloud.clean_url(bad)


def test_poll_and_parse(srv):
    s = web.public(poll(srv))
    assert s["state"] == "up" and s["latest"]["users"] == 14 and s["latest"]["open_links"] == 9
    assert s["info"]["mem_total"] == 32768000 * 1024 and round(s["latest"]["mem_pct"]) == 42
    assert s["updates"]["core"] == "35.0.2.1" and len(s["updates"]["apps"]) == 2
    assert open_alerts() == {"core_update", "app_updates"}


def test_sparse_payload():
    m, info = nextcloud.parse({"nextcloud": {"system": {"version": "25", "cpuload": False, "mem_total": -1, "mem_free": -1, "freespace": None}},
                               "server": {"php": {"opcache": [], "apcu": []}, "fpm": False}}, 5)
    assert m["mem_pct"] is None and m["load1"] is None and m["free_bytes"] is None and info["version"] == "25"
    assert nextcloud.parse_updates({"nextcloud": {"system": {"version": "25", "apps": {"app_updates": []}, "update": {"available": True, "available_version": ""}}}})["core"] is None


def test_outage_opens_and_closes(srv):
    poll(srv)
    mock.mode["v"] = "down"
    poll(srv)
    assert "offline" not in open_alerts()
    poll(srv)
    assert "offline" in open_alerts()
    mock.mode["v"] = "up"
    poll(srv)
    assert "offline" not in open_alerts()
    assert db.summary(srv, 0, time.time() + 1, 30)["down"] == 0  # hourly not built yet
    db.rollup(srv)
    s = db.summary(srv, time.time() - 86400 * 40, time.time() + 1, 30)
    assert (s["up"], s["down"], s["uptime"]) == (2, 2, 50)


def test_maintenance_is_not_downtime(srv):
    poll(srv)
    mock.mode["v"] = "maintenance"
    assert poll(srv)["state"] == "maintenance"
    assert db.summary(srv, time.time() - 100, time.time() + 1, 30)["uptime"] == 100


def test_bad_token_backs_off(srv):
    with db.connect() as c:
        c.execute("UPDATE servers SET token='wrong'")
    assert poll(srv)["state"] == "auth"
    assert monitor._next[srv] - time.time() > 800 and "token" in open_alerts()


def test_redirect_is_not_followed(srv):
    mock.mode["v"] = "redirect"
    s = poll(srv)
    assert s["state"] == "down" and "Redirected" in s["error"]


def test_thresholds_and_notifications(srv, monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "send", lambda ch, st, sub, body, rep=None: sent.append((sub, body)))
    db.save_settings({"disk_free_gb": 5000, "open_links": 5, "webhook_url": "https://hook.example/x"})
    poll(srv)
    notify.drain()
    assert len(sent) == 2 and all("Home" in s[0] for s in sent)  # info-level updates stay quiet
    poll(srv)
    notify.drain()
    assert len(sent) == 2
    db.save_settings({"disk_free_gb": None})
    poll(srv)
    notify.drain()
    assert sent[-1][0] == "Home: resolved"


def test_failed_notification_is_kept(srv, monkeypatch):
    def boom(*a):
        raise RuntimeError("nope")
    monkeypatch.setattr(notify, "send", boom)
    db.save_settings({"webhook_url": "https://hook.example/x"})
    notify.queue("a", "b")
    notify.drain()
    with db.connect() as c:
        r = c.execute("SELECT * FROM outbox").fetchone()
    assert r["tries"] == 1 and r["error"] == "nope" and r["next_try"] > time.time()


def fill(sid, days, start_free=100e9, per_day=5e9):
    now = time.time()
    for i in range(days * 24):
        t = now - days * 86400 + i * 3600
        db.add_sample(sid, t, "up", {"free_bytes": start_free - per_day * i / 24, "files": 1000 + i, "latency": 50, "mem_pct": 40})
    db.rollup(sid)


def test_forecast(srv):
    fill(srv, 7)
    assert 12.5 < db.days_until_full(srv, 30) < 13.5
    with db.connect() as c:
        c.execute("DELETE FROM samples")
    fill(srv, 7, per_day=-1e9)
    assert db.days_until_full(srv, 30) is None


def test_rollup_matches_raw(srv):
    fill(srv, 6)
    now = time.time()
    a = db.summary(srv, now - 5 * 86400, now, 30)
    b = db.summary(srv, now - 5 * 86400, now, 1)  # raw too old, so hourly
    assert abs(a["free_bytes"]["avg"] - b["free_bytes"]["avg"]) < 3e8


def test_scheduled_report_once(srv):
    fill(srv, 10)
    st = db.settings()
    for _ in range(2):
        report.scheduled(st, datetime.now(config.TZ).replace(hour=23))
    with db.connect() as c:
        rows = c.execute("SELECT * FROM reports").fetchall()
    assert len(rows) == 1 and rows[0]["kind"] == "weekly" and "Uptime 100%" in rows[0]["html"]
    assert datetime.fromtimestamp(rows[0]["start"], config.TZ).weekday() == 0


def test_report_escapes_html(srv):
    with db.connect() as c:
        c.execute("UPDATE servers SET name='<script>x</script>'")
    fill(srv, 2)
    rid, _ = report.create(time.time() - 86400, time.time(), "manual")
    html = web.app.test_client().get(f"/reports/{rid}", auth=AUTH).text
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_access(srv):
    c = web.app.test_client()
    assert c.get("/healthz").status_code == 200
    assert c.get("/").status_code == 401 and c.get("/api/settings", auth=("admin", "no")).status_code == 401
    assert c.post("/api/servers", json={}, auth=AUTH).status_code == 403  # header missing
    tok = {"Authorization": "Bearer tok"}
    assert c.get("/metrics", headers=tok).status_code == 200 and c.get("/api/settings", headers=tok).status_code == 401
    poll(srv)
    assert 'nextcloud_up{server="Home"} 1' in c.get("/metrics", headers=tok).text
    assert "test-token" not in c.get("/api/status", auth=AUTH).text


def test_secrets_and_validation(srv, base):
    c = web.app.test_client()
    put = lambda v: c.put("/api/settings", json=v, headers=H, auth=AUTH)
    assert put({"smtp_password": "hunter2", "poll_seconds": "45"}).status_code == 200
    assert "hunter2" not in c.get("/api/settings", auth=AUTH).text and db.settings()["poll_seconds"] == 45
    assert put({"poll_seconds": 5}).status_code == 400 and put({"mem_pct": "nan"}).status_code == 400
    # a new address must not receive the stored token
    r = c.post(f"/api/servers/test?id={srv}", json={"url": "https://elsewhere.example"}, headers=H, auth=AUTH)
    assert r.status_code == 400 and "token again" in r.json["error"]
    assert c.get(f"/api/servers/{srv}/export.csv?hours=24", auth=AUTH).text.startswith("time,")
    assert c.delete(f"/api/servers/{srv}", headers=H, auth=AUTH).status_code == 200 and not db.servers()
