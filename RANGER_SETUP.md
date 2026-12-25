# Ranger API Setup (Selected Products)

## Server secret
Add `RANGER_TOKEN` to the hosting provider's server-side Secret / Environment Variables. Do not put the token in frontend JavaScript, Telegram messages, source control, or screenshots.

## Database
Deploy this project, install requirements, then apply migrations:

```bash
python -m scripts.init_db
```

This includes migration `032_ranger_selected_products.sql`.

## Link a product to Ranger
1. Open Admin Panel → Products.
2. Open the product.
3. For a specific duration/package, use its Variant → Edit Variant form.
4. Enter the exact Ranger `plan_id` from the live Ranger catalog and save.
5. Leave the field blank to keep that product on Local Stock.

The plan mapping is stored on each product row, so different durations can use different Ranger Plan IDs.

## Checkout behavior
- Ranger-linked products use Account Balance checkout. Other direct-payment and Telegram Stars choices are hidden for those products.
- Before charging the customer, the server fetches the live catalog and verifies the plan, live price, and available quantity when the API supplies stock.
- The customer's existing ASTRO SHOP price remains unchanged. The Ranger INR quote is stored separately for audit.
- The server persists one unique idempotency key per checkout and submits that same key with the generation request.
- Keys are delivered only when Ranger reports the full requested `allocated_quantity` and returns enough keys.
- Definitive API rejection refunds the customer's ASTRO SHOP balance. Timeouts, temporary errors, partial allocation, or ambiguous outcomes leave the order pending for review. Do not place a replacement order while its outcome is uncertain.

## Verification
The source was syntax-compiled and the edited Jinja templates were parsed. A live Ranger transaction was not performed because no Ranger token was provided (and the token should remain in your host's secret settings).
