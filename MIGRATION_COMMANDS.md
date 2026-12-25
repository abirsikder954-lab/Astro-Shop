# Database Migration Commands

The migration runner applies every `migrations/*.sql` file in sorted order. Migrations are written to be idempotent with `IF NOT EXISTS` where practical.

## Apply Migrations on VPS

```bash
cd /opt/telegram-selling-bot
sudo -u bot ./venv/bin/python -m scripts.init_db
```

If using `/etc/telegram-selling-bot.env` only:

```bash
cd /opt/telegram-selling-bot
sudo cp /etc/telegram-selling-bot.env .env
sudo chown bot:bot .env
sudo chmod 600 .env
sudo -u bot ./venv/bin/python -m scripts.init_db
sudo rm .env
```

## Apply Migrations with Docker

```bash
docker compose run --rm migrate
```

`docker compose up -d --build` also runs the `migrate` service before starting the app and worker.

## Apply One SQL File Manually

```bash
psql "$DATABASE_DSN" -v ON_ERROR_STOP=1 -f migrations/001_init.sql
psql "$DATABASE_DSN" -v ON_ERROR_STOP=1 -f migrations/002_performance_indexes.sql
psql "$DATABASE_DSN" -v ON_ERROR_STOP=1 -f migrations/003_payment_methods_and_product_duration.sql
psql "$DATABASE_DSN" -v ON_ERROR_STOP=1 -f migrations/004_astro_shop_production_defaults.sql
psql "$DATABASE_DSN" -v ON_ERROR_STOP=1 -f migrations/005_payment_product_hardening.sql
```

## Verify Tables

```bash
psql "$DATABASE_DSN" -c "\dt"
psql "$DATABASE_DSN" -c "\di"
```

## Verify Critical Indexes

```bash
psql "$DATABASE_DSN" -c "SELECT indexname FROM pg_indexes WHERE tablename = 'stock_items' ORDER BY indexname;"
psql "$DATABASE_DSN" -c "SELECT indexname FROM pg_indexes WHERE tablename = 'orders' ORDER BY indexname;"
psql "$DATABASE_DSN" -c "SELECT indexname FROM pg_indexes WHERE tablename = 'topups' ORDER BY indexname;"
```

## Live Database Indexing Note

For very large tables, create new indexes concurrently during low traffic:

```sql
CREATE INDEX CONCURRENTLY IF NOT EXISTS orders_created_at_idx ON orders (created_at DESC);
```

Run concurrent indexes one statement at a time through `psql`; do not wrap them in a transaction.
