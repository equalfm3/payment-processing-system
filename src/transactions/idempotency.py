"""Idempotency key store with compare-and-swap and TTL expiration.

Guarantees that the same payment request processed multiple times
(due to retries, network timeouts, or client bugs) results in only
one execution. Uses a CAS (compare-and-swap) pattern to handle
concurrent duplicate requests safely.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class IdempotencyState(Enum):
    """State of an idempotency key."""
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass
class IdempotencyEntry:
    """A stored idempotency key with its associated response.

    Attributes:
        key: The idempotency key provided by the client.
        state: Current state of the operation.
        response: The stored response (set when completed).
        created_at: When the key was first seen.
        expires_at: When the key expires (TTL).
        request_hash: Hash of the original request for validation.
    """
    key: str
    state: IdempotencyState
    response: Optional[Any] = None
    created_at: float = 0.0
    expires_at: float = 0.0
    request_hash: str = ""

    @property
    def is_expired(self) -> bool:
        """Check if this entry has expired."""
        return time.time() > self.expires_at


class IdempotencyStore:
    """Thread-safe idempotency key store with CAS semantics and TTL.

    The store ensures that for any given key, only one execution
    proceeds. Concurrent requests with the same key will block
    or receive the stored response.

    Attributes:
        ttl_seconds: How long keys are retained (default 24 hours).
    """

    def __init__(self, ttl_seconds: int = 86400) -> None:
        self.ttl_seconds = ttl_seconds
        self._store: dict[str, IdempotencyEntry] = {}
        self._lock = threading.Lock()

    def try_acquire(self, key: str, request_hash: str = "") -> tuple[bool, Optional[IdempotencyEntry]]:
        """Attempt to acquire an idempotency key (CAS operation).

        If the key doesn't exist, creates it in IN_PROGRESS state.
        If the key exists and is completed, returns the stored entry.
        If the key exists and is in progress, returns the entry (caller should wait).

        Args:
            key: The idempotency key.
            request_hash: Hash of the request body for validation.

        Returns:
            Tuple of (acquired, entry). acquired=True means this caller
            should proceed with execution. acquired=False means the key
            already exists — check entry.state for details.
        """
        with self._lock:
            self._cleanup_expired()

            existing = self._store.get(key)
            if existing is not None:
                if existing.is_expired:
                    del self._store[key]
                else:
                    return False, existing

            # CAS: null -> in_progress
            now = time.time()
            entry = IdempotencyEntry(
                key=key,
                state=IdempotencyState.IN_PROGRESS,
                created_at=now,
                expires_at=now + self.ttl_seconds,
                request_hash=request_hash,
            )
            self._store[key] = entry
            return True, entry

    def complete(self, key: str, response: Any) -> bool:
        """Mark an idempotency key as completed with its response.

        Args:
            key: The idempotency key.
            response: The response to store.

        Returns:
            True if the key was found and updated.
        """
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return False
            entry.state = IdempotencyState.COMPLETED
            entry.response = response
            return True

    def fail(self, key: str, error: Any = None) -> bool:
        """Mark an idempotency key as failed, allowing retry.

        Failed keys are removed so the operation can be retried
        with the same key.

        Args:
            key: The idempotency key.
            error: Optional error information.

        Returns:
            True if the key was found and removed.
        """
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return False
            entry.state = IdempotencyState.FAILED
            del self._store[key]
            return True

    def get(self, key: str) -> Optional[IdempotencyEntry]:
        """Look up an idempotency key.

        Args:
            key: The idempotency key.

        Returns:
            The entry, or None if not found or expired.
        """
        with self._lock:
            entry = self._store.get(key)
            if entry is not None and entry.is_expired:
                del self._store[key]
                return None
            return entry

    def _cleanup_expired(self) -> int:
        """Remove expired entries. Must be called with lock held.

        Returns:
            Number of entries removed.
        """
        expired = [k for k, v in self._store.items() if v.is_expired]
        for k in expired:
            del self._store[k]
        return len(expired)

    @property
    def size(self) -> int:
        """Number of active (non-expired) keys in the store."""
        with self._lock:
            self._cleanup_expired()
            return len(self._store)


if __name__ == "__main__":
    print("=== Idempotency Store Demo ===\n")

    store = IdempotencyStore(ttl_seconds=60)

    # First request — acquires the key
    acquired, entry = store.try_acquire("pay_abc123", request_hash="hash_001")
    print(f"First request: acquired={acquired}, state={entry.state.value}")  # type: ignore

    # Duplicate request — key already in progress
    acquired2, entry2 = store.try_acquire("pay_abc123")
    print(f"Duplicate request: acquired={acquired2}, state={entry2.state.value}")  # type: ignore

    # Complete the first request
    store.complete("pay_abc123", {"status": "success", "payment_id": "pay_001"})
    entry3 = store.get("pay_abc123")
    print(f"After completion: state={entry3.state.value}, response={entry3.response}")  # type: ignore

    # Another duplicate — gets stored response
    acquired4, entry4 = store.try_acquire("pay_abc123")
    print(f"Post-completion duplicate: acquired={acquired4}, "
          f"state={entry4.state.value}, response={entry4.response}")  # type: ignore

    # Different key — succeeds
    acquired5, _ = store.try_acquire("pay_def456")
    print(f"\nDifferent key: acquired={acquired5}")

    # Failed request — key removed for retry
    store.try_acquire("pay_fail789")
    store.fail("pay_fail789")
    acquired6, _ = store.try_acquire("pay_fail789")
    print(f"Retry after failure: acquired={acquired6}")

    print(f"\nStore size: {store.size}")
