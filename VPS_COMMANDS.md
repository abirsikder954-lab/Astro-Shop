# VPS Deployment Commands

Replace `bot.example.com`, passwords, bot token, and admin IDs before running.

## 1. Install Packages

```bash
sudo apt update
sudo apt install -y python3.12 python3.12-venv python3-pip postgresql postgresql-contrib redis-server nginx certbot python3-certbot-nginx unzip ufw fail2ban
```

## 2. Basic Firewall

```bash
sudo ufw allow OpenSSH
sudo ufw allow 'Nginx Full'
sudo ufw --force enable
sudo ufw status
```

## 3. Create App User

```bash
sudo useradd --system --create-home --shell /bin/bash bot
sudo mkdir -p /opt/telegram-selling-bot /var/backups/telegram-selling-bot
sudo chown -R bot:bot /opt/telegram-selling-bot
sudo chmod 750 /var/backups/telegram-selling-bot
```

## 4. Upload Project

If using ZIP:

```bash
sudo unzip telegram-selling-bot-production.zip -d /opt
sudo rsync -a /opt/telegram-selling-bot-production/ /opt/telegram-selling-bot/
sudo chown -R bot:bot /opt/telegram-selling-bot
```

If using Git:

```bash
sudo -u bot git clone YOUR_REPO_URL /opt/telegram-selling-bot
```

## 5. PostgreSQL

```bash
sudo -u postgres psql
```

```sql
CREATE USER selling_bot WITH PASSWORD 'CHANGE_ME_STRONG_PASSWORD';
CREATE DATABASE selling_bot OWNER selling_bot;
\q
```

## 6. Python Environment

```bash
cd /opt/telegram-selling-bot
sudo -u bot python3.12 -m venv venv
sudo -u bot ./venv/bin/pip install --upgrade pip wheel
sudo -u bot ./venv/bin/pip install -r requirements.txt
```

## 7. Environment File

```bash
sudo cp /opt/telegram-selling-bot/.env.example /etc/telegram-selling-bot.env
sudo nano /etc/telegram-selling-bot.env
sudo chown root:root /etc/telegram-selling-bot.env
sudo chmod 600 /etc/telegram-selling-bot.env
```

Generate secrets:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

Required edits:

```text
BOT_TOKEN=...
BOT_USERNAME=...
ADMIN_IDS=...
BASE_URL=https://bot.example.com
DATABASE_DSN=postgresql://selling_bot:CHANGE_ME_STRONG_PASSWORD@127.0.0.1:5432/selling_bot
WEBHOOK_SECRET=...
SECRET_KEY=...
ADMIN_PANEL_TOKEN=...
```

## 8. Apply Database Migrations

```bash
sudo cp /etc/telegram-selling-bot.env /opt/telegram-selling-bot/.env
sudo chown bot:bot /opt/telegram-selling-bot/.env
sudo chmod 600 /opt/telegram-selling-bot/.env
cd /opt/telegram-selling-bot
sudo -u bot ./venv/bin/python -m scripts.init_db
sudo rm /opt/telegram-selling-bot/.env
```

## 9. Redis

```bash
sudo cp /opt/telegram-selling-bot/deploy/redis/redis.conf /etc/redis/redis.conf
sudo systemctl restart redis-server
sudo systemctl enable redis-server
```

## 10. systemd

```bash
sudo mkdir -p /opt/telegram-selling-bot/uploads
sudo chown -R bot:bot /opt/telegram-selling-bot/uploads
sudo cp /opt/telegram-selling-bot/deploy/systemd/telegram-selling-bot.service /etc/systemd/system/
sudo cp /opt/telegram-selling-bot/deploy/systemd/telegram-selling-bot-worker.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable telegram-selling-bot telegram-selling-bot-worker
sudo systemctl start telegram-selling-bot telegram-selling-bot-worker
```

## 11. Nginx and SSL

First issue the certificate with the temporary HTTP bootstrap config:

```bash
sudo mkdir -p /var/www/html
sudo sed 's/bot.example.com/YOUR_DOMAIN/g' /opt/telegram-selling-bot/deploy/nginx/telegram-selling-bot-http-bootstrap.conf | sudo tee /etc/nginx/sites-available/telegram-selling-bot >/dev/null
sudo ln -sf /etc/nginx/sites-available/telegram-selling-bot /etc/nginx/sites-enabled/telegram-selling-bot
sudo nginx -t
sudo systemctl reload nginx
sudo certbot certonly --webroot -w /var/www/html -d YOUR_DOMAIN
```

Then install the final production HTTPS config:

```bash
sudo sed -i 's/bot.example.com/YOUR_DOMAIN/g' /opt/telegram-selling-bot/deploy/nginx/telegram-selling-bot.conf
sudo cp /opt/telegram-selling-bot/deploy/nginx/telegram-selling-bot.conf /etc/nginx/sites-available/telegram-selling-bot
sudo ln -sf /etc/nginx/sites-available/telegram-selling-bot /etc/nginx/sites-enabled/telegram-selling-bot
sudo nginx -t
sudo systemctl reload nginx
```

## 12. Verify

```bash
curl -fsS https://YOUR_DOMAIN/health
systemctl status telegram-selling-bot --no-pager
systemctl status telegram-selling-bot-worker --no-pager
journalctl -u telegram-selling-bot -n 100 --no-pager
journalctl -u telegram-selling-bot-worker -n 100 --no-pager
```
