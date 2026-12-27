"""Offline tests. No network, database or real purchases. Run: python -m unittest discover tests"""
import asyncio
import importlib
import json
import sys
import types
import unittest
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path


def _stub(name, **attrs):
    """Stand in for a library only when it is not installed."""
    try:
        importlib.import_module(name)
    except ImportError:
        module = types.ModuleType(name)
        def missing(attr):
            if attr.startswith("__"):
                raise AttributeError(attr)
            return type(attr, (Exception,), {"__init__": lambda self, *a, **k: None})

        module.__getattr__ = missing
        module.__path__ = []
        module.__dict__.update(attrs)
        sys.modules[name] = module


_stub("httpx")
_stub("asyncpg")
_stub("redis")
_stub("redis.asyncio")
_stub("pydantic", Field=lambda *a, **k: None, field_validator=lambda *a, **k: (lambda f: f))
_stub("pydantic_settings", BaseSettings=object, SettingsConfigDict=dict)

from app.services.catalog import check_mapping, parse_catalog, plan_import
from app.services.emojis import apply_html, button_style, clean_emoji, clean_id, replace_text, split_button
from app.services.menu_design import rich_text
from app.services.orders import OrderService
from app.services.ranger import RangerError

SAMPLE = json.loads((Path(__file__).parent / "catalog_sample.json").read_text(encoding="utf-8"))


class CatalogTests(unittest.TestCase):
    def test_real_sample(self):
        products, plans = parse_catalog(SAMPLE)
        self.assertEqual((len(products), len(plans)), (14, 62))
        flash = next(p for p in plans if p["plan_id"] == 63)
        self.assertEqual((flash["supplier_product_id"], flash["price"]), (15, Decimal("100.00")))

    def test_bad_catalog_changes_nothing(self):
        for bad in ({}, {"data": []}, {"ok": False, "data": [{}]}):
            with self.assertRaises(RangerError):
                parse_catalog(bad)

    def test_mapping_rules(self):
        owners = {63: 15, 64: 15, 58: 14}
        check_mapping(15, {1: 63, 2: 64, 3: None}, {1, 2, 3}, owners, set())
        for assignments, used in (({1: 58}, set()), ({1: 63, 2: 63}, set()), ({1: 63}, {63}),
                                  ({9: 63}, set()), ({1: 15}, set())):
            with self.assertRaises(ValueError):
                check_mapping(15, assignments, {1, 2}, owners, used)


class ImportTests(unittest.TestCase):
    def supplier(self):
        products, plans = parse_catalog(SAMPLE)
        return [dict(p, plans=[dict(x, is_listed=True) for x in plans
                               if x["supplier_product_id"] == p["product_id"]]) for p in products]

    def test_empty_shop_gets_every_plan(self):
        actions = plan_import(self.supplier(), [])
        self.assertEqual([a["action"] for a in actions], ["create"] * 62)
        hourly = next(a for a in actions if a["plan"]["plan_id"] == 49)
        self.assertEqual((hourly["days"], hourly["variant_name"]), (1, "1 H"))

    def test_existing_packages_are_reused_and_stock_is_kept(self):
        row = {"id": 1, "name": "Flash  iOS", "variant_name": None, "duration_days": 1,
               "is_active": True, "ranger_plan_id": None, "stock": 0}
        stocked = dict(row, id=2, duration_days=7, stock=5)
        actions = {a["plan"]["plan_id"]: a["action"] for a in plan_import(self.supplier(), [row, stocked])}
        self.assertEqual((actions[63], actions[64], actions[65]), ("connect", "skip", "create"))


class EmojiTests(unittest.TestCase):
    MAP = {"\U0001F6D2": "5368324170671202286", "\u26a1": "5368324170671202287"}

    def test_text_is_wrapped_but_keys_and_tags_are_not(self):
        out = apply_html("\U0001F6D2 Shop <code>\U0001F6D2KEY</code> \u26a1\ufe0f", self.MAP)
        self.assertEqual(out.count("<tg-emoji"), 2)
        self.assertIn("<code>\U0001F6D2KEY</code>", out)
        self.assertEqual(apply_html(out, self.MAP), out)

    def test_buttons(self):
        self.assertEqual(split_button("\U0001F6D2 Shop Now", self.MAP), ("Shop Now", "5368324170671202286"))
        self.assertEqual(split_button("Back", self.MAP), ("Back", None))
        self.assertEqual(split_button("\U0001F6D2", self.MAP), ("\U0001F6D2", None))

    def test_button_colours_match_reference(self):
        wanted = {"Shop Now": "success", "My Orders": "primary", "Profile": None, "Add Balance": "success",
                  "Referral": "primary", "Lucky Spin": "primary", "Support Center": "primary", "About": None,
                  "Cancel": "danger"}
        self.assertEqual({label: button_style(label) for label in wanted}, wanted)
        self.assertEqual(clean_emoji("\u2139\ufe0f"), "\u2139")

    def test_text_changes_keep_keys(self):
        out = replace_text("Old <code>Old</code>", [["Old", "New"]])
        self.assertEqual(out, "New <code>Old</code>")

    def test_bad_input(self):
        for bad in ("", "abc", "<b>"):
            with self.assertRaises(ValueError):
                clean_emoji(bad)
        with self.assertRaises(ValueError):
            clean_id("12ab")


