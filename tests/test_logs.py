import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone

from werkzeug.serving import make_server

from test_monitor import AUTH, H, base, open_alerts, poll, srv  # noqa: F401 (fixtures)
from app import db, logs, report, web

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT = os.path.join(ROOT, "agent", "nextmonitoring_agent.py")
c = web.app.test_client()
PV = 'Preview accessed: (id: "%s", width: "256", height: "256" crop: "1", mode: "fill", path: "/a/files/P/x.jpg")'


def line(msg, user="--", ip="203.0.113.9", level=1, ago=60, **kw):
    t = datetime.fromtimestamp(time.time() - ago, timezone.utc).isoformat(timespec="seconds")
    return {"reqId": "x", "level": level, "time": t, "remoteAddr": ip, "user": user, "app": "admin_audit", "method": "GET",
            "url": "/remote.php/dav?token=SECRET", "message": msg, "userAgent": "UA", "version": "35", **kw}


def row(msg, source="audit", **kw):
    return logs.parse(source, line(msg, **kw))


def test_parse_audit():
    r = row('File with id "12" accessed: "/andy/files/Photos/a "b".jpg"', user="andy")
    assert (r["kind"], r["action"], r["target"], r["user"]) == ("file", "Opened", 'Photos/a "b".jpg', "andy")
    assert row('File renamed with id "1" from "/a/files/x" to "/a/files/y"')["target"] == "x to y"
    r = row('Login failed: "bob"')
    assert (r["kind"], r["action"], r["user"], r["target"]) == ("signin", "Failed sign-in", "bob", None)
    r = row("Login failed: 'bob' (Remote IP: '1.2.3.4')", source="nextcloud", ip="")
    assert (r["user"], r["ip"]) == ("bob", "1.2.3.4")
    assert row("Logout occurred", user="andy")["user"] == "andy"
    r = row('The file "/andy/files/a.pdf" with ID "5" has been shared via link with permissions "17" (Share ID: 9)')
    assert (r["kind"], r["action"], r["target"]) == ("share", "Shared", "a.pdf (via link)")
    r = row('The folder "Docs" with ID "5" has been unshared from the user "eve" (Share ID: 9)')
    assert (r["action"], r["target"]) == ("Unshared", "Docs (from the user eve)")
    assert "tok123" not in str(row('The shared file with the token "tok123" by "andy" has been accessed.')["target"])
    assert row('App "x" enabled')["kind"] == "admin"
    assert logs.parse("audit", {"message": "x"}) is None and logs.parse("audit", "junk") is None


def test_parse_web():
    r = logs.parse("web", '10.0.0.5 - andy [23/Dec/2026:10:00:00 -0600] "PROPFIND /remote.php/dav HTTP/1.1" 207 512 "-" "Mozilla/5.0"')
    assert (r["action"], r["target"], r["user"], r["detail"], r["agent"]) == ("PROPFIND", "/remote.php/dav", "andy", "HTTP 207, 512 bytes", "Mozilla/5.0")
    assert logs.parse("web", "nonsense") is None


def key(sid):
    return c.post(f"/api/servers/{sid}/log-key", headers=H, auth=AUTH).json["key"]


def send(k, entries):
    return c.post("/api/ingest", json={"entries": entries, "files": {"/a": True}}, headers={"Authorization": f"Bearer {k}"})


def test_ingest_query_alert(srv):
    k = key(srv)
    assert send("wrong", []).status_code == 401 and c.post("/api/ingest", json={}).status_code == 401
    batch = [{"kind": "audit", "pos": f"1:{i}", "entry": line(f'Login failed: "root"')} for i in range(12)]
    # the main log reports the same failures; they must not be counted twice
    batch += [{"kind": "nextcloud", "pos": f"2:{i}", "entry": line("Login failed: 'root' (Remote IP: '203.0.113.9')", level=2)} for i in range(12)]
    assert send(k, [{"kind": "audit", "pos": "9:9", "entry": "x" * 2_000_000}]).json == {"stored": 0}  # large batches fit
    batch += [{"kind": "audit", "pos": "3:1", "entry": line('File with id "1" accessed: "/andy/files/50%_off.txt"', user="andy")}]
    assert send(k, batch).status_code == 200 and send(k, batch).status_code == 200  # a retry adds nothing
    r = c.get(f"/api/servers/{srv}/logs?hours=1", auth=AUTH).json
    assert len(r["entries"]) == 25 and r["overview"]["failed"] == 12 and sum(r["histogram"]["counts"]) == 25
    assert r["overview"]["failed_ips"] == [{"name": "203.0.113.9", "n": 12, "place": "Local network"}] and r["overview"]["users"] == [{"name": "andy", "n": 1}]
    q = lambda s: len(c.get(f"/api/servers/{srv}/logs?hours=1&{s}", auth=AUTH).json["entries"])
    assert q("q=50%25_") == 1 and q("q=5__off") == 0 and q("kind=file") == 1 and q("failed=1") == 24
    poll(srv)
    assert "failed_logins" in open_alerts()
    assert "Failed sign-ins" in web.app.test_client().get(f"/reports/{report.create(time.time() - 3600, time.time(), 'manual')[0]}", auth=AUTH).text
    new = key(srv)
    assert send(k, []).status_code == 401 and send(new, []).status_code == 200
    assert new not in open(db.PATH, "rb").read().decode("latin-1")


