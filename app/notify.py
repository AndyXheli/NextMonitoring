import html
import json
import re
import smtplib
import ssl
import time
from email.message import EmailMessage

import requests

from . import db

LEVELS = ["info", "warning", "critical"]


def channels(st):
    out = []
    if st["webhook_url"]:
        out.append("webhook")
    if st["smtp_host"] and st["smtp_from"] and st["smtp_to"]:
        out.append("email")
    return out


def wanted(severity, st):
    return LEVELS.index(severity) >= LEVELS.index(st["notify_level"])


def queue(subject, body, report_id=None, only=None):
    now = time.time()
    with db.connect() as c:
        for ch in channels(db.settings()):
            if only in (None, ch):
                c.execute("INSERT INTO outbox(channel,subject,body,report_id,next_try) VALUES(?,?,?,?,?)",
                          (ch, subject, body, report_id, now))


def send(channel, st, subject, body, report=None):
    if channel == "webhook":
        webhook(st, subject, body)
    else:
        email(st, subject, body, report)


def webhook(st, subject, body):
    url, kind, text = st["webhook_url"], st["webhook_type"], f"{subject}\n{body}"
    if kind == "ntfy":
        r = requests.post(url, data=body.encode(), headers={"Title": subject.encode()}, timeout=20)
    else:
        payload = {
            "discord": {"content": text[:1900], "allowed_mentions": {"parse": []}},
            "slack": {"text": text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")},
            "teams": {"type": "message", "attachments": [{
                "contentType": "application/vnd.microsoft.card.adaptive",
                "content": {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard",
                            "version": "1.4", "body": [
                                {"type": "TextBlock", "text": subject, "weight": "Bolder", "wrap": True},
                                {"type": "TextBlock", "text": body, "wrap": True}]}}]},
            "json": {"title": subject, "message": body, "time": int(time.time())},
        }[kind]
        r = requests.post(url, json=payload, timeout=20)
    if r.status_code >= 300:
        raise RuntimeError(f"Webhook answered HTTP {r.status_code}")


def email(st, subject, body, report=None):
    m = EmailMessage()
    m["Subject"] = re.sub(r"[\r\n]+", " ", subject)
    m["From"], m["To"] = st["smtp_from"], st["smtp_to"]
    m.set_content(body)
    if report:
        m.add_alternative(f"<pre style='font:14px/1.5 sans-serif;white-space:pre-wrap'>{html.escape(body)}</pre>", subtype="html")
        m.add_attachment(report["html"].encode(), maintype="text", subtype="html", filename=filename(report))
    ctx = ssl.create_default_context()
    if st["smtp_security"] == "ssl":
        s = smtplib.SMTP_SSL(st["smtp_host"], st["smtp_port"], timeout=30, context=ctx)
    else:
        s = smtplib.SMTP(st["smtp_host"], st["smtp_port"], timeout=30)
    with s:
        if st["smtp_security"] == "starttls":
            s.starttls(context=ctx)
        if st["smtp_user"]:
            s.login(st["smtp_user"], st["smtp_password"] or "")
        s.send_message(m)


def filename(report):
    return re.sub(r"[^A-Za-z0-9]+", "-", report["title"]).strip("-").lower() + ".html"


def drain():
    """Send what is due. Failures retry with growing delays, then stay listed as failed."""
    with db.connect() as c:
        due = [dict(r) for r in c.execute("SELECT * FROM outbox WHERE tries<6 AND next_try<=? ORDER BY id LIMIT 20", (time.time(),))]
    st = db.settings() if due else None
    for m in due:
        report = None
        if m["report_id"]:
            with db.connect() as c:
                report = c.execute("SELECT * FROM reports WHERE id=?", (m["report_id"],)).fetchone()
        try:
            send(m["channel"], st, m["subject"], m["body"], report)
        except Exception as e:
            print(f"Notification via {m['channel']} failed: {type(e).__name__}", flush=True)
            with db.connect() as c:
                c.execute("UPDATE outbox SET tries=tries+1, next_try=?, error=? WHERE id=?",
                          (time.time() + 60 * 3 ** m["tries"], describe(e), m["id"]))
        else:
            with db.connect() as c:
                c.execute("DELETE FROM outbox WHERE id=?", (m["id"],))


def describe(e):
    """Reason without the webhook URL, which is itself a secret."""
    if isinstance(e, requests.exceptions.RequestException):
        return f"Could not reach the webhook ({type(e).__name__})"
    return str(e)[:300] or type(e).__name__
