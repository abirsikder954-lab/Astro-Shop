# Backup and Restore

Scripts are in `scripts/`:

- `backup_postgres.sh`
- `restore_postgres.sh`
- `backup_redis.sh`
- `restore_redis.sh`
- `backup_all.sh`

Make scripts executable on the VPS:

```bash
cd /opt/telegram-selling-bot
sudo chmod +x scripts/*.sh
```

## PostgreSQL Backup

```bash
sudo BACKUP_DIR=/var/backups/telegram-selling-bot/postgres KEEP_DAYS=14 /opt/telegram-selling-bot/scripts/backup_postgres.sh
```

Default output:

```text
/var/backups/telegram-selling-bot/postgres/selling_bot_YYYYMMDDTHHMMSSZ.dump
/var/backups/telegram-selling-bot/postgres/selling_bot_YYYYMMDDTHHMMSSZ.dump.sha256
```

## PostgreSQL Restore

Restore into the configured `DATABASE_DSN`:

```bash
/opt/telegram-selling-bot/scripts/restore_postgres.sh /var/backups/telegram-selling-bot/postgres/selling_bot_YYYYMMDDTHHMMSSZ.dump
```

Clean existing objects first:

```bash
/opt/telegram-selling-bot/scripts/restore_postgres.sh /var/backups/telegram-selling-bot/postgres/selling_bot_YYYYMMDDTHHMMSSZ.dump --clean
```

## Redis Backup

Redis contains FSM state, cache, and queued broadcast jobs. PostgreSQL is the critical durable backup, but Redis backups help preserve in-progress flows.

```bash
sudo BACKUP_DIR=/var/backups/telegram-selling-bot/redis KEEP_DAYS=7 /opt/telegram-selling-bot/scripts/backup_redis.sh
```

## Redis Restore

This stops Redis, replaces `dump.rdb`, and starts Redis again:

```bash
sudo /opt/telegram-selling-bot/scripts/restore_redis.sh /var/backups/telegram-selling-bot/redis/redis_YYYYMMDDTHHMMSSZ.rdb
```

If your Redis service name or data directory differs:

```bash
sudo REDIS_SERVICE=redis REDIS_DATA_DIR=/var/lib/redis /opt/telegram-selling-bot/scripts/restore_redis.sh /path/to/redis.rdb
```

## Backup Everything

```bash
sudo /opt/telegram-selling-bot/scripts/backup_all.sh
```

## Cron Example

Daily backup at 03:10 UTC:

```cron
10 3 * * * /opt/telegram-selling-bot/scripts/backup_all.sh >> /var/log/telegram-selling-bot-backup.log 2>&1
```

Install with:

```bash
sudo crontab -e
```

## Off-Server Copy

Copy backups to another machine:

```bash
rsync -avz /var/backups/telegram-selling-bot/ backup-user@backup.example.com:/srv/backups/telegram-selling-bot/
```