def test_paging_and_csv(srv):
    k = key(srv)
    send(k, [{"kind": "audit", "pos": f"1:{i}", "entry": line(f'=cmd{i}', ago=60)} for i in range(150)])
    a = c.get(f"/api/servers/{srv}/logs?hours=1", auth=AUTH).json
    last = a["entries"][-1]
    b = c.get(f"/api/servers/{srv}/logs?hours=1&before={last['ts']}:{last['id']}", auth=AUTH).json
    assert a["more"] and not b["more"] and len({e["id"] for e in a["entries"] + b["entries"]}) == 150
    assert "'=cmd1" in c.get(f"/api/servers/{srv}/logs.csv?hours=1", auth=AUTH).text


def test_agent_end_to_end(srv, tmp_path):
    s = make_server("127.0.0.1", 0, web.app, threaded=True)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    log, cfg = tmp_path / "audit.log", tmp_path / "c.json"
    cfg.write_text(json.dumps({"url": f"http://127.0.0.1:{s.port}", "key": key(srv), "files": [["audit", str(log)], ["web", str(tmp_path / "none")]]}))
    env = {**os.environ, "NM_CONFIG": str(cfg), "STATE_DIRECTORY": str(tmp_path)}
    run = lambda: subprocess.run([sys.executable, AGENT, "--once"], env=env, timeout=30, capture_output=True, text=True)

    def total():
        with db.connect() as d:
            return d.execute("SELECT COUNT(*) FROM logs").fetchone()[0]

    add = lambda *m: log.open("a").write("".join(json.dumps(line(x)) + "\n" for x in m))
    add('Login successful: "a"', 'Cache entry inserted', *([PV % 1] * 5), *(f'File with id "{i}" created: "/a/files/{i}"' for i in range(1200)))
    assert run().returncode == 0 and total() == 1202  # five previews of one picture count once
    log.open("a").write('{"partial": ')
    assert run().returncode == 0 and total() == 1202
    log.write_text(log.read_text().replace('{"partial": ', ""))
    # rotated while the agent was stopped: the end of the old file must still arrive
    add('Login successful: "late"')
    log.rename(tmp_path / "audit.log.1")
    add('Login successful: "new"')
    assert run().returncode == 0 and run().returncode == 0
    assert total() == 1204
    with db.connect() as d:
        assert not d.execute("SELECT 1 FROM logs WHERE detail LIKE '%SECRET%'").fetchone()  # query strings stay on the server
    cfg.write_text(cfg.read_text().replace('"key": "', '"key": "bad'))
    add('Login successful: "x"')
    assert run().returncode == 1 and total() == 1204
    s.shutdown()


def test_upgrade_from_first_release(srv):
    with db.connect() as d:
        d.execute("DROP TABLE logs")
        for col in ("log_key", "agent_seen", "agent_files"):
            d.execute(f"ALTER TABLE servers DROP COLUMN {col}")
    db.init()
    assert db.server(srv)["log_key"] is None and key(srv)


def test_removing_logs(srv):
    send(key(srv), [{"kind": "audit", "pos": "1:1", "entry": line("Logout occurred")}])
    assert c.delete(f"/api/servers/{srv}/log-key", headers=H, auth=AUTH).status_code == 200
    with db.connect() as d:
        assert d.execute("SELECT COUNT(*) FROM logs").fetchone()[0] == 0


def test_previews_and_devices(srv):
    d = logs.device
    assert d("Mozilla/5.0 (Macintosh) mirall/4.0.1 (Nextcloud, macos)") == "Nextcloud desktop on macOS"
    assert d("Mozilla/5.0 (iPhone) Nextcloud-iOS/7.1") == "Nextcloud for iOS" and d("Mozilla/5.0 (Android) Nextcloud-android/3.30") == "Nextcloud for Android"
    assert d("Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537 Chrome/143.0 Safari/537 Edg/143.0") == "Edge on Windows"
    assert d("rclone/v1.70") == "rclone" and d(None) is None
    send(key(srv), [{"kind": "audit", "pos": "1:1", "entry": line(PV % 1, user="a")}, {"kind": "audit", "pos": "1:2", "entry": line("Logout occurred", user="a")}])
    get = lambda q: c.get(f"/api/servers/{srv}/logs?hours=1&tab=activity{q}", auth=AUTH).json
    assert len(get("")["entries"]) == 1 and get("&kind=preview")["entries"][0]["target"] == "P/x.jpg"
    assert get("")["addresses"][0]["previews"] == 1 and len(get("&kind=anyfile&ip=203.0.113.9")["entries"]) == 1
