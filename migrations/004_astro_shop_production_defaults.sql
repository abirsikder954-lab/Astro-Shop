-- ASTRO SHOP production defaults and configurable storefront settings.

INSERT INTO payment_methods (name, emoji, address, instruction_text, minimum_amount, is_active, sort_order)
VALUES
  ('Binance Pay', '💳', 'Enter Binance Pay ID from admin panel', 'Send the exact amount using Binance Pay. After payment, submit your Transaction ID.', 0.00, true, 10),
  ('USDT TRC20', '💳', 'Enter USDT TRC20 wallet from admin panel', 'Send USDT using TRC20 network only. After payment, submit your Transaction ID.', 0.00, true, 20),
  ('USDT BEP20', '💳', 'Enter USDT BEP20 wallet from admin panel', 'Send USDT using BEP20 network only. After payment, submit your Transaction ID.', 0.00, true, 30),
  ('bKash', '💳', 'Enter bKash number from admin panel', 'Send Money to the bKash number above. After payment, submit your Transaction ID.', 0.00, true, 40),
  ('Nagad', '💳', 'Enter Nagad number from admin panel', 'Send Money to the Nagad number above. After payment, submit your Transaction ID.', 0.00, true, 50),
  ('Rocket', '💳', 'Enter Rocket number from admin panel', 'Send Money to the Rocket number above. After payment, submit your Transaction ID.', 0.00, true, 60),
  ('Custom', '💳', 'Enter custom payment details from admin panel', 'Follow the custom payment instructions. After payment, submit your Transaction ID.', 0.00, false, 70)
ON CONFLICT ((lower(name))) DO UPDATE
SET name = EXCLUDED.name,
    emoji = EXCLUDED.emoji,
    instruction_text = payment_methods.instruction_text,
    minimum_amount = 0.00,
    sort_order = EXCLUDED.sort_order,
    updated_at = now();

UPDATE payment_methods
SET is_active = false,
    updated_at = now()
WHERE lower(name) IN ('binance', 'bank');

INSERT INTO settings (key, value, description)
VALUES
  ('store.name', '"ASTRO SHOP"'::jsonb, 'Store brand name'),
  ('store.support_username', '"YOUR_SUPPORT_USERNAME"'::jsonb, 'Public support manager username'),
  (
    'store.about_text',
    '"ℹ️ About\n\n🚀 ASTRO SHOP is a professional digital product delivery platform.\n\n🛡 Secure Payment\nAll manual Add Balance requests are verified by our admin team.\n\n⚡ Instant Delivery\nReceive your purchased product automatically after successful order.\n\n🎧 24/7 Support\nOur support team is ready to help with orders and Add Balance requests.\n\n🔥 Premium Quality\nWe focus on verified digital products and smooth delivery."'::jsonb,
    'Bot About page text'
  ),
  (
    'store.support_text',
    '"📞 Support Center\n\nTelegram Support: @YOUR_SUPPORT_USERNAME\nLive Contact: Telegram DM\nResponse Time: Usually fast during active hours\n\nFAQ:\n• Send your Telegram ID for account issues.\n• Send your Order ID for product issues.\n• Send your Deposit ID and Transaction ID for payment issues."'::jsonb,
    'Bot Support page text'
  ),
  ('referral.bonus', '10.00'::jsonb, 'Referral bonus amount'),
  (
    'referral.rules',
    '"Referral rewards are paid after the referred user completes a qualifying Add Balance request or order. Fake, duplicate, or abusive referrals may be rejected."'::jsonb,
    'Referral program rules shown to users'
  )
ON CONFLICT (key) DO UPDATE
SET value = COALESCE(settings.value, EXCLUDED.value),
    description = COALESCE(settings.description, EXCLUDED.description),
    updated_at = now();
