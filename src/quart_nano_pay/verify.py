"""Ask a Nano node whether a send block pays an order. Reads only."""

from __future__ import annotations

import ipaddress
import json
import re
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from .nano import canonical_account, commitment_account, valid_order_id

_HASH_RE = re.compile(r"^[0-9A-F]{64}$")
MAX_RESPONSE = 64 * 1024


class PaymentRefused(Exception):
    """The payment does not satisfy the requirements (HTTP 402)."""


class NodeUnavailable(Exception):
    """The node could not be asked (HTTP 503). Nothing was consumed."""


@dataclass(frozen=True)
class Payment:
    block_hash: str
    payer: str
    pay_to: str
    amount_raw: str
    order_id: str


def check_node_url(url: str) -> str:
    """https anywhere; plain http only to a loopback or private address; no credentials in the URL."""
    parts = urlsplit(url)
    if parts.username or parts.password:
        raise ValueError("put node credentials in headers, not the URL")
    if not parts.hostname:
        raise ValueError("invalid node URL")
    if parts.scheme == "https":
        return url
    if parts.scheme == "http":
        host = parts.hostname
        if host == "localhost" or host.endswith(".localhost"):
            return url
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is not None and (ip.is_loopback or ip.is_private):
            return url
    raise ValueError("node URL must be https, or http to a loopback or private address")


class Verifier:
    def __init__(self, node_url: str, *, headers: dict[str, str] | None = None,
                 max_age: float = 900, timeout: float = 5.0,
                 transport: httpx.AsyncBaseTransport | None = None, clock=time.time):
        self.node_url = check_node_url(node_url)
        self.headers = dict(headers or {})
        self.max_age = max_age
        self.timeout = timeout
        self.transport = transport
        self.clock = clock

    async def _block_info(self, block_hash: str) -> dict:
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=self.timeout) as client:
                resp = await client.post(self.node_url, headers=self.headers, json={
                    "action": "block_info", "json_block": "true", "hash": block_hash})
        except httpx.HTTPError as exc:
            raise NodeUnavailable(f"node request failed: {exc}") from exc
        if resp.status_code != 200:
            raise NodeUnavailable(f"node answered {resp.status_code}")
        if len(resp.content) > MAX_RESPONSE:
            raise NodeUnavailable("node response too large")
        try:
            info = json.loads(resp.content)
        except ValueError as exc:
            raise NodeUnavailable("node answered with invalid JSON") from exc
        if not isinstance(info, dict):
            raise NodeUnavailable("node answered with a non-object")
        if info.get("error"):
            raise PaymentRefused("block is not a confirmed send")  # e.g. "Block not found"
        return info

    async def check(self, order_id: object, block_hash: object, pay_to: str, price_raw: int) -> Payment:
        """The payment, if block_hash is a confirmed send of exactly price_raw to pay_to
        whose representative commits to order_id. Raises PaymentRefused or NodeUnavailable."""
        canonical = canonical_account(pay_to)
        if not canonical:
            raise PaymentRefused("invalid pay-to account")
        if not valid_order_id(order_id):
            raise PaymentRefused("invalid order id")
        block = block_hash.strip().upper() if isinstance(block_hash, str) else ""
        if not _HASH_RE.match(block):
            raise PaymentRefused("invalid block hash")
        info = await self._block_info(block)
        contents = info.get("contents") if isinstance(info.get("contents"), dict) else {}
        if info.get("confirmed") != "true" or info.get("subtype") != "send" or contents.get("type") != "state":
            raise PaymentRefused("block is not a confirmed send")
        if canonical_account(str(contents.get("link_as_account", ""))) != canonical:
            raise PaymentRefused("block does not pay the required account")
        amount = info.get("amount")
        if not isinstance(amount, str) or not amount.isdigit() or int(amount) != price_raw:
            raise PaymentRefused("block amount is not the exact price")
        if canonical_account(str(contents.get("representative", ""))) != commitment_account(order_id, canonical, price_raw):
            raise PaymentRefused("block representative does not commit to this order")
        if self.max_age:
            try:
                seen = int(info.get("local_timestamp", ""))
            except (TypeError, ValueError):
                seen = 0
            if seen <= 0 or self.clock() - seen > self.max_age:
                raise PaymentRefused("block is older than the payment window")
        payer = canonical_account(str(info.get("block_account", "")))
        if not payer:
            raise PaymentRefused("invalid block account")
        return Payment(block, payer, canonical, str(price_raw), order_id)
