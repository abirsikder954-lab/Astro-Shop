from __future__ import annotations

import asyncio
from dataclasses import dataclass

from app.core.config import Settings
from app.db.pool import Database
from app.services.broadcasts import BroadcastService
from app.services.cache import RedisCache
from app.services.catalog import CatalogService
from app.services.coupons import CouponService
from app.services.emojis import EmojiService
from app.services.menu_design import MenuDesignService
from app.services.deposits import DepositService
from app.services.orders import OrderService
from app.services.payments import PaymentMethodService
from app.services.products import ProductService
from app.services.referrals import ReferralService
from app.services.resellers import ResellerService
from app.services.settings import SettingsService
from app.services.spin import SpinService
from app.services.stars import StarsPaymentService
from app.services.tickets import TicketService
from app.services.users import UserService
from app.services.ranger import RangerService


@dataclass(frozen=True)
class ServiceContainer:
    settings: Settings
    db: Database
    cache: RedisCache
    users: UserService
    products: ProductService
    payments: PaymentMethodService
    deposits: DepositService
    coupons: CouponService
    orders: OrderService
    referrals: ReferralService
    resellers: ResellerService
    broadcasts: BroadcastService
    app_settings: SettingsService
    tickets: TicketService
    spin: SpinService
    stars: StarsPaymentService
    ranger: RangerService
    catalog: CatalogService
    emojis: EmojiService
    menu: MenuDesignService


def build_services(settings: Settings, db: Database, cache: RedisCache) -> ServiceContainer:
    app_settings = SettingsService(db, cache)
    users = UserService(db, cache, settings)
    payments = PaymentMethodService(db, cache)
    products = ProductService(db, cache)
    coupons = CouponService(db, cache)
    referrals = ReferralService(db, cache, settings)
    resellers = ResellerService(db, cache)
    stars = StarsPaymentService(db, cache)
    ranger = RangerService(settings)
    orders = OrderService(db, cache, settings, products, coupons, referrals, resellers, stars, ranger)
    deposits = DepositService(db, cache, settings, users, referrals, payments, products, stars)
    broadcasts = BroadcastService(db, cache, settings)
    tickets = TicketService(db, cache)
    spin = SpinService(db, cache)
    return ServiceContainer(
        settings=settings,
        db=db,
        cache=cache,
        users=users,
        payments=payments,
        products=products,
        deposits=deposits,
        coupons=coupons,
        orders=orders,
        referrals=referrals,
        resellers=resellers,
        broadcasts=broadcasts,
        app_settings=app_settings,
        tickets=tickets,
        spin=spin,
        stars=stars,
        ranger=ranger,
        catalog=CatalogService(db, ranger, products),
        emojis=EmojiService(db),
        menu=MenuDesignService(db),
    )


async def warm_cache(services: ServiceContainer) -> None:
    await asyncio.gather(
        services.orders.cleanup_expired_stars_reservations(),
        services.deposits.cleanup_expired_stars_balance(),
    )
    await asyncio.gather(
        services.app_settings.warm(),
        services.payments.active(),
        services.products.categories(),
        services.resellers.enabled(),
        services.stars.config(),
    )
    products = await services.products.list_products(category_id=None)
    await asyncio.gather(
        *(services.products.detail(int(product["id"])) for product in products),
        *(services.products.plans_for_product(int(product["id"])) for product in products),
    )