class RichTextTests(unittest.TestCase):
    def test_html_to_rich_text(self):
        out = rich_text('<b>Hi <tg-emoji emoji-id="5">x</tg-emoji></b> &amp;')
        self.assertEqual(out[0]["type"], "bold")
        self.assertEqual(out[0]["text"][1]["custom_emoji_id"], "5")
        self.assertEqual("".join(out[1:]), " &")


class FakeDB:
    def __init__(self):
        self.calls = []

    async def execute(self, sql, *args):
        self.calls.append((sql, args))

    async def fetchrow(self, sql, *args):
        self.calls.append((sql, args))
        return {"id": args[0], "status": "completed"}


class MockSupplier:
    def __init__(self, outcome):
        self.outcome, self.sent = outcome, []

    async def generate(self, plan_id, quantity, key):
        self.sent.append((plan_id, quantity, key))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def fulfil(outcome, quantity=2, retry=False):
    service = OrderService.__new__(OrderService)
    service.db, service.ranger, refunds = FakeDB(), MockSupplier(outcome), []

    async def refund(order_id, reason, admin_id):
        refunds.append(order_id)

    service._refund_pending_supplier_order = refund
    result = asyncio.run(service._fulfill_ranger_order(7, 63, quantity, "idem-1", retry=retry))
    return result, service, refunds


def ok(keys, allocated):
    return {"data": {"order_id": "R1", "keys": keys, "allocated_quantity": allocated, "total_cost": 200}}


class OrderTests(unittest.TestCase):
    def test_success_sends_plan_id_and_completes(self):
        result, service, refunds = fulfil(ok(["A", "B"], 2))
        self.assertTrue(result["ranger_completed"])
        self.assertEqual(service.ranger.sent, [(63, 2, "idem-1")])
        self.assertFalse(refunds)

    def test_partial_stays_pending_and_keeps_keys(self):
        result, service, refunds = fulfil(ok(["A"], 1))
        self.assertTrue(result["ranger_partial"])
        self.assertIn("A", service.db.calls[0][1])
        self.assertFalse(refunds)

    def test_unreadable_keys_are_not_delivered(self):
        result, _, _ = fulfil(ok([{"x": 1}, {"x": 2}], 2))
        self.assertTrue(result["ranger_pending"])

    def test_uncertain_never_refunds(self):
        for outcome in (RangerError("timeout", uncertain=True), RuntimeError("boom")):
            result, _, refunds = fulfil(outcome)
            self.assertTrue(result["ranger_uncertain"])
            self.assertFalse(refunds)

    def test_first_rejection_refunds_but_retry_rejection_does_not(self):
        self.assertEqual(fulfil(RangerError("no funds"))[2], [7])
        self.assertEqual(fulfil(RangerError("no funds"), retry=True)[2], [])


class ClientTests(unittest.TestCase):
    """HTTP status and timeout handling of the API client, with a fake transport."""

    def request(self, status=None, error=None):
        from app.services import ranger

        class Timeout(Exception):
            pass

        class Network(Exception):
            pass

        class Client:
            def __init__(self, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def request(self, *args, **kwargs):
                if error:
                    raise Timeout()
                return types.SimpleNamespace(status_code=status, json=lambda: {"ok": True})

        original = ranger.httpx
        ranger.httpx = types.SimpleNamespace(AsyncClient=Client, TimeoutException=Timeout,
                                             NetworkError=Network, Timeout=lambda *a, **k: None)
        try:
            service = ranger.RangerService(types.SimpleNamespace(ranger_token="test-token"))
            return asyncio.run(service.balance())
        finally:
            ranger.httpx = original

    def test_success(self):
        self.assertEqual(self.request(200), {"ok": True})

    def test_errors(self):
        for status, uncertain in ((400, False), (401, False), (402, False), (404, False),
                                  (409, True), (429, True), (500, True), (503, True)):
            with self.assertRaises(RangerError) as caught:
                self.request(status)
            self.assertEqual(caught.exception.uncertain, uncertain, status)
            self.assertNotIn("test-token", str(caught.exception))

    def test_timeout_is_uncertain(self):
        with self.assertRaises(RangerError) as caught:
            self.request(error=True)
        self.assertTrue(caught.exception.uncertain)


class TemplateTests(unittest.TestCase):
    def test_pages_render(self):
        try:
            from jinja2 import Environment, FileSystemLoader
        except ImportError:
            self.skipTest("jinja2 not installed")
        env = Environment(loader=FileSystemLoader("app/admin/templates"), autoescape=True)
        products, plans = parse_catalog(SAMPLE)
        for p in products:
            p.update(is_listed=True, plans=[dict(x, is_listed=True) for x in plans
                                            if x["supplier_product_id"] == p["product_id"]])
        package = {"id": 1, "variant_name": None, "duration_days": 1, "price": 2, "ranger_plan_id": 63,
                   "supplier_price": 100, "supplier_duration": "1 DAY", "plan_listed": True, "maintenance": False}
        group = {"id": 1, "name": "Flash", "connected": 1, "packages": [package]}
        order = {"id": 1, "product_name": "Flash", "telegram_id": 5, "total_amount": 2, "quantity": 1}
        pages = (
            dict(view="home", supplier=products, connected=[group], unconnected=[], duplicates=[], pending_count=1),
            dict(view="map", group=group, supplier=products, chosen=products[0]),
            dict(view="orders", orders=[order]),
            dict(view="history", entries=[{"order_id": 1}], columns=["order_id"], other=["keys"]),
        )
        for context in pages:
            self.assertIn("Supplier API", env.get_template("supplier.html").render(**context))


if __name__ == "__main__":
    unittest.main()
