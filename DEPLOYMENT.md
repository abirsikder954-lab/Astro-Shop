# VPS Deployment Guide

This guide assumes Ubuntu 22.04/24.04, Python 3.12, PostgreSQL, Redis, Nginx, systemd, and a domain such as `bot.example.com`.

## 1. Install System Packages

```bash
sudo apt update
sudo apt install -y python3.12 python3.12-venv python3-pip postgresql postgresql-contrib redis-server nginx certbot python3-certbot-nginx
```

## 2. Create App User and Directory

```bash
sudo useradd --system --create-home --shell /bin/bash bot
sudo mkdir -p /opt/telegram-selling-bot
sudo chown -R bot:bot /opt/telegram-selling-bot
```

Upload or clone the project into `/opt/telegram-selling-bot`.

## 3. PostgreSQL

```bash
sudo -u postgres psql
```

```sql
CREATE USER selling_bot WITH PASSWORD 'strong_password';
CREATE DATABASE selling_bot OWNER selling_bot;
\q
```

Apply migrations:

```bash
cd /opt/telegram-selling-bot
sudo -u bot python3.12 -m venv venv
sudo -u bot ./venv/bin/pip install -r requirements.txt
sudo -u bot cp .env.example .env
sudo -u bot nano .env
sudo -u bot ./venv/bin/python -m scripts.init_db
```

This applies all SQL files in `migrations/` in sorted order, including base schema, performance indexes, payment methods, product duration fields, and ASTRO SHOP defaults.

## 4. Environment File

Create `/etc/telegram-selling-bot.env`:

```bash
sudo cp /opt/telegram-selling-bot/.env /etc/telegram-selling-bot.env
sudo chmod 600 /etc/telegram-selling-bot.env
sudo chown root:root /etc/telegram-selling-bot.env
```

Important values:

- `BASE_URL=https://bot.example.com`
- `WEBHOOK_SECRET` long random string
- `SECRET_KEY` long random string
- `ADMIN_PANEL_TOKEN` long random string
- `ADMIN_IDS` comma-separated Telegram numeric user IDs
- `RANGER_TOKEN` Ranger reseller API token (keep it only in the server environment/secret manager; never place it in frontend code or commit it)
- `DATABASE_DSN=postgresql://selling_bot:strong_password@127.0.0.1:5432/selling_bot`
- `REDIS_DSN=redis://127.0.0.1:6379/0`

Generate random secrets:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

## 5. Redis

Optional hardened Redis config:

```bash
sudo cp deploy/redis/redis.conf /etc/redis/redis.conf
sudo systemctl restart redis-server
sudo systemctl enable redis-server
```

## 6. systemd Services

```bash
sudo cp deploy/systemd/telegram-selling-bot.service /etc/systemd/system/
sudo cp deploy/systemd/telegram-selling-bot-worker.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable telegram-selling-bot telegram-selling-bot-worker
sudo systemctl start telegram-selling-bot telegram-selling-bot-worker
```

Check logs:

```bash
journalctl -u telegram-selling-bot -f
journalctl -u telegram-selling-bot-worker -f
```

## 7. Nginx and HTTPS

First issue the certificate with the temporary HTTP bootstrap config:

```bash
sudo mkdir -p /var/www/html
sudo sed 's/bot.example.com/YOUR_DOMAIN/g' deploy/nginx/telegram-selling-bot-http-bootstrap.conf | sudo tee /etc/nginx/sites-available/telegram-selling-bot >/dev/null
sudo ln -sf /etc/nginx/sites-available/telegram-selling-bot /etc/nginx/sites-enabled/telegram-selling-bot
sudo nginx -t
sudo systemctl reload nginx
sudo certbot certonly --webroot -w /var/www/html -d YOUR_DOMAIN
```

Then install the production HTTPS config:

```bash
sudo sed 's/bot.example.com/YOUR_DOMAIN/g' deploy/nginx/telegram-selling-bot.conf | sudo tee /etc/nginx/sites-available/telegram-selling-bot >/dev/null
sudo nginx -t
sudo systemctl reload nginx
```

## 8. Verify

```bash
curl https://bot.example.com/health
```

Open:

```text
https://bot.example.com/admin
```

Send `/start` to the bot. The app sets the Telegram webhook automatically on startup.

## 9. Scaling for 2,000-5,000 Active Users

- Start with `DB_MAX_POOL_SIZE=30`; increase only if PostgreSQL has capacity.
- Keep Redis local or on a low-latency private network.
- Keep webhook response handlers fast; heavy broadcast work already runs in `app.worker`.
- Add stock in batches through the admin panel; stock delivery is atomic.
- Monitor:
  - `journalctl`
  - Nginx access/error logs
  - PostgreSQL slow queries
  - Redis memory usage
- Recommended VPS: 2 vCPU / 4 GB RAM minimum, 4 vCPU / 8 GB RAM if broadcasts and order spikes are frequent.

## 10. Backup

Make backup scripts executable:

```bash
cd /opt/telegram-selling-bot
sudo chmod +x scripts/*.sh
```

PostgreSQL:

```bash
sudo /opt/telegram-selling-bot/scripts/backup_postgres.sh
```

Redis:

```bash
sudo /opt/telegram-selling-bot/scripts/backup_redis.sh
```

See `BACKUP_RESTORE.md` for restore commands and cron examples.

## 11. Updating

```bash
cd /opt/telegram-selling-bot
sudo -u bot git pull
sudo -u bot ./venv/bin/pip install -r requirements.txt
sudo -u bot ./venv/bin/python -m scripts.init_db
sudo systemctl restart telegram-selling-bot telegram-selling-bot-worker
```


## Ranger API (Selected Products)

Set `RANGER_TOKEN` in the server secret/environment settings, then apply migrations with `python -m scripts.init_db`. In Admin Panel → Products → Manage Product, enter a Ranger Plan ID on the product or individual variant. Leave the field blank to keep using local stock. Ranger-linked products currently use Account Balance checkout; direct payment and Telegram Stars options are hidden for those products. Checkout validates the live Ranger catalog and stock before charging, persists one idempotency key per order, and checks `allocated_quantity` before delivering keys. If the API outcome is uncertain or allocation is partial, the order remains pending for manual review; do not create a replacement order.
