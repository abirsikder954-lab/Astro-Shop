# Project Cleanup Report

Generated before deletion, as requested.

## Used Files

Core app:

- `app/web.py`
- `app/worker.py`
- `app/core/config.py`
- `app/core/logging.py`
- `app/core/security.py`
- `app/db/pool.py`
- `app/db/records.py`

Bot:

- `app/bot/dispatcher.py`
- `app/bot/main.py`
- `app/bot/callbacks.py`
- `app/bot/keyboards.py`
- `app/bot/messages.py`
- `app/bot/middlewares.py`
- `app/bot/states.py`
- `app/bot/handlers/start.py`
- `app/bot/handlers/account.py`
- `app/bot/handlers/products.py`
- `app/bot/handlers/deposits.py`
- `app/bot/handlers/orders.py`
- `app/bot/handlers/coupons.py`
- `app/bot/handlers/tickets.py`
- `app/bot/handlers/spin.py`

Services:

- `app/services/container.py`
- `app/services/users.py`
- `app/services/products.py`
- `app/services/payments.py`
- `app/services/deposits.py`
- `app/services/orders.py`
- `app/services/coupons.py`
- `app/services/referrals.py`
- `app/services/settings.py`
- `app/services/cache.py`
- `app/services/broadcasts.py`
- `app/services/tickets.py`
- `app/services/spin.py`

Admin panel:

- `app/admin/routes.py`
- `app/admin/templates/base.html`
- `app/admin/templates/login.html`
- `app/admin/templates/dashboard.html`
- `app/admin/templates/users.html`
- `app/admin/templates/products.html`
- `app/admin/templates/stock_items.html`
- `app/admin/templates/payments.html`
- `app/admin/templates/orders.html`
- `app/admin/templates/deposits.html`
- `app/admin/templates/coupons.html`
- `app/admin/templates/broadcast.html`
- `app/admin/templates/settings.html`
- `app/admin/templates/tickets.html`
- `app/admin/templates/spin.html`

Database and deployment:

- `migrations/001_init.sql`
- `migrations/002_performance_indexes.sql`
- `migrations/003_payment_methods_and_product_duration.sql`
- `migrations/004_astro_shop_production_defaults.sql`
- `migrations/005_payment_product_hardening.sql`
- `migrations/006_marketplace_v2.sql`
- `migrations/007_payment_currency_conversion.sql`
- `migrations/008_cleanup_performance_indexes.sql`
- `migrations/009_variant_admin_and_optional_category.sql`
- `migrations/010_support_limits_and_statuses.sql`
- `migrations/011_callback_performance_indexes.sql`
- `scripts/init_db.py`
- `scripts/*.sh`
- `Dockerfile`
- `docker-compose.yml`
- `deploy/nginx/*.conf`
- `deploy/systemd/*.service`
- `deploy/redis/redis.conf`
- `.env.example`
- Documentation files.

## Unused Files

No unused source, template, migration, deployment, or script files were confirmed by import/reference scans.

The scan found backup-related files, but they are active backup/restore scripts and documentation:

- `BACKUP_RESTORE.md`
- `scripts/backup_all.sh`
- `scripts/backup_postgres.sh`
- `scripts/backup_redis.sh`
- `scripts/restore_postgres.sh`
- `scripts/restore_redis.sh`

## Safe To Delete Files

Generated verification artifacts were safe to delete and have been removed:

- `.uv-cache`
- `__pycache__` directories
- `_backup_analysis_astro_shop`

They are also excluded from the production zip if recreated during future local checks.

## Cleanup Decision

- No active source, template, migration, Docker, deployment, admin, product, order, or payment file was removed.
- Old deposit callback dead code was removed from `app/bot/callbacks.py`.
- Deleting any currently listed active file would remove required bot handlers, admin pages, migrations, deployment assets, or operational documentation.
