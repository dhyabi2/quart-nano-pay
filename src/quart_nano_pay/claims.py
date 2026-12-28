"""Which blocks and order ids already paid for a request."""

from __future__ import annotations

import sqlite3
import threading
from typing import Protocol


class ClaimStore(Protocol):
    def claim(self, block_hash: str, order_id: str) -> bool:
        """Record both keys and return True, or return False if either was used. Atomic."""

    def claimed(self, block_hash: str) -> bool: ...


class MemoryClaimStore:
    """In-process claims. A restart forgets them: for tests or one long-lived process."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._blocks: set[str] = set()
        self._orders: set[str] = set()

    def claim(self, block_hash: str, order_id: str) -> bool:
        block = block_hash.upper()
        with self._lock:
            if block in self._blocks or order_id in self._orders:
                return False
            self._blocks.add(block)
            self._orders.add(order_id)
            return True

    def claimed(self, block_hash: str) -> bool:
        with self._lock:
            return block_hash.upper() in self._blocks


class SQLiteClaimStore:
    """Claims in a SQLite file. UNIQUE constraints make claim() atomic across the
    worker processes of one host; claims survive restarts."""

    def __init__(self, path: str) -> None:
        self.path = path
        with self._connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS nano_claims ("
                       "block_hash TEXT PRIMARY KEY, order_id TEXT NOT NULL UNIQUE, "
                       "claimed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        return db

    def claim(self, block_hash: str, order_id: str) -> bool:
        db = self._connect()
        try:
            db.execute("INSERT INTO nano_claims (block_hash, order_id) VALUES (?, ?)",
                       (block_hash.upper(), order_id))
            return True
        except sqlite3.IntegrityError:
            return False
        finally:
            db.close()

    def claimed(self, block_hash: str) -> bool:
        db = self._connect()
        try:
            return db.execute("SELECT 1 FROM nano_claims WHERE block_hash = ?",
                              (block_hash.upper(),)).fetchone() is not None
        finally:
            db.close()
