# Security Hardening Checklist

Use this before putting the bot into production.

## Secrets

- Generate unique values for `BOT_TOKEN`, `WEBHOOK_SECRET`, `SECRET_KEY`, and `ADMIN_PANEL_TOKEN`.
- Keep `/etc/telegram-selling-bot.env` owned by `root:root` with mode `600`.
- Never commit `.env`, database dumps, Redis dumps, screenshots, or customer delivery stock.
- Rotate `ADMIN_PANEL_TOKEN` after sharing temporary access with anyone.
- Rotate `BOT_TOKEN` immediately if it appears in logs, screenshots, chat, or Git history.

## Telegram and Admin Access

- Set `ADMIN_IDS` only to trusted numeric Telegram user IDs.
- Keep the admin panel behind HTTPS only.
- Add an Nginx IP allowlist for `/admin` when the admin IP is stable.
- Use a long random `ADMIN_PANEL_TOKEN`; treat it like a password.
- Review `admin_logs` weekly for balance edits, bans, coupon creation, refunds, and broadcasts.

## Webhook Protection

- Use HTTPS with a valid certificate.
- Keep `WEBHOOK_SECRET` long and random; Telegram sends it in `X-Telegram-Bot-Api-Secret-Token`.
- Keep only one production instance setting the webhook unless you intentionally add a load balancer.
- Rate limit `/telegram/webhook` in Nginx.

## Server Hardening

- Disable root SSH login.
- Use SSH keys, not passwords.
- Enable UFW and allow only SSH, HTTP, and HTTPS.
- Keep Ubuntu, PostgreSQL, Redis, Nginx, and Python packages updated.
- Use `fail2ban` for SSH and optionally Nginx.
- Run the app as the `bot` system user, not root.
- Use the provided hardened systemd unit files.

## PostgreSQL

- Bind PostgreSQL to localhost unless using a private network.
- Use a strong database password.
- Grant the app user ownership only of the app database, not superuser privileges.
- Run `VACUUM (ANALYZE)` during low traffic after large imports or stock loads.
- Enable regular `pg_dump` backups and test restores monthly.
- Monitor slow queries and index usage.

## Redis

- Bind Redis to `127.0.0.1`.
- Keep Redis protected mode on.
- Do not expose Redis to the public internet.
- Enable AOF or RDB persistence for FSM and queued broadcast resilience.
- Set a maxmemory policy appropriate for cache workloads.

## Application

- Keep `DEBUG=false` in production.
- Keep rate limits enabled.
- Validate all product stock before upload; stock payloads are delivered directly to buyers.
- Use coupons with expiry and usage limits.
- Review pending deposits manually before approval.
- Keep balance changes transactional; avoid manual database edits except for emergency repair.

## Backups

- Store PostgreSQL backups outside the VPS or sync them to another provider.
- Encrypt off-server backups when possible.
- Keep at least 14 daily backups and 4 weekly backups for active shops.
- Test restore commands on a staging database before an incident.

