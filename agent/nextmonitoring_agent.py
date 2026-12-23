#!/usr/bin/env python3
"""NextMonitoring log forwarder. Runs on the Nextcloud server, reads its log files
(read-only) and sends new entries to NextMonitoring. Needs only Python 3.7+."""
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.request

VERSION = 2
CONFIG = os.environ.get("NM_CONFIG", "/etc/nextmonitoring-agent.json")
STATE = os.path.join(os.environ.get("STATE_DIRECTORY", "/var/lib/nextmonitoring-agent"), "state.json")
BACKLOG = 5_000_000  # how much of an existing file to send on first start
BATCH = 500
# Internal steps that would bury everything else
NOISE = ("Cache entry ", "Login attempt:", "UserID assigned", "UserID unassigned")
PREVIEW = re.compile(r'Preview accessed: .*path: "(.*)"\)$', re.S)
seen_previews = set()
QUERY = re.compile(r'\?[^\s"]*')  # query strings can hold tokens and never leave this server


def trim(kind, line):
    """Reduce a raw line to what is worth sending. None drops it."""
    text = line.decode("utf-8", "replace").strip()
    if not text:
        return None
    if kind == "web":
        return QUERY.sub("", text)[:2000]
    try:
        e = json.loads(text)
    except ValueError:
        return None
    if not isinstance(e, dict):
        return None
    msg = str(e.get("message") or "")
    if kind == "audit" and msg.startswith(NOISE):
        return None
    m = PREVIEW.match(msg) if kind == "audit" else None
    if m:  # one gallery page asks for hundreds: keep each picture once per user, address and hour
        key = hash((e.get("user"), e.get("remoteAddr"), str(e.get("time"))[:13], m.group(1)))
        if key in seen_previews:
            return None
        if len(seen_previews) > 50000:
            seen_previews.clear()
        seen_previews.add(key)
    out = {k: str(e.get(k) or "")[:300] for k in ("time", "remoteAddr", "user", "app", "method", "userAgent")}
    exc = e.get("exception")
    out.update(level=e.get("level"), message=msg[:1500], url=QUERY.sub("", str(e.get("url") or ""))[:500],
               exception=str(exc.get("Exception") or "")[:200] if isinstance(exc, dict) else "")
    return out


class Tail:
    """Follows one file across rotation. Position is saved only after delivery."""

    def __init__(self, kind, path, saved):
        self.kind, self.path, self.f = kind, path, None
        self.inode, self.pos = (saved or [None, 0])[:2]
        self.first = saved is None

    def open(self):
        for path in (self.path, self.path + ".1"):  # finish a file rotated while we were stopped
            try:
                f = open(path, "rb")
            except OSError:
                continue
            st = os.fstat(f.fileno())
            if self.inode in (None, st.st_ino):
                self.f = f
                if self.inode is None and self.first:
                    self.pos = max(0, st.st_size - BACKLOG)
                    if self.pos:
                        f.seek(self.pos)
                        f.readline()  # skip the partial line
                        self.pos = f.tell()
                self.inode, self.first = st.st_ino, False
                return
            f.close()
        if os.path.exists(self.path):  # the old file is gone: start the new one from the top
            self.inode, self.pos = None, 0

    def read(self):
        if not self.f:
            self.open()
            if not self.f:
                return [], self.pos
        if os.fstat(self.f.fileno()).st_size < self.pos:
            self.pos = 0  # truncated in place
        self.f.seek(self.pos)
        out, pos = [], self.pos
        for _ in range(BATCH * 20):
            line = self.f.readline(4_000_000)
            if not line.endswith(b"\n"):
                if len(line) < 4_000_000:
                    break  # still being written
            entry = trim(self.kind, line)
            if entry is not None:
                out.append({"kind": self.kind, "pos": f"{self.inode}:{pos}", "entry": entry})
            pos += len(line)
            if len(out) >= BATCH:
                break
        if pos == self.pos:  # nothing left here; move on if the file was rotated
            try:
                rotated = os.stat(self.path).st_ino != self.inode
            except OSError:
                rotated = False
            if rotated:
                self.f.close()
                self.f, self.inode, self.pos = None, None, 0
                return self.read()
        return out, pos


def post(cfg, entries, files):
    ctx = ssl.create_default_context()
    if cfg.get("insecure"):
        ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    req = urllib.request.Request(cfg["url"].rstrip("/") + "/api/ingest", method="POST",
                                 data=json.dumps({"agent": VERSION, "files": files, "entries": entries}).encode(),
                                 headers={"Authorization": "Bearer " + cfg["key"], "Content-Type": "application/json",
                                          "User-Agent": "NextMonitoring-agent"})
    with urllib.request.urlopen(req, timeout=30, context=ctx) as r:
        r.read()


def save(tails):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump({t.path: [t.inode, t.pos] for t in tails if t.inode is not None}, f)
    os.replace(tmp, STATE)


def main():
    with open(CONFIG) as f:
        cfg = json.load(f)
    try:
        with open(STATE) as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    tails = [Tail(k, p, state.get(p)) for k, p in cfg["files"]]
    once, last_post, wait = "--once" in sys.argv, 0, 5
    while True:
        try:
            files = {t.path: os.access(t.path, os.R_OK) for t in tails}
            busy = False
            for t in tails:
                entries, pos = t.read()
                if entries:
                    post(cfg, entries, files)
                    last_post = time.time()
                if pos != t.pos:
                    t.pos, busy = pos, True
                    save(tails)
            if time.time() - last_post > 300:  # sign of life
                post(cfg, [], files)
                last_post = time.time()
            wait = 5
            if once and not busy:
                return
            if not busy:
                time.sleep(wait)
        except urllib.error.HTTPError as e:
            print(f"NextMonitoring answered HTTP {e.code}" + (": the key was rejected" if e.code == 401 else ""), flush=True)
        except (urllib.error.URLError, OSError) as e:
            print(f"Could not send: {e}", flush=True)
        else:
            continue
        if once:
            sys.exit(1)
        wait = min(wait * 2, 300)
        time.sleep(wait)


if __name__ == "__main__":
    main()
