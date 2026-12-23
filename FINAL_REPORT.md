# ASTRO SHOP Callback Navigation and Reseller Report

## Website Admin Balance Users And Notifications

- `/admin/users` now uses 25-row database pagination instead of loading a fixed unpaged list.
- Added `All Users` and `Balance Users` views with preserved search and previous/next navigation.
- Balance Users applies `balance > 0` and orders by highest balance first.
- Added a protected user detail/manage page with balance controls and the latest 25 ledger transactions.
- Manual website-admin balance additions and deductions continue to use the existing atomic balance/ledger service, so exactly one `admin_adjustment` transaction is created.
- Successful manual adjustments schedule a Telegram notification after commit. Telegram failure is logged and cannot roll back the balance or crash the admin response.
- Zero, non-finite, missing-user, and over-deduction inputs now return friendly admin errors instead of an HTTP 500.
- Migration `025_admin_balance_users_indexes.sql` is index-only and does not reset, rewrite, or delete any user balance or business record.
- Telegram Admin menus and all normal/reseller/payment/order/stock bot flows were intentionally unchanged.

## Stock-Out Admin Notifications

- Added automatic stock-out alerts for both normal and reseller purchases using the shared stock delivery paths.
- The final stock item is detected with an indexed `NOT EXISTS` query after successful delivery.
- An atomic upsert sends only one alert per stock-out cycle; repeated out-of-stock attempts cannot create duplicate alerts.
- Adding at least one new stock item resets notification state without deleting notification history.
- Product-row locking now serializes balance checkout, direct-payment approval, restocking, and available-key deletion for the same package.
- Notifications are scheduled as protected background tasks and sent concurrently to all configured admin IDs. A failed Telegram send cannot roll back or crash the order.
- Admin stock pages show notification status and the last notification time.
- Low-stock alerts were intentionally not added to avoid noisy admin notifications.
- Migration `024_stock_out_admin_notifications.sql` is additive and preserves all existing products, stock, orders, users, and payments.

## Reseller Custom Pricing And Removal

- Added per-reseller, per-package custom prices with optional expiry, note, and enabled status.
- Reseller price priority is `active custom price -> active default reseller price -> normal product price`.
- Custom prices are applied only inside reseller product and checkout services; the public Shop pricing path is unchanged.
- Web admin supports create, edit, enable/disable, confirmed delete, paginated listing, and confirmed reseller removal.
- Telegram admin supports add, list, edit, enable/disable, confirmed delete, and confirmed reseller removal without exposing these actions to normal users.
- Reseller removal is non-destructive: access is disabled, `removed_at` is recorded, active custom prices are disabled, and existing orders/history are preserved.
- Migration `023_reseller_custom_prices.sql` is additive and idempotent. It creates no data reset, drop, truncate, or existing-row deletion.
- Product/package, payment, duplicate-TXID, transaction-history, shared-stock, and normal public Shop flows were intentionally not redesigned.

## Reseller Emoji and One-Page Product List

- Public and reseller product buttons now use the same shared `🛒 PRODUCT NAME` formatter.
- Reseller package buttons use `🛒 Buy {duration} - ${price}` and keep sold-out callbacks non-purchasable.
- The reseller package card now uses `⏱️`, `✅`/`❌`, `💰`, and `🎯 SELECT YOUR PLAN` styling consistent with public Shop.
- Up to 30 grouped active products are shown on the first reseller Shop page.
- The Page label and Next button are omitted when all grouped products fit on one page.
- Safe pagination remains enabled only when grouped products exceed 30.
- Product ordering remains case-insensitive by base product name, matching public Shop ordering.
- Reseller price override, normal-price fallback, shared stock, payment flow, dashboard, and My Orders were not changed.
- Existing 15-second grouped product/plan caches and their product/price/stock invalidation paths remain active.
- No database migration or data rewrite was required.

## Slow Back and Product Callback Fix

