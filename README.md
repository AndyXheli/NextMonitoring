# NextMonitoring

Self-hosted monitoring for Nextcloud. It polls the External monitoring API (the built-in Monitoring app, `serverinfo`), keeps the history that Nextcloud itself doesn't, and turns it into a dashboard, reports and alerts.

- **Dashboard:** uptime, response time, CPU, memory, disk, database, files, active users, shares, PHP, caches and pending updates, from 24 hours to 1 year
- **Reports:** daily, weekly or monthly, plus any date range, as HTML (print to PDF) or CSV, with optional email delivery
- **Alerts:** offline, low disk, disk projected full, memory, CPU load, long maintenance mode, rejected token, open public links, updates
- **Notifications:** ntfy, Discord, Slack, Teams, generic JSON webhook, SMTP
- **Integrations:** Prometheus at `/metrics`, JSON at `/api/status`
- One container, SQLite storage, several Nextcloud servers

## 1. Create the token

On the Nextcloud server:

```bash
TOKEN=$(openssl rand -hex 32)
sudo -u www-data php /var/www/nextcloud/occ config:app:set serverinfo token --value "$TOKEN"
echo "$TOKEN"
```

This replaces any existing serverinfo token, so update other tools that use it.

## 2. Run it

```bash
git clone https://github.com/AndyXheli/NextMonitoring.git
cd NextMonitoring
cp .env.example .env    # set ADMIN_PASSWORD at least
docker compose up -d
```

Open `http://<host>:8080`, sign in as `admin`, and add your server.

**Portainer:** Stacks > Add stack > Repository, use this repository's URL, and set `ADMIN_PASSWORD` under environment variables.

The image is `ghcr.io/andyxheli/nextmonitoring:latest` (amd64 and arm64), built by GitHub Actions on every push to `main`. To update: `docker compose pull && docker compose up -d`, or redeploy in Portainer with **Re-pull image** on.

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `ADMIN_PASSWORD` | required by compose | Web UI password. With plain `docker run`, one is generated and printed in the log |
| `ADMIN_USER` | `admin` | Web UI user |
| `TZ` | `America/Chicago` in compose | Time zone for reports |
| `HOST_PORT` | `8080` | Port on the host |
| `NEXTCLOUD_URL`, `NEXTCLOUD_TOKEN`, `NEXTCLOUD_NAME` | | Adds a server at startup |
| `NEXTCLOUD_VERIFY_TLS` | `true` | Used when that server is first added |
| `API_TOKEN` | | Bearer token for `/metrics` and `/api/status` |

Everything on the Settings page can also be set by an upper-case variable of the same key in `app/config.py`, such as `POLL_SECONDS` or `SMTP_HOST`. Add it to `environment` in the compose file. Values saved in the UI win.

## Prometheus

```yaml
- job_name: nextcloud
  authorization: {credentials: YOUR_API_TOKEN}
  static_configs: [{targets: ["nextmonitoring:8080"]}]
```

## Good to know

- Put it behind HTTPS (for example Nginx Proxy Manager) if it is reachable beyond your own network. Sign-in is HTTP Basic.
- Nextcloud and SMTP credentials are stored unencrypted in the `/data` volume. Protect that volume and its backups.
- A rejected token slows polling to every 15 minutes so Nextcloud's brute-force protection doesn't block the address.
- The API reports free disk space but not total size, so disk rules use GB and days left, not percent.
- The API has totals only: no per-user storage and no file activity.
- Operating system status (security updates, reboot needed) appears with the Monitoring app of Nextcloud 36 and later.

## Development

```bash
docker build -t ghcr.io/andyxheli/nextmonitoring:latest .        # build the image locally
pip install -r requirements.txt pytest
python -m pytest tests
python tests/mock_nextcloud.py                                   # fake Nextcloud on port 9099, token: test-token
DATA_DIR=./data ADMIN_PASSWORD=dev python -m app                 # http://localhost:8080
```
