import glob
import os
import shutil
import time

import pytest

from test_logs import key, line, send
from test_monitor import AUTH, H, base, poll, srv  # noqa: F401 (fixtures)
from app import config, db, geo, notify, report, security, web

c = web.app.test_client()
PLACES = {  # stand-in for the database
    "198.51.100.1": ("US", "Chicago", "Illinois", 41.88, -87.63), "198.51.100.2": ("US", "Chicago", "Illinois", 41.88, -87.63),
    "203.0.113.5": ("RU", "Moscow", None, 55.75, 37.62), "203.0.113.6": ("AL", "Tirana", None, 41.33, 19.82)}


@pytest.fixture
def places(monkeypatch):
    def look(ip):
        if ip in PLACES:
            return dict(zip(("code", "city", "region", "lat", "lon"), PLACES[ip]))
        return {"local": True} if ip.startswith("192.168.") else None
    monkeypatch.setattr(geo, "lookup", look)
    monkeypatch.setattr(geo, "ready", lambda: True)


n = iter(range(10**6))


def feed(k, *events, source="audit"):
    send(k, [{"kind": source, "pos": f"1:{next(n)}", "entry": line(m, ip=ip, ago=ago)} for m, ip, ago in events])


def scan(sid, **kw):
    security.scan(db.server(sid), {**db.settings(), **kw})
    return [(f["rule"], f["user"]) for f in security.listing(sid)]


def test_quiet_when_normal(srv, places):
    k = key(srv)
    feed(k, *[('Login successful: "andy"', "198.51.100.1", 9000 - i) for i in range(20)], ('Login failed: "andy"', "198.51.100.1", 100),
         ('Login successful: "andy"', "198.51.100.2", 60), ('Login successful: "andy"', "192.168.1.5", 50))
    assert scan(srv) == []


def test_guessed_and_spray(srv, places, monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "queue", lambda *a, **k: sent.append(a))
    k = key(srv)
    feed(k, *[('Login failed: "andy"', "203.0.113.5", 300 - i) for i in range(5)])
    # the main log repeats each failure and must not count twice
    feed(k, *[("Login failed: 'eve' (Remote IP: 'x')", "203.0.113.6", 300 - i) for i in range(3)], source="nextcloud")
    feed(k, *[('Login failed: "eve"', "203.0.113.6", 300 - i) for i in range(3)], ('Login successful: "eve"', "203.0.113.6", 5))
    feed(k, ('Login successful: "andy"', "203.0.113.5", 10))
    assert scan(srv) == [("guessed", "andy")]
    assert len(sent) == 1 and "after many failures" in sent[0][0]
    feed(k, *[(f'Login failed: "u{i}"', "203.0.113.5", 60 - i) for i in range(4)])
    assert ("spray", "u2") in scan(srv) and len(scan(srv)) == 2  # one per address and day


def test_new_country_travel_and_review(srv, places):
    k = key(srv)
    feed(k, ('Login successful: "andy"', "198.51.100.1", 7200), ('Login successful: "andy"', "203.0.113.6", 3700))
    assert set(scan(srv)) == {("new_country", "andy"), ("travel", "andy")}
    fs = {f["rule"]: f for f in security.listing(srv)}
    assert "Tirana, AL" in fs["new_country"]["message"] and "came from US" in fs["new_country"]["message"]
    assert c.post(f"/api/findings/{fs['new_country']['id']}", json={"verdict": "mine"}, headers=H, auth=AUTH).status_code == 200
    with db.connect() as d:
        d.execute("DELETE FROM findings")
    feed(k, ('Login successful: "andy"', "203.0.113.6", 30))
    assert scan(srv) == []  # that country is trusted now
    r = c.get(f"/api/servers/{srv}/security?hours=24", auth=AUTH).json
    assert {x["code"]: x["ok"] for x in r["countries"]} == {"US": 1, "AL": 2} and all("x" in s for s in r["spots"])
    assert r["users"][0]["place"] == "Tirana, AL"


def test_expected_countries_and_two_factor(srv, places):
    k = key(srv)
    feed(k, ('Login successful: "leo"', "203.0.113.5", 60))
    feed(k, *[("Failed two factor attempt by user leo (Leo) with provider TOTP", "203.0.113.5", 50 - i) for i in range(3)])
    assert set(scan(srv, expected_countries="US, AL")) == {("country_block", "leo"), ("second_factor", "leo")}
    put = lambda v: c.put("/api/settings", json={"expected_countries": v}, headers=H, auth=AUTH)
    assert put("us al,US").status_code == 200 and db.settings()["expected_countries"] == "US, AL" and put("Albania").status_code == 400


