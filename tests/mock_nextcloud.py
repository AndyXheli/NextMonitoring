"""Stand-in for the Nextcloud monitoring API, shaped like serverinfo on Nextcloud 35.
Run: python tests/mock_nextcloud.py   (token: test-token, port 9099)"""
import math
import os
import random
import time

from flask import Flask, jsonify, request

app = Flask(__name__)
mode = {"v": "up"}


def payload(apps=False, os_status=False):
    t = time.time()
    d = {"nextcloud": {"system": {
            "version": "35.0.1.2", "theme": "none", "enable_avatars": "yes", "enable_previews": "yes",
            "memcache.local": "\\OC\\Memcache\\APCu", "memcache.distributed": "\\OC\\Memcache\\Redis",
            "filelocking.enabled": "yes", "memcache.locking": "\\OC\\Memcache\\Redis", "debug": "no",
            "freespace": 1_842_000_000_000, "cpuload": [1.2 + math.sin(t / 900), 1.1, 0.98], "cpunum": 8,
            "mem_total": 32768000, "mem_free": 19000000, "swap_total": 8192000, "swap_free": 7900000},
        "storage": {"num_users": 14, "num_disabled_users": 1, "num_files": 712_450, "num_storages": 19, "num_storages_local": 1,
                    "num_storages_home": 14, "num_storages_other": 4, "size_appdata_storage": 48_000_000_000, "num_files_appdata": 390000},
        "shares": {"num_shares": 63, "num_shares_user": 31, "num_shares_groups": 6, "num_shares_link": 24, "num_shares_mail": 2,
                   "num_shares_room": 0, "num_shares_link_no_password": 9, "num_fed_shares_sent": 0, "num_fed_shares_received": 0, "permissions_3_1": "12"}},
        "server": {"webserver": "Apache/2.4.62 (Debian)", "php": {"version": "8.4.12", "memory_limit": 1073741824, "max_execution_time": 3600,
            "upload_max_filesize": 17179869184, "opcache": {"opcache_enabled": True, "memory_usage": {"used_memory": 88000000, "free_memory": 170000000, "wasted_memory": 400000},
            "opcache_statistics": {"opcache_hit_rate": 99.63}}, "apcu": {"cache": {"num_hits": 10, "num_misses": 1}, "sma": {"num_seg": 1, "seg_size": 134217600, "avail_mem": 98000000}},
            "extensions": ["apcu"]}, "fpm": {"active-processes": 2, "total-processes": 12, "max-children-reached": 0},
            "database": {"type": "mysql", "version": "11.4.8", "size": 1_960_000_000}},
        "activeUsers": {"last5minutes": random.randint(1, 4), "last1hour": 6, "last24hours": 11, "last7days": 13, "last1month": 14}}
    if apps:
        d["nextcloud"]["system"]["apps"] = {"num_installed": 71, "num_updates_available": 2, "app_updates": {"memories": "8.1.0", "calendar": "7.2.1"}}
        d["nextcloud"]["system"]["update"] = {"lastupdatedat": int(t), "available": True, "available_version": "35.0.2.1"}
    return d


@app.get("/ocs/v2.php/apps/serverinfo/api/v1/info")
def info():
    if mode["v"] == "maintenance":
        return "maintenance", 503, {"x-nextcloud-maintenance-mode": "1"}
    if mode["v"] == "down":
        return "bad gateway", 502
    if mode["v"] == "redirect":
        return "", 302, {"Location": "http://127.0.0.1:1/stolen"}
    if request.headers.get("NC-Token") != "test-token":
        return jsonify(ocs={"data": {"message": "Unauthorized"}}), 401
    return jsonify(ocs={"meta": {"status": "ok", "statuscode": 200}, "data": payload(request.args.get("skipApps") == "false")})


@app.post("/mode/<v>")
def set_mode(v):
    mode["v"] = v
    return v


if __name__ == "__main__":
    app.run(port=int(os.environ.get("MOCK_PORT", 9099)))
