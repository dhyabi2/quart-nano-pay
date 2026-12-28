"""Quart extension that charges routes in Nano (XNO)."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
from functools import wraps
from typing import Any, Callable

from quart import Quart, g, jsonify, make_response, request

from .claims import ClaimStore
from .nano import ASSET, BINDING, NETWORK, SCHEME, canonical_account, raw_from_xno
from .verify import NodeUnavailable, Payment, PaymentRefused, Verifier


def encode_payment(order_id: str, block_hash: str) -> str:
    """The X-PAYMENT header value for a sent, bound block."""
    body = {"x402Version": 1, "scheme": SCHEME, "network": NETWORK,
            "payload": {"orderId": order_id, "block": block_hash.upper()}}
    return base64.b64encode(json.dumps(body, separators=(",", ":")).encode()).decode()


def _decode_payment(header: str) -> dict | None:
    text = header.strip()
    try:
        raw = base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_" if ("-" in text or "_" in text) else None)
        data = json.loads(raw)
    except (binascii.Error, ValueError):
        return None
    if not isinstance(data, dict) or data.get("scheme") != SCHEME or data.get("network") != NETWORK:
        return None
    payload = data.get("payload")
    return payload if isinstance(payload, dict) else None


class NanoPay:
    """Charge Quart routes in XNO.

    ``pay = NanoPay(app, pay_to=..., verifier=..., claims=...)`` (or ``init_app``), then
    decorate a route with ``@pay.charge("0.001")``. Without ``X-PAYMENT`` the route
    answers 402 with x402-style requirements; with one, the send block is checked
    against your node and claimed once before the view runs, and ``g.nano_payment``
    holds it. An unreachable node is a 503 and consumes nothing.
    """

    def __init__(self, app: Quart | None = None, *, pay_to: str, verifier: Verifier,
                 claims: ClaimStore, description: str = "") -> None:
        canonical = canonical_account(pay_to)
        if not canonical:
            raise ValueError("pay_to is not a valid Nano account")
        if not isinstance(verifier, Verifier):
            raise TypeError("verifier must be a quart_nano_pay.Verifier")
        if claims is None:
            raise ValueError("a claim store is required")
        self.pay_to = canonical
        self.verifier = verifier
        self.claims = claims
        self.description = description
        if app is not None:
            self.init_app(app)

    def init_app(self, app: Quart) -> None:
        app.extensions["nano_pay"] = self

    def charge(self, price: str | Callable[[], str], description: str | None = None):
        """Decorator: the view runs only after an exact, bound, unused XNO payment."""
        if not callable(price):
            raw_from_xno(price)

        def decorator(view: Callable[..., Any]):
            @wraps(view)
            async def wrapper(*args: Any, **kwargs: Any):
                price_raw = raw_from_xno(price() if callable(price) else price)
                requirements = {
                    "scheme": SCHEME, "network": NETWORK, "maxAmountRequired": str(price_raw),
                    "resource": request.path, "description": self.description if description is None else description,
                    "mimeType": "application/json", "payTo": self.pay_to, "asset": ASSET,
                    "maxTimeoutSeconds": 60, "extra": {"binding": BINDING},
                }

                def refuse(reason: str):
                    return jsonify({"x402Version": 1, "accepts": [requirements], "error": reason}), 402

                header = request.headers.get("X-PAYMENT") or request.headers.get("PAYMENT-SIGNATURE")
                if not header:
                    return refuse("payment required")
                payload = _decode_payment(header)
                if payload is None:
                    return refuse("payment is not a nano:mainnet exact payment")
                try:
                    paid = await self.verifier.check(payload.get("orderId"), payload.get("block"),
                                                     self.pay_to, price_raw)
                except PaymentRefused as exc:
                    return refuse(str(exc))
                except NodeUnavailable:
                    return jsonify({"error": "payment check unavailable, retry with the same payment"}), 503
                if not await asyncio.to_thread(self.claims.claim, paid.block_hash, paid.order_id):
                    return refuse("payment already used")
                g.nano_payment = paid
                response = await make_response(await view(*args, **kwargs))
                response.headers["X-PAYMENT-RESPONSE"] = paid.block_hash
                return response

            return wrapper

        return decorator


def current_payment() -> Payment | None:
    """The payment checked for the current request, if any."""
    return g.get("nano_payment")
