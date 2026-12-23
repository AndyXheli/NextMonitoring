"""Settings: each one has a default, can be seeded by an env var of the same
name in upper case, and can be overridden in the web UI (UI value wins)."""
import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo

DATA_DIR = os.environ.get("DATA_DIR", "/data")
PORT = int(os.environ.get("PORT", "8080"))
try:
    TZ = ZoneInfo(os.environ.get("TZ") or "UTC")
except Exception:
    print(f"Unknown TZ {os.environ.get('TZ')!r}, using UTC", flush=True)
    TZ = ZoneInfo("UTC")


def local(ts):
    return datetime.fromtimestamp(ts, TZ)


# key, label, type, default, group, help / options
SCHEMA = [
    ("poll_seconds", "Poll interval (seconds)", "int", 60, "Collection", "Minimum 30. Nextcloud caches user, file and share counts for 5 minutes."),
    ("updates_hours", "Check for updates every (hours)", "int", 6, "Collection", "Makes Nextcloud query the app store, so keep it infrequent."),
    ("raw_days", "Keep full-detail samples (days)", "int", 30, "Collection", "After this, only hourly averages remain."),
    ("hourly_days", "Keep hourly averages (days)", "int", 730, "Collection", ""),

    ("log_days", "Keep log entries (days)", "int", 30, "Collection", "Only used when a server sends its logs."),

    ("down_after", "Offline after failed polls", "int", 2, "Alert rules", ""),
    ("disk_free_gb", "Free disk below (GB)", "num", 50, "Alert rules", "Blank turns a rule off."),
    ("disk_days", "Disk projected full within (days)", "num", 14, "Alert rules", "Based on the last 7 days of growth."),
    ("mem_pct", "Memory used above (%)", "num", 90, "Alert rules", "10-minute average."),
    ("load_pct", "CPU load above (% of cores)", "num", 100, "Alert rules", "15-minute load average. 100% means every core is busy."),
    ("maintenance_minutes", "Maintenance mode longer than (minutes)", "num", 60, "Alert rules", ""),
    ("failed_logins", "Failed sign-ins in 10 minutes above", "num", 10, "Alert rules", "Needs the log forwarder."),
    ("open_links", "Public links without password above", "num", None, "Alert rules", "Off by default."),

    ("watch_signins", "Report suspicious sign-ins", "select", "yes", "Security", ["yes", "no"]),
    ("expected_countries", "Only expect sign-ins from", "text", None, "Security", "Two-letter country codes, such as US, AL. Any other country is reported as critical. Blank: only countries new to a user are reported."),

    ("notify_level", "Send alerts from", "select", "warning", "Notifications", ["info", "warning", "critical"]),
    ("webhook_type", "Webhook format", "select", "ntfy", "Notifications", ["ntfy", "discord", "slack", "teams", "json"]),
    ("webhook_url", "Webhook URL", "secret", None, "Notifications", "For ntfy, the full topic URL."),
    ("smtp_host", "SMTP host", "text", None, "Notifications", ""),
    ("smtp_port", "SMTP port", "int", 587, "Notifications", ""),
    ("smtp_security", "SMTP security", "select", "starttls", "Notifications", ["starttls", "ssl", "none"]),
    ("smtp_user", "SMTP user", "text", None, "Notifications", ""),
    ("smtp_password", "SMTP password", "secret", None, "Notifications", ""),
    ("smtp_from", "From address", "text", None, "Notifications", ""),
    ("smtp_to", "Send to", "text", None, "Notifications", "Separate several addresses with commas."),

    ("report_schedule", "Automatic report", "select", "weekly", "Reports", ["off", "daily", "weekly", "monthly"]),
    ("report_hour", "Create at hour (0-23)", "int", 7, "Reports", "In the container's time zone."),
    ("report_email", "Email the report", "select", "yes", "Reports", ["yes", "no"]),
]
BY_KEY = {s[0]: s for s in SCHEMA}
LIMITS = {"poll_seconds": (30, 3600), "updates_hours": (1, 168), "raw_days": (9, 365),
          "hourly_days": (30, 3650), "log_days": (1, 365), "down_after": (1, 60), "smtp_port": (1, 65535),
          "report_hour": (0, 23)}


def coerce(key, value):
    """Turn a raw value into the setting's type. Raises ValueError."""
    _, label, kind, default, _, extra = BY_KEY[key]
    if value is None or (isinstance(value, str) and not value.strip()):
        return default if kind in ("int", "select") else None
    if kind in ("int", "num"):
        try:
            n = int(value) if kind == "int" else float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{label}: enter a number")
        lo, hi = LIMITS.get(key, (0, 1e9))
        if not lo <= n <= hi:
            raise ValueError(f"{label}: use a value from {lo:g} to {hi:g}")
        return n
    value = str(value).strip()
    if kind == "select" and value not in extra:
        raise ValueError(f"{label}: choose one of {', '.join(extra)}")
    if key == "expected_countries":
        codes = [c.upper() for c in re.split(r"[\s,;]+", value) if c]
        if any(not re.fullmatch("[A-Z]{2}", c) for c in codes):
            raise ValueError(f"{label}: use two-letter country codes, separated by commas")
        return ", ".join(dict.fromkeys(codes))
    if key == "webhook_url" and not value.startswith(("http://", "https://")):
        raise ValueError(f"{label}: must start with http:// or https://")
    return value


def from_env(key):
    raw = os.environ.get(key.upper())
    if raw is None:
        return BY_KEY[key][3]
    try:
        return coerce(key, raw)
    except ValueError as e:
        print(f"Ignoring {key.upper()}: {e}", flush=True)
        return BY_KEY[key][3]
