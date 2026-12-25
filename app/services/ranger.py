from __future__ import annotations

import logging
from typing import Any

import httpx

from app.core.config import Settings

logger = logging.getLogger(__name__)


class RangerError(RuntimeError):
    def __init__(self, message: str, *, uncertain: bool = False):
        super().__init__(message)
        self.uncertain = uncertain


class RangerService:
    """Server-side client for the Ranger reseller API. Never logs credentials or keys."""

    BASE_URL = "https://shop.licensedashboard.tech/api/v1"

    def __init__(self, settings: Settings):
        self.token = settings.ranger_token
        self.timeout = httpx.Timeout(35.0, connect=10.0)

    def _headers(self) -> dict[str, str]:
        if not self.token:
            raise RangerError("Ranger API is not configured")
        return {"Authorization": f"Bearer {self.token}", "Accept": "application/json", "Content-Type": "application/json"}

    async def _request(self, method: str, path: str, *, json: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(base_url=self.BASE_URL, timeout=self.timeout) as client:
                response = await client.request(method, path, headers=self._headers(), json=json)
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise RangerError("Ranger request outcome is uncertain; do not create a new order", uncertain=True) from exc
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if response.status_code in (200, 201):
            if not isinstance(payload, dict):
                raise RangerError("Invalid Ranger response")
            return payload
        if response.status_code in (409, 429, 503):
            raise RangerError(f"Ranger temporarily unavailable (HTTP {response.status_code})", uncertain=True)
        if response.status_code == 402:
            raise RangerError("Ranger wallet balance is insufficient")
        if response.status_code in (400, 401, 403, 404):
            raise RangerError(f"Ranger rejected the request (HTTP {response.status_code})")
        raise RangerError(f"Ranger service error (HTTP {response.status_code})", uncertain=response.status_code >= 500)

    async def catalog_raw(self) -> dict[str, Any]:
        return await self._request("GET", "/catalog")

    async def balance(self) -> dict[str, Any]:
        return await self._request("GET", "/balance")

    async def history(self) -> dict[str, Any]:
        return await self._request("GET", "/history")

    async def catalog(self) -> list[dict[str, Any]]:
        result = await self.catalog_raw()
        data = result.get("data") or []
        plans: list[dict[str, Any]] = []
        for product in data:
            for variant in product.get("variants") or []:
                if variant.get("plan_id") is not None:
                    plans.append({**variant, "product_name": product.get("name"), "product_id": product.get("product_id")})
            if product.get("plan_id") is not None:
                plans.append(product)
        return plans

    async def get_plan(self, plan_id: int) -> dict[str, Any]:
        for plan in await self.catalog():
            if int(plan.get("plan_id") or 0) == int(plan_id):
                return plan
        raise RangerError("Ranger Plan ID was not found in the live catalog")

    async def generate(self, plan_id: int, quantity: int, idempotency_key: str) -> dict[str, Any]:
        return await self._request("POST", "/generate", json={
            "plan_id": int(plan_id), "quantity": int(quantity), "idempotency_key": idempotency_key,
        })
