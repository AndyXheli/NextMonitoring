"""Client for Nextcloud's External monitoring (serverinfo) API."""
import time
from urllib.parse import urlsplit

import requests

from . import __version__

API = "/ocs/v2.php/apps/serverinfo/api/v1/info"


class ApiError(Exception):
    def __init__(self, state, message):
        super().__init__(message)
        self.state = state


def clean_url(url):
    """Accept a base URL or the full monitoring URL that Nextcloud shows."""
    url = (url or "").strip()
    p = urlsplit(url if "://" in url else "https://" + url)
    if p.scheme not in ("http", "https") or not p.hostname or p.username:
        raise ValueError("Enter the Nextcloud address, such as https://cloud.example.com")
    path = p.path
    for tail in ("/ocs/", "/index.php", "/apps/", "/login"):
        if tail in path + "/":
            path = path[:(path + "/").index(tail)]
    return f"{p.scheme}://{p.netloc}{path.rstrip('/')}"


def fetch(url, token, verify=True, updates=False):
    """Return (data, latency in ms). Raises ApiError with a state and a readable reason."""
    params = {"format": "json", "skipApps": str(not updates).lower(),
              "skipUpdate": str(not updates).lower(), "skipOs": "false"}
    t = time.monotonic()
    try:
        r = requests.get(url + API, params=params, verify=verify, timeout=(10, 120 if updates else 30),
                         headers={"NC-Token": token, "OCS-APIRequest": "true", "Accept": "application/json",
                                  "User-Agent": f"NextMonitoring/{__version__}"},
                         allow_redirects=False)  # a redirect would carry the token to another host
    except requests.exceptions.SSLError:
        raise ApiError("down", "TLS certificate could not be verified")
    except requests.exceptions.Timeout:
        raise ApiError("down", "Timed out")
    except requests.exceptions.RequestException as e:
        raise ApiError("down", "Could not connect" if isinstance(e, requests.exceptions.ConnectionError)
                       else f"Request failed ({type(e).__name__})")
    ms = (time.monotonic() - t) * 1000
    if r.status_code == 503 and r.headers.get("x-nextcloud-maintenance-mode") == "1":
        raise ApiError("maintenance", "Maintenance mode is on")
    if r.status_code in (401, 403):
        raise ApiError("auth", "Token rejected. Check that it matches the serverinfo token in Nextcloud")
    if r.status_code == 429:
        raise ApiError("auth", "Nextcloud is throttling this address after failed sign-ins (HTTP 429)")
    if r.is_redirect:
        raise ApiError("down", f"Redirected to {r.headers.get('location', '?')[:200]}. Use the final address instead")
    if r.status_code == 404:
        raise ApiError("down", "Monitoring API not found. Is the Monitoring (serverinfo) app enabled?")
    if r.status_code != 200:
        raise ApiError("down", f"HTTP {r.status_code}")
    try:
        data = r.json()["ocs"]["data"]
        data["nextcloud"]["system"]["version"]
    except (ValueError, KeyError, TypeError):
        raise ApiError("down", "The answer was not from the Nextcloud monitoring API")
    return data, ms


def num(v):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return v if v >= 0 and v != float("inf") else None  # Nextcloud uses negatives for "unknown"


def get(d, *path):
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


def pct_used(total, free):
    total, free = num(total), num(free)
    return 100 * (1 - free / total) if total and free is not None else None


def parse(data, ms):
    """Return (metrics to store over time, current facts to display)."""
    sysi, store, shares = (get(data, "nextcloud", k) or {} for k in ("system", "storage", "shares"))
    srv, act = data.get("server") or {}, data.get("activeUsers") or {}
    load = sysi.get("cpuload")
    load = [num(x) for x in load[:3]] if isinstance(load, list) and len(load) >= 3 else [None] * 3
    cores = num(sysi.get("cpunum")) or None
    op, apcu, fpm = (x if isinstance(x, dict) else {} for x in
                     (get(srv, "php", "opcache"), get(srv, "php", "apcu"), srv.get("fpm")))
    opm = {k: num(get(op, "memory_usage", k)) or 0 for k in ("used_memory", "free_memory", "wasted_memory")}
    optotal = sum(opm.values())
    seg, nseg = num(get(apcu, "sma", "seg_size")), num(get(apcu, "sma", "num_seg"))
    metrics = {
        "latency": ms, "load1": load[0], "load5": load[1], "load15": load[2],
        "load_pct": 100 * load[2] / cores if cores and load[2] is not None else None,
        "mem_pct": pct_used(sysi.get("mem_total"), sysi.get("mem_free")),
        "swap_pct": pct_used(sysi.get("swap_total"), sysi.get("swap_free")),
        "free_bytes": num(sysi.get("freespace")), "db_bytes": num(get(srv, "database", "size")),
        "users": num(store.get("num_users")), "files": num(store.get("num_files")),
        "active5": num(act.get("last5minutes")), "active1h": num(act.get("last1hour")),
        "active24h": num(act.get("last24hours")),
        "shares": num(shares.get("num_shares")), "link_shares": num(shares.get("num_shares_link")),
        "open_links": num(shares.get("num_shares_link_no_password")),
        "opcache_hit": num(get(op, "opcache_statistics", "opcache_hit_rate")),
        "opcache_pct": 100 * (1 - opm["free_memory"] / optotal) if optotal else None,
        "apcu_pct": pct_used(seg * nseg if seg and nseg else None, get(apcu, "sma", "avail_mem")),
        "fpm_active": num(fpm.get("active-processes")),
    }
    kib = lambda k: (num(sysi.get(k)) or 0) * 1024 or None
    info = {
        "version": sysi.get("version"), "cores": cores,
        "mem_total": kib("mem_total"), "swap_total": kib("swap_total"),
        "webserver": srv.get("webserver"), "php": get(srv, "php", "version"),
        "php_memory_limit": num(get(srv, "php", "memory_limit")),
        "php_max_execution": num(get(srv, "php", "max_execution_time")),
        "php_upload_max": num(get(srv, "php", "upload_max_filesize")),
        "db_type": get(srv, "database", "type"), "db_version": get(srv, "database", "version"),
        "cache_local": sysi.get("memcache.local"), "cache_distributed": sysi.get("memcache.distributed"),
        "cache_locking": sysi.get("memcache.locking"), "debug": sysi.get("debug"),
        "fpm_total": num(fpm.get("total-processes")), "fpm_max_reached": num(fpm.get("max-children-reached")),
        "storage": {k: num(v) for k, v in store.items()},
        "shares": {k: num(v) for k, v in shares.items() if k.startswith("num_")},
        "active": {k: num(v) for k, v in act.items()},
        "os": srv.get("os") if isinstance(srv.get("os"), dict) else None,  # Nextcloud 36 and later
    }
    return metrics, info


def parse_updates(data):
    sysi = get(data, "nextcloud", "system") or {}
    apps = get(sysi, "apps", "app_updates")
    # "available" is true even for an empty result, so only a version counts
    core = get(sysi, "update", "available_version")
    return {"core": core if core and core != sysi.get("version") else None,
            "apps": apps if isinstance(apps, dict) else {},
            "installed": num(get(sysi, "apps", "num_installed"))}
