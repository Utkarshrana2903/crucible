"""Crucible 5-Minute Order-Booking Demo with 5 Toggleable Seeded Defects.

Run locally:
    uv run uvicorn app:app --app-dir examples/order-booking-demo --host 127.0.0.1 --port 8099

Toggle defects via SEEDED_BUGS env var (default: "all", or "none", or "BUG-001,BUG-005").
"""
from __future__ import annotations

import asyncio
import os
from typing import Any
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

ALL_BUG_IDS = frozenset({"BUG-001", "BUG-002", "BUG-003", "BUG-004", "BUG-005"})

app = FastAPI(
    title="Crucible Order-Booking Seeded-Defect Demo",
    version="1.0.0",
)

bearer_required = HTTPBearer(auto_error=True)
bearer_optional = HTTPBearer(auto_error=False)


def _parse_bugs(raw: str | None) -> set[str]:
    val = (raw if raw is not None else os.environ.get("SEEDED_BUGS", "all")).strip()
    if not val or val.lower() == "none":
        return set()
    if val.lower() == "all":
        return set(ALL_BUG_IDS)
    return {tok.strip().upper() for tok in val.split(",") if tok.strip()}


USERS: dict[str, dict[str, str]] = {
    "alice@demo.local": {"user_id": "alice", "password": "password123", "token": "tok-alice"},
    "bob@demo.local": {"user_id": "bob", "password": "password123", "token": "tok-bob"},
}
TOKENS: dict[str, str] = {u["token"]: u["user_id"] for u in USERS.values()}


class _Store:
    def __init__(self) -> None:
        self.active_bugs: set[str] = _parse_bugs(None)
        self.inventory: dict[str, int] = {}
        self.orders: dict[str, dict[str, Any]] = {}
        self.payments_by_key: dict[str, dict[str, Any]] = {}
        self.payments: list[dict[str, Any]] = []
        self.stock_lock: asyncio.Lock | None = None
        self.reset()

    def get_lock(self) -> asyncio.Lock:
        if self.stock_lock is None:
            self.stock_lock = asyncio.Lock()
        return self.stock_lock

    def reset(self, bugs: str | None = None) -> None:
        if bugs is not None:
            self.active_bugs = _parse_bugs(bugs)
        self.inventory = {"SKU-LAST-SEAT": 1, "SKU-STANDARD": 100}
        self.orders = {
            "order-alice-1": {
                "order_id": "order-alice-1",
                "owner_id": "alice",
                "sku": "SKU-STANDARD",
                "status": "confirmed",
            },
            "order-cancelled-1": {
                "order_id": "order-cancelled-1",
                "owner_id": "alice",
                "sku": "SKU-STANDARD",
                "status": "cancelled",
            },
        }
        self.payments_by_key = {}
        self.payments = []
        self.stock_lock = None


STORE = _Store()


def _current_user(creds: HTTPAuthorizationCredentials = Depends(bearer_required)) -> str:
    uid = TOKENS.get(creds.credentials)
    if not uid:
        raise HTTPException(status_code=401, detail="Invalid bearer token")
    return uid


class LoginRequest(BaseModel):
    email: str
    password: str


class CreateOrderRequest(BaseModel):
    sku: str = "SKU-LAST-SEAT"
    quantity: int = 1


class PaymentRequest(BaseModel):
    order_id: str
    amount_cents: int = 4999


class ResetRequest(BaseModel):
    seeded_bugs: str | None = None


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"status": "ok", "active_bugs": sorted(STORE.active_bugs)}


@app.post("/admin/reset")
async def admin_reset(payload: ResetRequest | None = None) -> dict[str, Any]:
    STORE.reset(bugs=payload.seeded_bugs if payload else None)
    return {"status": "reset", "active_bugs": sorted(STORE.active_bugs)}


@app.post("/api/auth/login")
async def login(payload: LoginRequest) -> dict[str, Any]:
    user = USERS.get(payload.email)
    if not user or user["password"] != payload.password:
        raise HTTPException(status_code=401, detail="Invalid credentials")
    return {"access_token": user["token"], "user_id": user["user_id"], "token_type": "bearer"}


