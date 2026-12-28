"""Nano accounts, amounts and the xno-binding/v1/rep order commitment."""

from __future__ import annotations

import hashlib
import re
import secrets
from decimal import Decimal, InvalidOperation, localcontext

ALPHABET = "13456789abcdefghijkmnopqrstuwxyz"
RAW_PER_XNO = 10**30
NETWORK = "nano:mainnet"
SCHEME = "exact"
ASSET = "XNO"
BINDING = "xno-binding/v1/rep"

_ACCOUNT_RE = re.compile(r"^(nano|xrb)_[13][13456789abcdefghijkmnopqrstuwxyz]{59}$")
_ORDER_RE = re.compile(r"^[0-9a-f]{32}$")
_XNO_RE = re.compile(r"^\d*(\.\d{1,30})?$")


def _encode5(data: bytes, chars: int) -> str:
    value = int.from_bytes(data, "big")
    return "".join(ALPHABET[(value >> (5 * i)) & 31] for i in reversed(range(chars)))


def _checksum(pub: bytes) -> bytes:
    return hashlib.blake2b(pub, digest_size=5).digest()[::-1]


def encode_account(pub: bytes) -> str:
    """The nano_ address of a 32-byte public key."""
    if len(pub) != 32:
        raise ValueError("a Nano public key is 32 bytes")
    return "nano_" + _encode5(b"\x00\x00\x00" + pub, 52) + _encode5(_checksum(pub), 8)


def decode_account(account: str) -> bytes | None:
    """The public key of a valid address, or None (bad shape or checksum)."""
    if not isinstance(account, str) or not _ACCOUNT_RE.match(account):
        return None
    body = account.split("_", 1)[1]
    key = 0
    for ch in body[:52]:
        key = (key << 5) | ALPHABET.index(ch)
    if key >> 256:
        return None
    pub = key.to_bytes(32, "big")
    total = 0
    for ch in body[52:]:
        total = (total << 5) | ALPHABET.index(ch)
    return pub if total.to_bytes(5, "big") == _checksum(pub) else None


def canonical_account(account: str) -> str | None:
    """account in its nano_ spelling, or None when it is not a valid address."""
    pub = decode_account(account)
    return encode_account(pub) if pub else None


def raw_from_xno(xno: str) -> int:
    """"0.001" -> 10**27 raw. Refuses signs, exponents and more than 30 decimals."""
    text = str(xno).strip()
    if not text or text == "." or not _XNO_RE.match(text):
        raise ValueError(f"not an XNO amount: {xno!r}")
    with localcontext() as ctx:
        ctx.prec = 80
        try:
            raw = int(Decimal(text) * RAW_PER_XNO)
        except InvalidOperation as exc:
            raise ValueError(f"not an XNO amount: {xno!r}") from exc
    if raw <= 0:
        raise ValueError(f"not a positive XNO amount: {xno!r}")
    return raw


def valid_order_id(order_id: object) -> bool:
    return isinstance(order_id, str) and bool(_ORDER_RE.match(order_id))


def new_order_id() -> str:
    """A random 128-bit order id. The payer keeps it secret until it pays."""
    return secrets.token_hex(16)


def commitment(order_id: str, pay_to: str, price_raw: str) -> bytes:
    """SHA-256("xno-binding/v1/rep|" + order_id + "|" + pay_to + "|" + price_raw)."""
    return hashlib.sha256(f"{BINDING}|{order_id}|{pay_to}|{price_raw}".encode()).digest()


def commitment_account(order_id: str, pay_to: str, price_raw: str | int) -> str:
    """The representative a payer sets on its send block to commit to order_id."""
    return encode_account(commitment(order_id, canonical_account(pay_to) or pay_to, str(price_raw)))