def test_old_history_does_not_notify(srv, places, monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "queue", lambda *a, **k: sent.append(a))
    k = key(srv)
    feed(k, *[('Login failed: "a"', "203.0.113.5", 90000 - i) for i in range(6)], ('Login successful: "a"', "203.0.113.5", 89000))
    assert scan(srv) and not sent


def test_tabs_and_report(srv, places):
    poll(srv)
    k = key(srv)
    feed(k, ('Login failed: "x"', "203.0.113.5", 50), ("Logout occurred", "198.51.100.1", 40))
    feed(k, ("Login failed: 'x' (Remote IP: 'y')", "203.0.113.5", 50), ("Disk <b>broken</b>", "198.51.100.1", 45), source="nextcloud")
    get = lambda q: [e["action"] for e in c.get(f"/api/servers/{srv}/logs?hours=1&{q}", auth=AUTH).json["entries"]]
    assert get("tab=activity") == ["Signed out", "Failed sign-in"] and get("tab=logs") == ["Info", "Failed sign-in"]
    assert get("tab=logs&level=3") == []
    html = web.app.test_client().get(f"/reports/{report.create(time.time() - 3600, time.time(), 'manual')[0]}", auth=AUTH).text
    assert "RU (0 in, 1 failed)" in html and "None found" in html


def test_files_by_address(srv, places):
    k = key(srv)
    feed(k, ('Login successful: "andy"', "203.0.113.6", 60), ('Login failed: "root"', "203.0.113.5", 55))
    send(k, [{"kind": "audit", "pos": f"7:{i}", "entry": line(f'File with id "{i}" accessed: "/andy/files/{i}.txt"', user="andy", ip=ip, ago=40)}
             for i, ip in enumerate(["203.0.113.6", "203.0.113.6", "198.51.100.1"])])
    r = c.get(f"/api/servers/{srv}/logs?hours=1&tab=activity", auth=AUTH).json
    a = {x["ip"]: x for x in r["addresses"]}
    assert r["overview"]["audit"] and a["203.0.113.6"]["files"] == 2 and a["203.0.113.6"]["users"] == ["andy"] and a["203.0.113.6"]["place"] == "Tirana, AL"
    assert a["203.0.113.5"]["users"] == [] and a["203.0.113.5"]["failed"] == 1  # a name that was only tried is not a user
    f = c.get(f"/api/servers/{srv}/logs?hours=1&tab=activity&kind=file&ip=203.0.113.6", auth=AUTH).json["entries"]
    assert sorted(e["target"] for e in f) == ["0.txt", "1.txt"] and all(e["ip"] == "203.0.113.6" for e in f)


def test_activity_without_audit_log(srv, places):
    k = key(srv)
    feed(k, ("Login failed: 'x' (Remote IP: 'y')", "203.0.113.5", 50), ("Other", "198.51.100.1", 45), source="nextcloud")
    assert len(c.get(f"/api/servers/{srv}/logs?hours=1&tab=activity", auth=AUTH).json["entries"]) == 1
    assert not c.get(f"/api/servers/{srv}/logs?hours=1&tab=activity", auth=AUTH).json["overview"]["audit"]


def test_lookup_basics():
    geo.lookup.cache_clear()
    assert geo.lookup("192.168.1.4") == {"local": True} == geo.lookup("::ffff:10.0.0.1") == geo.lookup("100.64.0.9") == geo.lookup("::1")
    assert geo.lookup("junk") is None
    assert 1130 < geo.km({"lat": 41.88, "lon": -87.63}, {"lat": 40.71, "lon": -74.0}) < 1160
    assert geo.project(0, 11)[0] == 500 and geo.project(0, -169.01)[0] == pytest.approx(1000, abs=1) and geo.project(83, 0)[1] > 0


@pytest.mark.skipif(not os.environ.get("NM_NETWORK"), reason="downloads the real database")
def test_real_download():
    shutil.rmtree(geo.DIR, ignore_errors=True)
    geo._tried = 0
    geo.refresh()
    assert geo.ready() and geo.lookup("8.8.8.8")["code"] == "US" and geo.lookup("2a00:1450:4001:81b::200e")["code"]
    assert glob.glob(geo.DIR + "/*") and not os.path.exists(geo.DIR + "/tmp")