- Normal and reseller package lists now write one Redis pipeline containing aliases for every variant ID.
- Back navigation and selected-package callbacks reuse the same cached package list even when the callback carries a different variant ID.
- Normal package selection reads the already-cached plan instead of repeating a product-detail and custom-price lookup.
- Checkout Back checks the action before loading product details, removing an unnecessary query/cache chain.
- The reseller base-product page cache is shared across users because its content is public and contains no user-specific price, key, or payment data.
- Reseller grouped product pagination now uses one query with `COUNT(*) OVER()` instead of separate count and list queries.
- Selected reseller package details are cached for 15 seconds and invalidated with product, price, and stock changes.
- Identical message text and inline markup skip the Telegram edit call, preventing avoidable `message is not modified` round trips.
- Rate-limit accounting uses one atomic Redis call, and debounce/rate-limit time is included in `CACHE_MS` profiling.
- Callback warning thresholds remain 600 ms for normal navigation, 900 ms for payment actions, and 1200 ms for Telegram admin actions.

Migration `022_navigation_callback_indexes.sql` adds only idempotent product navigation indexes. No table, row, order, payment, stock item, or existing migration is removed or rewritten.

## Reseller Variant Grouping Fix

- Reseller Shop now shows one base-product button per case-insensitive product name.
- Variants/packages are loaded only after the base product is selected.
- Active reseller price is used when configured; otherwise the active normal product price is used.
- Normal Shop grouping, pricing, callback data, and UI were not changed.
- Variant pages use grouped stock counts without loading raw stock rows.
- Product, price, stock, and direct-approval changes invalidate reseller product and variant-plan caches.
- No migration or database rewrite was required for this small fix.

## Reseller Access Logic

- Global ON: every non-banned bot user can access reseller products and prices.
- Global OFF: only manually enabled reseller users can access.
- A disabled/removed reseller behaves as a public user when Global is ON and has no access when Global is OFF.
- A reseller-specific ban blocks access regardless of Global or manual-active status.
- A globally bot-banned user is always blocked.
- Button visibility and callback authorization use the same cached access helper.
- Reseller price/access/product activity are revalidated inside order transactions.

## User Experience

- The main reseller button now opens a USD-only summary dashboard before products.
- Dashboard buttons are exactly two rows: `Shop Now | My Orders`, then `Back to Menu`.
- Dashboard statistics include reseller-only all-time/monthly orders and successful purchase totals.
- Reseller My Orders uses indexed `COUNT`, `LIMIT`, and `OFFSET` queries and excludes normal-shop orders.
- Completed reseller orders can show the signed-in user's delivered payload; delivered keys are never cached.
- Reseller completions use the dedicated `Order Successful!` card for balance, direct-payment approval, and manual admin completion.
- The existing normal purchase success card and normal shop prices remain unchanged.

## Shared Stock

- No reseller stock table was added.
- Normal and reseller balance purchases use the same `stock_items` query and `FOR UPDATE SKIP LOCKED` delivery transaction.
- Direct-payment approval uses the same shared `stock_items` rows.
- Reseller product pages expose only stock availability, never raw stock values or exact quantities.

## Admin Management

- Web and Telegram admin controls support enable, disable, ban, unban, and soft-remove access.
- Remove revokes manual access without deleting the reseller row.
- Reseller list shows internal ID, Telegram ID, name/username, active status, ban status/reason, and creation time.
- Global control text explains that manually enabled users retain access while Global is OFF.
- Admin actions remain permission-checked and are written to `admin_logs`.

## Database Migration

Migration `021_fix_reseller_access_dashboard_card.sql`:

- Adds `reseller_users.is_banned` with safe default `false`.
- Adds nullable `banned_at` and `ban_reason`.
- Adds reseller access, active-price, reseller-order history, and reseller-statistics indexes.
- Uses only additive `ALTER TABLE ADD COLUMN IF NOT EXISTS` and `CREATE INDEX IF NOT EXISTS` statements.
- Does not reset, drop, truncate, delete, or rewrite existing production rows.

