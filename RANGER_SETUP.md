# Supplier API (Ranger) Guide

## Update an existing bot
Back up the database first. On an existing database run ONLY `python -m scripts.upgrade_supplier`.
Do not run `scripts.init_db`: it replays old migrations that can change payment method settings.

**Render:** push the new code to your GitHub repository, set `RANGER_TOKEN` in Environment, and set the
web service Start Command to `python -m scripts.upgrade_supplier && <your current start command>`.

**VPS:** copy the code over, run the upgrade script with your env file loaded, restart both services.

**Docker:** `docker-compose.yml` runs `init_db` in its `migrate` service; change that command to
`scripts.upgrade_supplier` before `docker compose up -d --build`.

For a fresh install follow `DEPLOYMENT.md`.

## Load the catalog
Admin web panel → **🔌 Supplier API** → **Test API Connection** → **Load Catalog**.
Press **Refresh Catalog** to update supplier prices, stock and maintenance flags. There is no automatic refresh.

## Connect products and Plan IDs
1. In *Unconnected Products*, press **Connect**.
2. Pick the supplier product and press **Show its plans**.
3. Choose the matching plan for each of your packages (packages left empty use Local Stock).
4. Press **Save Connections**. Use **Edit** to change, **Delete Mapping** to remove.

Packages are your existing variants. Products with the same name form one group.

## How customers buy
Same buttons as before. Connected packages accept **account balance only**. The bot checks the live
plan (exists, not under maintenance, enough stock), charges the wallet, sends the Plan ID with a saved
idempotency key, and delivers only when `allocated_quantity` and the key count match the order.
Your selling price is never changed; set it yourself (supplier costs are in INR).

## Buttons
| Button | What it does |
|---|---|
| Load / Refresh Catalog | Downloads supplier products and plans |
| Test API Connection | Checks your token using the balance endpoint |
| Check Supplier Balance | Shows your supplier wallet |
| Connect / Edit / Delete Mapping | Manages package → Plan ID links |
| Supplier Order Status | Latest supplier history (safe fields only) |
| Pending Orders | Retry safely, deliver keys manually, or refund the customer |

## Pending orders
Timeouts, partial allocation and unclear replies are never refunded or reordered automatically.
Check supplier history, then use **Retry safely** (same idempotency key), **Deliver keys** or **Refund**.

## Limits
- The supplier catalog has no product descriptions; your local descriptions stay as they are.
- No pagination is documented, so the catalog is read in one request.
- Supplier limit is 60 requests per minute. Each purchase uses 2.

## Tests
`python -m unittest discover tests` (offline, mock supplier, no real orders).
