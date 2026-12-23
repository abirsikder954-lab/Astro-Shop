# PostgreSQL Indexes

Indexes are split across:

- `migrations/001_init.sql`: base schema indexes required for normal operation.
- `migrations/002_performance_indexes.sql`: additional production indexes for higher traffic and admin searches.
- `migrations/005_payment_product_hardening.sql`: product image/payment/deposit indexes used by the upgraded payment and product flows.
- `migrations/006_marketplace_v2.sql`: direct-payment orders, support tickets, and lucky spin indexes.
- `migrations/007_payment_currency_conversion.sql`: payment method currency/rate and topup payable-currency indexes.
- `migrations/011_callback_performance_indexes.sql`: callback hot-path indexes for product browsing, payments, tickets, spin, and pending-limit checks.
- `migrations/019_admin_product_variant_custom_prices.sql`: admin product/package, paginated stock, and custom-price indexes.
- `migrations/020_telegram_admin_reseller_dashboard.sql`: reseller access/price, order-source, order status, stock, and transaction-history indexes.
- `migrations/021_fix_reseller_access_dashboard_card.sql`: reseller ban-aware access and per-user reseller order/statistics indexes.
- `migrations/022_navigation_callback_indexes.sql`: active/sorted and normalized-name product indexes for fast grouped Shop navigation.
- `migrations/023_reseller_custom_prices.sql`: indexed per-reseller package price lookup, expiry filtering, and paginated admin listing.
- `migrations/024_stock_out_admin_notifications.sql`: unique per-package notification state and active stock-out administration lookup.
- `migrations/025_admin_balance_users_indexes.sql`: positive-balance ordering and first/last-name trigram search for paginated website admin users.

## Main Query Paths Covered

- Users by Telegram ID, username search, referral code, active users, and recent users.
- Product category listing, product search, active products by price/category, and stock counters.
- Stock checkout by `(product_id, status, id)` for fast `FOR UPDATE SKIP LOCKED` delivery.
- Orders by user, product, status, created date, and completed revenue statistics.
- Transactions by user, type, date, and reference entity.
- Deposits by pending status, method, transaction ID, user, and processed date.
- Direct-payment order reviews by top-up `order_id`, order status, payment source, and created date.
- Support tickets by user/status, global status queue, and ticket message chronology.
- Lucky Spin reward selection and spin logs by user, reward, and created date.
- Payment methods by active state, sort order, and unique lower-case method name.
- Payment methods by active state, payment currency, sort order, and method name.
- Topups by payment currency, status, and created date for converted-amount audit/log pages.
- Payment method active-state, currency conversion, sort-order, and admin lookup paths.
- Coupons by upper-case code, active state, expiry, and redemption history.
- Referrals by referrer, referred user, status, and creation date.
- Reviews by product visibility, rating, user, and creation date.
- Broadcast and admin logs by status, target, action, and creation date.
- Reseller access by `(user_id, is_active)` and reseller prices by `(product_id, is_active)`.
- Reseller/normal order reporting by `(order_source, created_at)`.

## Admin Product Management

Migration `019_admin_product_variant_custom_prices.sql` adds indexes for custom-price lookup, product package sorting, paginated stock status queries, and stock payload search. Variants remain product rows, so `products.id` continues to be the variant/plan identifier used by stock and orders.

Migration `020_telegram_admin_reseller_dashboard.sql` keeps the same variant representation. A reseller price points directly to the selected product/package row, avoiding an additional nullable variant join on user checkout paths.

Migration `021_fix_reseller_access_dashboard_card.sql` adds `(user_id, is_active, is_banned)` access lookup and `(user_id, order_source, created_at)` reseller history/statistics coverage. Because variants are product rows in this project, reseller price lookup remains `(product_id, is_active)` rather than adding a redundant `variant_id` column.

Migration `022_navigation_callback_indexes.sql` adds `(is_active, sort_order, id)` and `(lower(btrim(name)), is_active, sort_order, id)` product indexes used by normal and reseller grouped product/variant callbacks.

Migration `023_reseller_custom_prices.sql` adds a unique `(reseller_user_id, product_id)` key plus lookup, active-expiry, and admin-ordering indexes. Variants remain product rows, so this key covers one reseller and one concrete package without an additional nullable variant join.

Migration `024_stock_out_admin_notifications.sql` adds one indexed notification-state row per `product_id`. Variants/packages are existing product rows, so the existing `stock_items(product_id, status, id)` indexes cover the zero-stock `NOT EXISTS` check without adding a nonexistent `variant_id` column.

Migration `025_admin_balance_users_indexes.sql` adds a partial `(balance DESC, id DESC)` index only for users with positive balances, plus trigram indexes for first/last-name search. Existing Telegram ID and username indexes are reused rather than duplicated.

Migration `026_telegram_stars_pay.sql` adds unique partial indexes for the opaque Stars invoice payload and Telegram payment charge ID, plus pending-order and reservation-expiry indexes. These indexes support fast pre-checkout lookup and exactly-once payment processing without changing existing rows.

Migration `027_telegram_stars_ui_cancel_admin_orders_visibility.sql` adds an unpaid-Stars lookup index and a partial topup payment-evidence index used by the Admin Orders visibility query. It also adds nullable Telegram helper-message IDs for best-effort cleanup; no existing order is rewritten.

## Applying Indexes

For a new database:

```bash
cd /opt/telegram-selling-bot
sudo -u bot ./venv/bin/python -m scripts.init_db
```

For an existing live database, use the same command during a low-traffic window. The migration uses `CREATE INDEX IF NOT EXISTS`, so it is safe to re-run.

For very large production tables, convert heavy indexes to `CREATE INDEX CONCURRENTLY` and run them one at a time with `psql`. `CREATE INDEX CONCURRENTLY` cannot run inside a transaction block.

## Inspect Existing Indexes

```bash
psql "$DATABASE_DSN" -c "\di+"
psql "$DATABASE_DSN" -c "SELECT schemaname, tablename, indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' ORDER BY tablename, indexname;"
```

## Check Slow Queries

Enable `pg_stat_statements` on the VPS if you need deeper query review:

```sql
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;
SELECT query, calls, mean_exec_time, rows
FROM pg_stat_statements
ORDER BY mean_exec_time DESC
LIMIT 20;
```
