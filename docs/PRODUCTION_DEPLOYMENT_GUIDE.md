# Production Deployment Guide: SumanAI Academy

This guide assumes one Linux server (for example Ubuntu 24.04) with nginx in front of Gunicorn. These steps have **not** been executed against a real server as part of the audit; they are the documented procedure.

## 1. Requirements

- Python 3.11 or later, and git.
- nginx, with a TLS certificate (e.g. Let's Encrypt).
- 1 vCPU and 1 GB RAM are enough for a single-instructor academy; disk depends on uploaded videos.
- Outbound HTTPS (Stripe, PayPal, Zoom, Mailchimp) and SMTP to your mail provider.

## 2. Install

```bash
sudo adduser --system --group --home /srv/sumanai sumanai
sudo -u sumanai git clone <your-repo-url> /srv/sumanai/app
cd /srv/sumanai/app
sudo -u sumanai python3 -m venv .venv
sudo -u sumanai .venv/bin/pip install -r requirements.txt
```

## 3. Configure

```bash
sudo -u sumanai cp .env.example .env
sudo chmod 600 .env
```

Required settings for production:

| Variable | Value |
|---|---|
| `APP_ENV` | `production`. The app refuses to start with a weak `SECRET_KEY` or with `SESSION_COOKIE_SECURE` off. |
| `SECRET_KEY` | 32+ random characters: `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `SESSION_COOKIE_SECURE` | `true` (also turns on HSTS) |
| `SITE_URL` | `https://your-domain` |
| `TRUST_PROXY_HOPS` | `1` when behind nginx, so rate limits and login records see real client IPs |
| `PAYMENT_GATEWAY` | `stripe`, `paypal` or `stripe,paypal`, plus their keys (`STRIPE_SECRET_KEY` and `STRIPE_WEBHOOK_SECRET`; `PAYPAL_CLIENT_ID` and `PAYPAL_CLIENT_SECRET`). With `APP_ENV=production` the app refuses to start with `test`, with an unknown name, or with missing keys. |
| `MAIL_*` | Your SMTP relay. Without it, emails stay in the admin Email log. |

The optional settings (Zoom, Mailchimp, CRM webhook, limits) are documented in `.env.example`. **Never commit `.env`.**

## 4. Database

```bash
sudo -u sumanai .venv/bin/flask --app sumanai init-db         # applies all migrations; safe to re-run
sudo -u sumanai .venv/bin/flask --app sumanai create-admin    # first super admin
```

The database lives at `instance/sumanai.sqlite3` (or `DATABASE_PATH`). Keep it on local disk, not on a network share, and readable only by the service user:

```bash
sudo chmod 700 /srv/sumanai/app/instance
```

## 5. Run

Create `/etc/systemd/system/sumanai.service`:

```ini
[Unit]
Description=SumanAI Academy
After=network.target

[Service]
User=sumanai
WorkingDirectory=/srv/sumanai/app
EnvironmentFile=/srv/sumanai/app/.env
ExecStart=/srv/sumanai/app/.venv/bin/gunicorn -w 3 -b 127.0.0.1:8000 --access-logfile - "sumanai:create_app()"
Restart=always

[Install]
WantedBy=multi-user.target
```

nginx (inside the `server { listen 443 ssl; … }` block):

```nginx
client_max_body_size 500m;              # match VIDEO_MAX_MB / MAX_UPLOAD_MB
location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-Host $host;
}
```

Background jobs (reminders, email delivery, syncs, housekeeping) run every 5 minutes, using the `sumanai` user's crontab:

```cron
*/5 * * * * cd /srv/sumanai/app && .venv/bin/flask --app sumanai run-jobs >> instance/jobs.log 2>&1
```

## 6. Deploying an update

```bash
cd /srv/sumanai/app
sudo -u sumanai .venv/bin/flask --app sumanai backup-db          # 1. backup first
sudo -u sumanai git pull                                         # 2. code
sudo -u sumanai .venv/bin/pip install -r requirements.txt        # 3. dependencies
sudo -u sumanai .venv/bin/flask --app sumanai init-db            # 4. migrations
sudo systemctl restart sumanai                                   # 5. restart
curl -fsS https://your-domain/healthz                            # 6. check
```

> **First deploy of this release:** everyone is signed out once, because sessions now carry a credential fingerprint. Migration `0007_hardening` only adds tables and indexes.

## 7. Backup and recovery

- **Database backup:** `flask backup-db [path]` makes a consistent copy while the site is running (SQLite online backup) and checks its integrity. The default location is `instance/backups/`.
- **Schedule:** daily via cron, and keep backups off the server (object storage, for example):
  ```cron
  30 2 * * * cd /srv/sumanai/app && .venv/bin/flask --app sumanai backup-db && find instance/backups -mtime +30 -delete
  ```
- **Uploads:** back up `instance/uploads/` as well (e.g. `rsync` or `restic`).
- **Restore:**
  1. `systemctl stop sumanai`.
  2. Copy the backup over `instance/sumanai.sqlite3`, removing any `-wal`/`-shm` files.
  3. `flask init-db`, then `systemctl start sumanai`.
  4. Check `/healthz`.
- **Test a restore** on a spare machine at least once.

## 8. Health checks and monitoring

| What | How |
|---|---|
| Uptime | `GET /healthz` returns `200 {"status": "ok"}`, or `503` if the database is unreachable or migrations are pending |
| Application errors | Logged to stdout/journald with a reference id (`journalctl -u sumanai`). Visitors see the same reference, so a report can be matched to the log. Ship the logs to your log service. |
| Security events | Failed logins are in the `login_events` table and on each student's admin page. Rate-limit hits and denied admin access are logged as warnings by `sumanai.security`. |
| Staff actions | **System → Audit log** in the admin area |
| Email | **Marketing → Email log** shows queued, failed and retried mail |
| Jobs | `instance/jobs.log`; each `run-jobs` run logs a summary line |

Set `LOG_LEVEL=WARNING` to quieten the logs.

## 9. Rollback

1. `git checkout <previous tag or commit>`, then `pip install -r requirements.txt`.
2. Migrations are additive and older code ignores the extra tables, so a database rollback is normally **not** needed. If it is, restore the backup taken in step 6.1 (see section 7).
3. `systemctl restart sumanai` and check `/healthz`.

## 10. Before go-live checklist

- [ ] `APP_ENV=production`, a strong `SECRET_KEY`, `SESSION_COOKIE_SECURE=true`, HTTPS working.
- [ ] Stripe and PayPal tested end to end with sandbox keys, then live keys set.
- [ ] The Stripe webhook points to `/webhooks/stripe`, with these events:
  - `checkout.session.completed`
  - `checkout.session.async_payment_succeeded`
  - `invoice.paid`
  - `customer.subscription.deleted`
- [ ] Test reconciliation: close the browser on PayPal's page after approving, and confirm the next `run-jobs` settles the order.
- [ ] SMTP tested (send a password reset to yourself).
- [ ] Zoom tested by creating a meeting from a cohort.
- [ ] Cron jobs installed (`run-jobs` and `backup-db`), and one restore tested.
- [ ] `/healthz` added to your uptime monitor.
- [ ] Privacy policy lists the integrations you enabled (CRM webhook, Mailchimp, Google Analytics).

## 11. Scaling notes

SQLite handles many readers and one writer at a time (with a 5-second busy timeout). That fits hundreds of concurrent students. If write contention appears (`database is locked` in the logs), or you need several servers, move to PostgreSQL. `db.py` is the only module that opens connections, but the SQL uses SQLite syntax in places and would need review.