Variants remain existing product/package rows. Therefore reseller prices continue to use `product_id`; no incompatible `variant_id` column or stock remapping was introduced.

## Cache and Performance

- Global setting/access/dashboard/product caches use 10-15 second TTLs.
- Admin reseller users/prices use 10 second caches.
- Independent count/list queries run concurrently through the async pool.
- Dashboard caches are invalidated after reseller access/ban/price, product/stock, order, payment, balance, coupon, referral, and spin changes.
- Delivered keys and raw stock values are not cached.
- Existing callback profiler, debounce, safe edit, and non-blocking callback-answer behavior remain enabled.

## Validation

- Reseller grouping flow: one base product and two package variants rendered correctly.
- Reseller-price and normal-price fallback selection: passed.
- Reseller access truth table: passed 6 scenarios.
- Transaction-level reseller access/price truth table: passed 6 scenarios.
- Ruff undefined-name/syntax checks: passed.
- Python compileall: passed.
- All 17 Jinja templates parsed; reseller active/banned action states rendered successfully.
- All 22 migrations parsed with PostgreSQL syntax tooling.
- 113 static SQL statements in changed service/admin modules parsed successfully.
- FastAPI OpenAPI generation passed with 65 paths and 71 unique admin routes.
- Telegram callback payload maximum tested at 51 bytes, below the 64-byte limit.
- Normal menu remains 8 buttons; reseller-access menu adds exactly one button.
- Dashboard and reseller-success keyboards match the required `2 + 1` row layout.
- Duplicate TXID, payment-abandon cleanup, transaction history, and dispatcher registrations remain present.
- Docker Compose configuration validation passed using a temporary `.env` copied from `.env.example`; it was removed immediately afterward.

An isolated live PostgreSQL integration test was attempted, but the local Docker daemon was not running. No test container or volume was created. Migration/query syntax and service logic were validated offline; production deployment should still run the normal migration command before app startup and confirm `CALLBACK_PROFILE` timing on the VPS.

## Telegram Stars Pay Automatic Delivery

- Added migration `026_telegram_stars_pay.sql`; it is additive and preserves all production data.
- Added disabled-by-default Admin Settings for enable/disable, Stars per USD, rounding mode, minimum Stars, and instruction text.
- Added Stars to normal and reseller product payment selection without changing manual methods or Add Balance.
- Added opaque XTR invoices, pre-checkout owner/amount/state/stock validation, shared-stock reservation, and automatic key delivery after `successful_payment`.
- Added unique Telegram charge handling and row locks so duplicate payment updates cannot deliver stock twice.
- Added automatic Stars refund handling when a paid order cannot be delivered, plus a protected admin-review fallback.
- Added Stars-aware admin order details and refunds through Telegram; Stars refunds never credit the USD balance.
- Existing balance, TXID, screenshot, admin approval/reject, duplicate-TXID, transaction-history, reseller, and stock-out notification flows remain unchanged.

## Telegram Stars Multi-Invoice and Admin Visibility

- Added additive migration `027_telegram_stars_ui_cancel_admin_orders_visibility.sql`.
- New Stars invoices transactionally cancel older unpaid Stars invoices, release reserved stock, and clean their helper messages best-effort.
- Added an ownership-checked `Cancel Stars Payment` callback; completed/refunded orders cannot be cancelled.
- The Stars instruction card has no redundant navigation keyboard. The invoice uses a product-focused title and `{duration} access for {product}` description.
- Successful payment and cancellation clean stored instruction/invoice/helper message IDs without blocking delivery or cancellation.
- The main Admin Orders query now requires payment evidence. Unpaid Stars invoices and manual placeholders remain available only through the advanced `Unsubmitted / Abandoned` filter.
- Long Telegram charge IDs are truncated in the table and available in an expandable, wrapping full-ID view.
- Manual payments, balance purchases, reseller pricing, shared stock, duplicate TXID protection, and Stars idempotent delivery remain unchanged.
