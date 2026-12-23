#!/bin/sh
# Installs the NextMonitoring log forwarder on a Nextcloud server.
#   --url URL         NextMonitoring address
#   --key KEY         log key from Settings > Servers > Connect logs
#   --nextcloud DIR   Nextcloud folder (default /var/www/nextcloud)
#   --enable-audit    turn on Nextcloud's audit log (sign-ins, file access, sharing)
#   --web-log FILE    also send this Apache or nginx access log (combined format)
#   --insecure        accept a self-signed certificate on NextMonitoring
#   --update          fetch the latest forwarder and keep the settings (needs nothing else)
#   --uninstall       remove the forwarder
set -eu
SRC=${NM_SOURCE:-https://raw.githubusercontent.com/AndyXheli/NextMonitoring/main/agent}
BIN=/usr/local/lib/nextmonitoring/agent.py
CONF=/etc/nextmonitoring-agent.json
UNIT=/etc/systemd/system/nextmonitoring-agent.service
URL= KEY= NC=/var/www/nextcloud AUDIT= WEB= INSECURE= REMOVE= UPDATE=
die() { echo "Error: $*" >&2; exit 1; }
while [ $# -gt 0 ]; do
  case $1 in
    --url|--key|--nextcloud|--web-log) [ $# -ge 2 ] || die "$1 needs a value" ;;
  esac
  case $1 in
    --url) URL=$2; shift ;;
    --key) KEY=$2; shift ;;
    --nextcloud) NC=${2%/}; shift ;;
    --web-log) WEB=$2; shift ;;
    --enable-audit) AUDIT=1 ;;
    --insecure) INSECURE=1 ;;
    --uninstall) REMOVE=1 ;;
    --update) UPDATE=1 ;;
    *) die "unknown option $1" ;;
  esac
  shift
done
[ "$(id -u)" = 0 ] || die "run this with sudo"
if [ -n "$REMOVE" ]; then
  systemctl disable --now nextmonitoring-agent 2>/dev/null || true
  rm -rf "$UNIT" "$CONF" /usr/local/lib/nextmonitoring /var/lib/nextmonitoring-agent
  systemctl daemon-reload
  echo "Removed. Nextcloud's audit log setting was left as it is."
  exit 0
fi
fetch() {
  mkdir -p "$(dirname "$BIN")"
  if [ -f "$SRC/nextmonitoring_agent.py" ]; then cp "$SRC/nextmonitoring_agent.py" "$BIN.new"
  else curl -fsSL "$SRC/nextmonitoring_agent.py" -o "$BIN.new"; fi
  chmod 755 "$BIN.new"
  mv "$BIN.new" "$BIN"
}
if [ -n "$UPDATE" ]; then
  [ -f "$CONF" ] || die "the forwarder is not installed here. Use Connect logs in NextMonitoring"
  fetch
  systemctl restart nextmonitoring-agent
  echo "Updated."
  exit 0
fi
[ -n "$URL" ] && [ -n "$KEY" ] || die "--url and --key are required"
command -v python3 >/dev/null || die "python3 is not installed"
command -v systemctl >/dev/null || die "this installer needs systemd"
[ -f "$NC/occ" ] || die "no Nextcloud found in $NC. Use --nextcloud DIR"
[ -z "$WEB" ] || [ -f "$WEB" ] || die "$WEB does not exist"

OWNER=$(stat -c %U "$NC/config/config.php")
occ() { runuser -u "$OWNER" -- php "$NC/occ" "$@"; }
DATA=$(occ config:system:get datadirectory) || die "could not run occ as $OWNER"
MAIN=$(occ config:system:get logfile 2>/dev/null) || MAIN=
AUD=$(occ config:system:get logfile_audit 2>/dev/null) || AUD=
[ -n "$AUD" ] || AUD=$(occ config:app:get admin_audit logfile 2>/dev/null) || AUD=
MAIN=${MAIN:-$DATA/nextcloud.log}
AUD=${AUD:-$DATA/audit.log}

if [ -n "$AUDIT" ]; then
  occ app:enable admin_audit
  # Nextcloud drops audit entries at its default log level unless the app is listed here
  if ! occ config:system:get log.condition apps 2>/dev/null | grep -q admin_audit; then
    N=$(occ config:system:get log.condition apps 2>/dev/null | grep -c . || true)
    occ config:system:set log.condition apps "${N:-0}" --value=admin_audit
  fi
fi

fetch
umask 077
python3 - "$CONF" "$URL" "$KEY" "$INSECURE" "$MAIN" "$AUD" "$WEB" <<'PY'
import json, sys
conf, url, key, insecure, main, audit, web = sys.argv[1:]
files = [["nextcloud", main], ["audit", audit]] + ([["web", web]] if web else [])
json.dump({"url": url, "key": key, "insecure": bool(insecure), "files": files}, open(conf, "w"), indent=1)
PY
umask 022
cat > "$UNIT" <<UNITFILE
[Unit]
Description=NextMonitoring log forwarder
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=/usr/bin/env python3 $BIN
Restart=always
RestartSec=10
StateDirectory=nextmonitoring-agent
CapabilityBoundingSet=CAP_DAC_READ_SEARCH
NoNewPrivileges=yes
ProtectSystem=strict
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectControlGroups=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX

[Install]
WantedBy=multi-user.target
UNITFILE
systemctl daemon-reload
systemctl enable nextmonitoring-agent >/dev/null 2>&1
systemctl restart nextmonitoring-agent
sleep 4
systemctl is-active --quiet nextmonitoring-agent || die "the service did not start. See: journalctl -u nextmonitoring-agent"
if journalctl -u nextmonitoring-agent --since -10s --no-pager -o cat 2>/dev/null | grep -E 'answered HTTP|Could not send'; then
  die "installed, but it can't deliver yet. Check the address and key; it keeps retrying"
fi
echo "Done. Logs are on their way to $URL"
