"""IP address -> place, from a database file kept in /data. Addresses are never sent anywhere."""
import base64
import gzip
import hashlib
import ipaddress
import math
import os
import shutil
import tarfile
import threading
import time
from datetime import datetime, timezone
from functools import lru_cache

import maxminddb
import requests

from . import config

DIR = os.path.join(config.DATA_DIR, "geo")
MAIN = "https://download.db-ip.com/free/dbip-city-lite-{}.mmdb.gz"
SPARE = "https://registry.npmjs.org/@ip-location-db/dbip-city-mmdb/latest"  # same data, updated less often
MAX_SIZE = 900_000_000
MAP_W, MAP_H = 1000, 440
_readers, _tried, _busy = [], 0, threading.Lock()
status = {"error": None}


def month(now=None, back=0):
    d = datetime.fromtimestamp(now or time.time(), timezone.utc)
    y, m = divmod(d.year * 12 + d.month - 1 - back, 12)
    return f"{y}-{m + 1:02d}"


def files():
    try:
        return sorted(f for f in os.listdir(DIR) if f.endswith(".mmdb"))
    except OSError:
        return []


def load():
    """Open what is on disk. Files are named <month>-<n>.mmdb."""
    global _readers
    fresh = []
    for f in files():
        try:
            fresh.append(maxminddb.open_database(os.path.join(DIR, f)))
        except (OSError, maxminddb.InvalidDatabaseError) as e:
            print(f"Location database {f} is unusable: {e}", flush=True)
    _readers = fresh
    lookup.cache_clear()


def ready():
    return bool(_readers)


def edition():
    return files()[0][:7] if ready() and files() else None


def stream(url, path, unpack=False):
    with requests.get(url, stream=True, timeout=(15, 60)) as r:
        if r.status_code != 200:
            raise OSError(f"HTTP {r.status_code}")
        src, done = gzip.GzipFile(fileobj=r.raw) if unpack else r.raw, 0
        with open(path, "wb") as f:
            while chunk := src.read(1 << 20):
                done += len(chunk)
                if done > MAX_SIZE:
                    raise OSError("file is larger than expected")
                f.write(chunk)


def from_main(tmp):
    try:
        stream(MAIN.format(month()), os.path.join(tmp, "0.mmdb"), unpack=True)
    except OSError:  # a new month can take a few days to appear
        stream(MAIN.format(month(back=1)), os.path.join(tmp, "0.mmdb"), unpack=True)


def from_spare(tmp):
    dist = requests.get(SPARE, timeout=30).json()["dist"]
    path = os.path.join(tmp, "pack.tgz")
    stream(dist["tarball"], path)
    h = hashlib.sha512()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    if dist["integrity"] != "sha512-" + base64.b64encode(h.digest()).decode():
        raise OSError("checksum does not match")
    with tarfile.open(path) as t:
        n = 0
        for m in t:
            if m.isfile() and m.name.endswith(".mmdb"):
                with t.extractfile(m) as src, open(os.path.join(tmp, f"{n}.mmdb"), "wb") as dst:
                    shutil.copyfileobj(src, dst)
                n += 1
    os.remove(path)


def refresh(now=None):
    """Download this month's database if it is missing. Tries at most every 6 hours."""
    global _tried
    now = now or time.time()
    if edition() == month(now) or now - _tried < 6 * 3600 or not _busy.acquire(blocking=False):
        return
    tmp = os.path.join(DIR, "tmp")
    try:
        _tried, errors = now, []
        for source in (from_main, from_spare) if not ready() else (from_main,):
            shutil.rmtree(tmp, ignore_errors=True)
            os.makedirs(tmp)
            try:
                source(tmp)
                new = sorted(f for f in os.listdir(tmp) if f.endswith(".mmdb"))
                for f in new:
                    maxminddb.open_database(os.path.join(tmp, f)).close()
                if not new:
                    raise OSError("no database in the download")
            except (OSError, EOFError, ValueError, KeyError, requests.RequestException, maxminddb.InvalidDatabaseError, tarfile.TarError) as e:
                errors.append(f"{source.__name__[5:]}: {type(e).__name__} {str(e)[:120]}")
                continue
            old = files()
            for f in new:
                os.replace(os.path.join(tmp, f), os.path.join(DIR, f"{month(now)}-{f}"))
            keep = {f"{month(now)}-{f}" for f in new}
            for f in old:
                if f not in keep:
                    os.remove(os.path.join(DIR, f))
            load()
            status["error"] = None
            print("Location database updated", flush=True)
            return
        status["error"] = "; ".join(errors)
        print(f"Could not download the location database: {status['error']}", flush=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        _busy.release()


@lru_cache(maxsize=20000)
def lookup(ip):
    """dict(code, city, region, lat, lon), dict(local=True), or None when unknown."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return None
    a = getattr(a, "ipv4_mapped", None) or a
    if a.is_private or a.is_loopback or a.is_link_local or a in ipaddress.ip_network("100.64.0.0/10" if a.version == 4 else "fc00::/7"):
        return {"local": True}
    for r in _readers:
        if a.version == 6 and r.metadata().ip_version == 4:
            continue
        try:
            d = r.get(a)
        except (ValueError, maxminddb.InvalidDatabaseError):
            continue
        if not isinstance(d, dict):
            continue
        if "country_code" in d:  # layout of the spare source
            out = dict(code=d.get("country_code"), city=d.get("city"), region=d.get("state1"), lat=d.get("latitude"), lon=d.get("longitude"))
        else:
            name = lambda x: ((x or {}).get("names") or {}).get("en")
            loc = d.get("location") or {}
            out = dict(code=(d.get("country") or {}).get("iso_code"), city=name(d.get("city")),
                       region=name((d.get("subdivisions") or [{}])[0]), lat=loc.get("latitude"), lon=loc.get("longitude"))
        if out["code"]:
            return out
    return None


def label(p):
    if not p:
        return None
    if p.get("local"):
        return "Local network"
    return ", ".join(x for x in (p["city"], p["region"] if p["code"] == "US" else None, p["code"]) if x)


def km(a, b):
    if None in (a["lat"], a["lon"], b["lat"], b["lon"]):
        return 0
    p, q = math.radians(a["lat"]), math.radians(b["lat"])
    h = math.sin((q - p) / 2) ** 2 + math.cos(p) * math.cos(q) * math.sin(math.radians(b["lon"] - a["lon"]) / 2) ** 2
    return 12742 * math.asin(min(1, math.sqrt(h)))


def shift(lon):
    """Centre the map on 11 degrees east, so its edge runs through the Bering Strait and splits no country."""
    return (lon - 11 + 180) % 360 - 180


def project(lat, lon, shifted=False):
    """Equal Earth projection onto the map drawing (tools/build_map.py uses it too)."""
    lon = lon if shifted else shift(lon)
    m = math.sqrt(3) / 2
    t = math.asin(m * math.sin(math.radians(lat)))
    a1, a2, a3, a4 = 1.340264, -0.081106, 0.000893, 0.003796
    x = math.radians(lon) * math.cos(t) / (m * (a1 + 3 * a2 * t**2 + t**6 * (7 * a3 + 9 * a4 * t**2)))
    y = t * (a1 + a2 * t**2 + t**6 * (a3 + a4 * t**2))
    k = MAP_W / 5.41326  # the world is 2 x 2.70663 wide
    return round(MAP_W / 2 + x * k, 1), round(248 - y * k, 1)
