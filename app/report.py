"""Self-contained HTML and CSV reports."""
import csv
import io
import json
import time
from datetime import datetime, timedelta
from html import escape

from . import db, geo, logs, notify
from .config import TZ, local


def size(v, digits=None):
    if v is None:
        return "–"
    sign, v = "-" if v < 0 else "", abs(v)
    for u in ("B", "KB", "MB", "GB", "TB", "PB"):
        if v < 1000 or u == "PB":
            d = digits if digits is not None else 2 if v < 10 else 1 if v < 100 else 0
            return f"{sign}{v:.0f} {u}" if u == "B" else f"{sign}{v:.{d}f} {u}"
        v /= 1000


def duration(s):
    m = int(s // 60)
    if m < 1:
        return "under a minute"
    d, h, m = m // 1440, m % 1440 // 60, m % 60
    return " ".join(f"{n} {u}" for n, u in ((d, "d"), (h, "h"), (m, "min")) if n and not (u == "min" and d))


count = lambda v: "–" if v is None else f"{v:,.0f}"
pct = lambda v: "–" if v is None else f"{v:.0f}%"
dec = lambda v: "–" if v is None else f"{v:.2f}"
ms = lambda v: "–" if v is None else f"{v:,.0f} ms"


def uptime(v):
    # never round a period with an outage up to 100%
    return "–" if v is None else "100%" if v == 100 else f"{int(v * 100) / 100:.2f}%"


def stamp(ts):
    return local(ts).strftime("%b %-d, %Y %H:%M")


def chart(title, s, key, fmt, zero=True):
    pts = [(t, v) for t, v in zip(s["t"], s[key]) if v is not None]
    if len(pts) < 2:
        return ""
    w, h, left, top, bottom = 460, 150, 58, 10, 22
    hi, lo = max(v for _, v in pts), 0 if zero else min(v for _, v in pts)
    if hi == lo:
        hi, lo = hi + 1, max(0, lo - 1)
    if not zero:
        pad = (hi - lo) * .1
        hi, lo = hi + pad, max(0, lo - pad)
    t0, t1 = s["t"][0], s["t"][-1]
    x = lambda t: left + (w - left - 8) * (t - t0) / ((t1 - t0) or 1)
    y = lambda v: top + (h - top - bottom) * (1 - (v - lo) / (hi - lo))
    path, pen = [], False
    for t, v in zip(s["t"], s[key]):
        if v is None:
            pen = False
            continue
        path.append(f"{'L' if pen else 'M'}{x(t):.1f} {y(v):.1f}")
        pen = True
    ticks = (lo, (lo + hi) / 2, hi)
    names = [fmt(v) for v in ticks]
    for d in range(2, 6):  # more decimals until the axis labels differ
        if fmt is size and len(set(names)) < 3:
            names = [size(v, d) for v in ticks]
    grid = "".join(f'<line x1="{left}" x2="{w - 8}" y1="{y(v):.1f}" y2="{y(v):.1f}" stroke="#e4e4e4"/>'
                   f'<text x="{left - 6}" y="{y(v) + 3.5:.1f}" text-anchor="end">{escape(n)}</text>'
                   for v, n in zip(ticks, names))
    f = "%H:%M" if t1 - t0 < 2 * 86400 else "%b %-d"
    ends = (f'<text x="{left}" y="{h - 5}">{local(t0).strftime(f)}</text>'
            f'<text x="{w - 8}" y="{h - 5}" text-anchor="end">{local(t1).strftime(f)}</text>')
    return (f'<figure><figcaption>{escape(title)}</figcaption><svg viewBox="0 0 {w} {h}" role="img" aria-label="{escape(title)}">'
            f'{grid}{ends}<path d="{"".join(path)}" fill="none" stroke="#257de0" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/></svg></figure>')


CSS = """*{box-sizing:border-box}body{font:14px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;color:#191919;background:#fff;max-width:980px;margin:0 auto;padding:32px 24px}
h1{font-size:26px;margin:0}h2{font-size:20px;margin:36px 0 4px;padding-top:20px;border-top:2px solid #191919}h3{font-size:15px;margin:24px 0 8px}
p{margin:4px 0}.muted{color:#666}table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
th,td{text-align:right;padding:6px 8px;border-bottom:1px solid #e4e4e4;vertical-align:top}th{font-weight:600;color:#666;font-size:13px}
th:first-child,td:first-child,.l th,.l td{text-align:left}.charts{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,400px),1fr));gap:16px}
figure{margin:0;break-inside:avoid}figcaption{font-weight:600;font-size:13px}svg{width:100%;height:auto}svg text{font-size:11px;fill:#666}
.wrap{overflow-x:auto}@media print{body{padding:0}h2{break-before:page}h2:first-of-type{break-before:auto}tr{break-inside:avoid}}"""


def server_section(srv, start, end, st):
    e = escape
    s = db.summary(srv["id"], start, end, st["raw_days"])
    head = f"<h2>{e(srv['name'])}</h2><p class='muted'>{e(srv['url'])}</p>"
    if not any(s[k] for k in db.STATES):
        return head + "<p>No data was collected in this period.</p>", None
    if not s["up"]:
        why = f" Last error: {srv['error']}." if srv["error"] else ""
        return head + f"<p><strong>No successful poll in this period.</strong>{e(why)}</p>", f"{srv['name']}: no successful poll in this period."
    info = json.loads(srv["info"] or "{}")
    d = db.series(srv["id"], start, end, st["raw_days"], st["poll_seconds"], 160)
    al = db.alerts(srv["id"], start, end, 100)
    outages = [a for a in al if a["kind"] == "offline"]
    line = f"Uptime {uptime(s['uptime'])}, {len(outages)} outage{'s' * (len(outages) != 1)}"

    def change(key, fmt):
        a, b = s[key]["first"], s[key]["last"]
        diff = None if a is None else b - a
        sgn = "–" if diff is None else "no change" if diff == 0 else ("+" if diff > 0 else "") + fmt(diff)
        return f"<td>{fmt(a)}</td><td>{fmt(b)}</td><td>{sgn}</td>"

    growth = "".join(f"<tr><td>{n}</td>{change(k, f)}</tr>" for n, k, f in (
        ("Free disk space", "free_bytes", size), ("Files", "files", count), ("Database size", "db_bytes", size),
        ("User accounts", "users", count), ("Shares", "shares", count), ("Public links", "link_shares", count),
        ("Public links without password", "open_links", count)))
    perf = "".join(f"<tr><td>{n}</td><td>{f(s[k]['avg'])}</td><td>{f(s[k]['max'])}</td></tr>" for n, k, f in (
        ("Response time", "latency", ms), ("CPU load (15 min)", "load15", dec), ("CPU load, % of cores", "load_pct", pct),
        ("Memory used", "mem_pct", pct), ("Swap used", "swap_pct", pct), ("Active users (1 hour)", "active1h", count),
        ("Active users (24 hours)", "active24h", count), ("OPcache hit rate", "opcache_hit", lambda v: f"{v:.1f}%")) if s[k]["avg"] is not None)
    events = "".join(f"<tr><td>{stamp(a['opened'])}</td><td>{e(a['severity'].capitalize())}</td><td>{e(a['message'])}</td>"
                     f"<td>{duration(a['closed'] - a['opened']) if a['closed'] else 'Still open'}</td></tr>" for a in al)
    body = f"""{head}<p><strong>{line}.</strong></p>
<h3>Change over the period</h3><div class="wrap"><table><tr><th></th><th>Start</th><th>End</th><th>Change</th></tr>{growth}</table></div>
<h3>Load and activity</h3><div class="wrap"><table><tr><th></th><th>Average</th><th>Peak</th></tr>{perf}</table></div>
<h3>Trends</h3><div class="charts">{chart("Free disk space", d, "free_bytes", size, False)}{chart("Files", d, "files", count, False)}{chart("Active users in the last hour", d, "active1h", lambda v: f"{v:.1f}" if v % 1 else f"{v:.0f}")}{chart("Memory used", d, "mem_pct", pct)}{chart("CPU load (15 min)", d, "load15", dec)}{chart("Response time", d, "latency", ms)}</div>
<h3>Alerts</h3>{f'<div class="wrap"><table class="l"><tr><th>Started</th><th>Severity</th><th>What happened</th><th>Lasted</th></tr>{events}</table></div>' if events else '<p>None in this period.</p>'}"""
    lo = logs.overview(srv["id"], start, end)
    if lo["kinds"]:
        rows = "".join(f"<tr><td>{n}</td><td>{count(v)}</td></tr>" for n, v in (
            ("Sign-ins", lo["signins"]), ("Failed sign-ins", lo["failed"]), ("File events", lo["kinds"].get("file", 0)),
            ("Sharing events", lo["kinds"].get("share", 0)), ("Errors in the Nextcloud log", lo["errors"])))
        place = lambda n: f", {e(geo.label(geo.lookup(n)))}" if geo.lookup(n) else ""
        names = lambda items: ", ".join(f"{e(i['name'])}{place(i['name'])} ({count(i['n'])})" for i in items) or "None"
        body += (f"<h3>Access</h3><table>{rows}</table><p>Most file activity: {names(lo['users'])}</p>"
                 f"<p>Failed sign-ins by address: {names(lo['failed_ips'])}</p>")
        from . import security
        odd = security.listing(srv["id"], start, end, limit=50)
        where = ", ".join(f"{e(k['code'])} ({count(k['ok'])} in, {count(k['bad'])} failed)" for k in security.origins(srv["id"], start, end)["countries"][:12])
        body += f"<p>Sign-in attempts by country: {where or 'None'}</p><h3>Suspicious sign-ins</h3>" + (
            "<div class='wrap'><table class='l'><tr><th>Time</th><th>Severity</th><th>What happened</th><th>Reviewed</th></tr>" + "".join(
                f"<tr><td>{stamp(f['ts'])}</td><td>{e(f['severity'].capitalize())}</td><td><strong>{e(f['title'])}.</strong> {e(f['message'])}</td>"
                f"<td>{ {'mine': 'Known user', 'dismissed': 'Dismissed'}.get(f['verdict'], 'Not yet')}</td></tr>" for f in odd) + "</table></div>" if odd else "<p>None found.</p>")
    end_now = end > time.time() - 2 * 86400
    if end_now:
        up = json.loads(srv["updates"] or "{}")
        left = db.days_until_full(srv["id"], st["raw_days"])
        apps = up.get("apps") or {}
        rows = [("Nextcloud", str(info.get("version") or "–") + (f" ({up['core']} available)" if up.get("core") else "")),
                ("PHP", info.get("php") or "–"), ("Database", f"{info.get('db_type') or ''} {info.get('db_version') or ''}".strip() or "–"),
                ("App updates waiting", ", ".join(f"{k} {v}" for k, v in sorted(apps.items())) or ("None" if up else "Not checked yet")),
                ("Disk projected full", f"In about {left:.0f} days, at the rate of the last 7 days" if left else "No shrinking trend")]
        body += "<h3>Status when this report was made</h3><table class='l'>" + "".join(f"<tr><th>{k}</th><td>{e(str(v))}</td></tr>" for k, v in rows) + "</table>"
    free = s["free_bytes"]
    text = f"{srv['name']}: {line}. Free disk {size(free['last'])}" + (f" (was {size(free['first'])})." if free["first"] != free["last"] else ".")
    return body, text


def create(start, end, kind, title=None, server_id=None):
    st = db.settings()
    title = title or f"Nextcloud report {local(start):%Y-%m-%d} to {local(max(start, end - 1)):%Y-%m-%d}"
    parts = [server_section(s, start, end, st) for s in db.servers() if server_id in (None, s["id"])]
    page = (f"<!doctype html><html lang='en'><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
            f"<title>{escape(title)}</title><style>{CSS}</style><h1>{escape(title)}</h1>"
            f"<p class='muted'>{stamp(start)} to {stamp(end)} ({escape(str(TZ))}). Uptime counts polls that got an answer; "
            f"maintenance mode is left out.</p>{''.join(p[0] for p in parts)}</html>")
    with db.connect() as c:
        rid = c.execute("INSERT INTO reports(title,kind,start,end,created,html) VALUES(?,?,?,?,?,?)",
                        (title, kind, start, end, time.time(), page)).lastrowid
    return rid, "\n".join(p[1] for p in parts if p[1])


def last_period(kind, now):
    """Most recent complete day, week (from Monday) or month, in local time."""
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if kind == "daily":
        return today - timedelta(days=1), today
    if kind == "weekly":
        end = today - timedelta(days=today.weekday())
        return end - timedelta(days=7), end
    end = today.replace(day=1)
    return (end - timedelta(days=1)).replace(day=1), end


def scheduled(st, now=None):
    kind = st["report_schedule"]
    if kind == "off":
        return
    now = now or datetime.now(TZ)
    a, b = last_period(kind, now)
    if now < b.replace(hour=st["report_hour"]):
        return
    start, end = a.timestamp(), b.timestamp()
    with db.connect() as c:
        if c.execute("SELECT 1 FROM reports WHERE kind=? AND start=?", (kind, start)).fetchone():
            return
        if not c.execute("SELECT 1 FROM hourly WHERE ts>=? AND ts<? LIMIT 1", (start, end)).fetchone():
            return
    rid, text = create(start, end, kind)
    if st["report_email"] == "yes":
        notify.queue(f"Nextcloud {kind} report", text + "\n\nThe full report is attached.", rid, only="email")


def to_csv(sid, start, end, st):
    span = end - start
    d = db.series(sid, start, end, st["raw_days"], st["poll_seconds"], max(1, int(span / (300 if span <= 86400 * 2 else 3600))))
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["time"] + [f"polls_{s}" for s in db.STATES] + db.METRICS)
    for i, t in enumerate(d["t"]):
        if any(d[s][i] is not None for s in db.STATES):
            w.writerow([local(t).isoformat()] + [d[s][i] for s in db.STATES] +
                       ["" if d[m][i] is None else round(d[m][i], 3) for m in db.METRICS])
    return out.getvalue()