# BUG-001: Auth Bypass Leak -- OpenAPI declares HTTPBearer, but handler forgets to enforce it.
@app.get("/api/orders/admin/summary")
async def admin_summary(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer_optional),
) -> dict[str, Any]:
    if "BUG-001" not in STORE.active_bugs:
        if creds is None or creds.credentials not in TOKENS:
            raise HTTPException(status_code=401, detail="Authentication required")
    return {
        "total_orders": len(STORE.orders),
        "total_payments": len(STORE.payments),
        "inventory": dict(STORE.inventory),
    }


# BUG-002: Broken Idempotency -- Replaying Idempotency-Key creates duplicate payment IDs.
@app.post("/api/payments", status_code=201)
async def create_payment(
    payload: PaymentRequest,
    user_id: str = Depends(_current_user),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> dict[str, Any]:
    if idempotency_key and "BUG-002" not in STORE.active_bugs:
        existing = STORE.payments_by_key.get(idempotency_key)
        if existing is not None:
            return existing

    pid = f"pay_{uuid4().hex[:10]}"
    payment = {
        "id": pid,
        "payment_id": pid,
        "order_id": payload.order_id,
        "amount_cents": payload.amount_cents,
        "owner_id": user_id,
        "idempotency_key": idempotency_key,
    }
    STORE.payments.append(payment)
    if idempotency_key:
        STORE.payments_by_key[idempotency_key] = payment
    return payment


# BUG-003: Invalid State Transition -> Unhandled 500 when shipping a cancelled order.
@app.post("/api/orders/{order_id}/ship")
async def ship_order(order_id: str, user_id: str = Depends(_current_user)) -> dict[str, Any]:
    order = STORE.orders.get(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order["status"] == "cancelled":
        if "BUG-003" in STORE.active_bugs:
            raise RuntimeError(f"Illegal state transition: cannot ship cancelled order {order_id}")
        raise HTTPException(status_code=409, detail="Cannot ship a cancelled order")
    order["status"] = "shipped"
    return dict(order)


# BUG-004: Cross-User Ownership Leak (IDOR) -- Bob can read Alice's order.
@app.get("/api/orders/{order_id}")
async def get_order(order_id: str, user_id: str = Depends(_current_user)) -> dict[str, Any]:
    order = STORE.orders.get(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order["owner_id"] != user_id and "BUG-004" not in STORE.active_bugs:
        raise HTTPException(status_code=403, detail="Forbidden: order belongs to another user")
    return {**order, "requester_id": user_id}


# BUG-005: Async Inventory Oversell Race (Hot Pool K=1) -- TOCTOU window yields negative stock.
@app.post("/api/orders", status_code=201)
async def create_order(
    payload: CreateOrderRequest,
    user_id: str = Depends(_current_user),
) -> dict[str, Any]:
    if payload.sku not in STORE.inventory:
        raise HTTPException(status_code=404, detail="Unknown SKU")

    if "BUG-005" in STORE.active_bugs:
        available = STORE.inventory[payload.sku]
        if available < payload.quantity:
            raise HTTPException(status_code=409, detail="Out of stock")
        # Deliberate async yield exposing check-then-act race under concurrent requests
        await asyncio.sleep(0.03)
        STORE.inventory[payload.sku] -= payload.quantity
        remaining = STORE.inventory[payload.sku]
    else:
        async with STORE.get_lock():
            available = STORE.inventory[payload.sku]
            if available < payload.quantity:
                raise HTTPException(status_code=409, detail="Out of stock")
            await asyncio.sleep(0.01)
            STORE.inventory[payload.sku] -= payload.quantity
            remaining = STORE.inventory[payload.sku]

    order_id = f"ord_{uuid4().hex[:10]}"
    record = {
        "order_id": order_id,
        "owner_id": user_id,
        "requester_id": user_id,
        "sku": payload.sku,
        "quantity": payload.quantity,
        "remaining_stock": remaining,
        "status": "confirmed",
    }
    STORE.orders[order_id] = record
    return record
