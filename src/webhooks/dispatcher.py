"""Webhook delivery with queue, retry, and exponential backoff.

Delivers webhook events to registered endpoints with at-least-once
semantics. Failed deliveries are retried with exponential backoff
and jitter. Each delivery attempt is logged for deduplication and
audit purposes.
"""

from __future__ import annotations

import json
import random
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional

from .signing import WebhookSigner
from .subscriptions import SubscriptionStore, WebhookSubscription


class DeliveryStatus(Enum):
    """Status of a webhook delivery attempt."""
    PENDING = "pending"
    DELIVERED = "delivered"
    FAILED = "failed"
    RETRYING = "retrying"
    EXHAUSTED = "exhausted"  # All retries used


@dataclass
class DeliveryAttempt:
    """Record of a single webhook delivery attempt.

    Attributes:
        attempt_id: Unique identifier for this attempt.
        webhook_id: The webhook event being delivered.
        subscription_id: Target subscription.
        url: Target URL.
        attempt_number: Which attempt this is (1-based).
        status: Outcome of this attempt.
        status_code: HTTP status code (0 if no response).
        timestamp: When the attempt was made.
        next_retry_at: When the next retry is scheduled (0 if none).
        error: Error message if failed.
    """
    attempt_id: str
    webhook_id: str
    subscription_id: str
    url: str
    attempt_number: int
    status: DeliveryStatus
    status_code: int = 0
    timestamp: float = 0.0
    next_retry_at: float = 0.0
    error: str = ""


@dataclass
class WebhookEvent:
    """A webhook event to be delivered.

    Attributes:
        webhook_id: Unique identifier.
        event_type: Type of event (e.g., 'payment.completed').
        payload: The event payload as a dict.
        created_at: When the event was created.
    """
    webhook_id: str
    event_type: str
    payload: dict
    created_at: float = 0.0


class WebhookDispatcher:
    """Delivers webhooks with retry logic and exponential backoff.

    Manages a delivery queue, tracks attempts, and provides
    sender-side deduplication to prevent duplicate notifications.

    Attributes:
        max_retries: Maximum number of retry attempts.
        base_delay: Initial retry delay in seconds.
        max_delay: Maximum retry delay in seconds.
    """

    def __init__(
        self,
        subscription_store: SubscriptionStore,
        max_retries: int = 5,
        base_delay: float = 1.0,
        max_delay: float = 3600.0,
        http_sender: Optional[Callable[[str, str, dict[str, str]], int]] = None,
    ) -> None:
        self._store = subscription_store
        self.max_retries = max_retries
        self.base_delay = base_delay
        self.max_delay = max_delay
        self._http_sender = http_sender or self._default_sender
        self._delivery_log: list[DeliveryAttempt] = []
        self._pending_retries: list[tuple[float, WebhookEvent, WebhookSubscription, int]] = []
        self._delivered_keys: set[str] = set()  # For deduplication

    def _compute_delay(self, attempt: int) -> float:
        """Compute retry delay: min(base * 2^attempt + jitter, max_delay)."""
        delay = self.base_delay * (2 ** attempt)
        jitter = random.uniform(0, self.base_delay)
        return min(delay + jitter, self.max_delay)

    def dispatch(self, event_type: str, payload: dict) -> list[DeliveryAttempt]:
        """Dispatch a webhook event to all matching subscriptions."""
        event = WebhookEvent(
            webhook_id=f"wh_{uuid.uuid4().hex[:12]}",
            event_type=event_type,
            payload=payload,
            created_at=time.time(),
        )

        subscriptions = self._store.find_for_event(event_type)
        attempts: list[DeliveryAttempt] = []

        for sub in subscriptions:
            attempt = self._deliver(event, sub, attempt_number=1)
            attempts.append(attempt)

        return attempts

    def _deliver(
        self, event: WebhookEvent, sub: WebhookSubscription,
        attempt_number: int,
    ) -> DeliveryAttempt:
        """Attempt to deliver a webhook to a subscription."""
        # Sender-side deduplication
        dedup_key = f"{event.webhook_id}:{sub.subscription_id}"
        if dedup_key in self._delivered_keys:
            return DeliveryAttempt(
                attempt_id=f"att_{uuid.uuid4().hex[:8]}",
                webhook_id=event.webhook_id,
                subscription_id=sub.subscription_id,
                url=sub.url,
                attempt_number=attempt_number,
                status=DeliveryStatus.DELIVERED,
                status_code=200,
                timestamp=time.time(),
                error="Already delivered (dedup)",
            )

        # Build signed payload
        payload_json = json.dumps({
            "webhook_id": event.webhook_id,
            "event_type": event.event_type,
            "created_at": event.created_at,
            "data": event.payload,
        })
        signer = WebhookSigner(secret=sub.secret)
        signature = signer.sign(payload_json)

        headers = {
            "Content-Type": "application/json",
            "X-Webhook-Signature": signature,
            "X-Webhook-Id": event.webhook_id,
        }

        # Attempt delivery
        try:
            status_code = self._http_sender(sub.url, payload_json, headers)
        except Exception as e:
            status_code = 0
            error_msg = str(e)
        else:
            error_msg = "" if 200 <= status_code < 300 else f"HTTP {status_code}"

        # Determine outcome
        if 200 <= status_code < 300:
            status = DeliveryStatus.DELIVERED
            self._delivered_keys.add(dedup_key)
        elif attempt_number < self.max_retries:
            status = DeliveryStatus.RETRYING
            delay = self._compute_delay(attempt_number - 1)
            retry_at = time.time() + delay
            self._pending_retries.append((retry_at, event, sub, attempt_number + 1))
        else:
            status = DeliveryStatus.EXHAUSTED

        attempt = DeliveryAttempt(
            attempt_id=f"att_{uuid.uuid4().hex[:8]}",
            webhook_id=event.webhook_id,
            subscription_id=sub.subscription_id,
            url=sub.url,
            attempt_number=attempt_number,
            status=status,
            status_code=status_code,
            timestamp=time.time(),
            next_retry_at=self._pending_retries[-1][0] if status == DeliveryStatus.RETRYING else 0.0,
            error=error_msg,
        )
        self._delivery_log.append(attempt)
        return attempt

    def process_retries(self) -> list[DeliveryAttempt]:
        """Process any pending retries that are due."""
        now = time.time()
        due: list[tuple[float, WebhookEvent, WebhookSubscription, int]] = []
        remaining: list[tuple[float, WebhookEvent, WebhookSubscription, int]] = []

        for item in self._pending_retries:
            if item[0] <= now:
                due.append(item)
            else:
                remaining.append(item)

        self._pending_retries = remaining
        attempts: list[DeliveryAttempt] = []

        for _, event, sub, attempt_num in due:
            attempt = self._deliver(event, sub, attempt_num)
            attempts.append(attempt)

        return attempts

    @property
    def delivery_log(self) -> list[DeliveryAttempt]:
        """All delivery attempts in chronological order."""
        return list(self._delivery_log)

    @property
    def pending_retry_count(self) -> int:
        """Number of retries waiting to be processed."""
        return len(self._pending_retries)

    @staticmethod
    def _default_sender(url: str, payload: str, headers: dict[str, str]) -> int:
        """Default HTTP sender that simulates delivery (returns 200 or 500)."""
        if "fail" in url.lower():
            return 500
        if "timeout" in url.lower():
            raise TimeoutError("Connection timed out")
        return 200


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Dispatch webhook events")
    parser.add_argument("--event", default="payment.completed")
    parser.add_argument("--payload", default='{"id": "pay_001", "amount": 99.99}')
    args = parser.parse_args()

    print("=== Webhook Dispatcher Demo ===\n")

    store = SubscriptionStore()
    store.create(
        url="https://merchant.example.com/webhooks",
        secret="secret_abc",
        event_types={"payment.completed", "payment.refunded"},
    )
    store.create(
        url="https://fail.example.com/webhooks",
        secret="secret_fail",
        event_types={"payment.completed"},
    )
    store.create(
        url="https://analytics.example.com/events",
        secret="secret_xyz",
    )

    dispatcher = WebhookDispatcher(store, max_retries=3, base_delay=0.1)

    payload = json.loads(args.payload)
    attempts = dispatcher.dispatch(args.event, payload)

    print(f"Dispatched '{args.event}' to {len(attempts)} endpoints:\n")
    for att in attempts:
        print(f"  [{att.status.value:10s}] {att.url}")
        print(f"    Attempt #{att.attempt_number}, HTTP {att.status_code}")
        if att.error:
            print(f"    Error: {att.error}")
        if att.next_retry_at:
            print(f"    Next retry in {att.next_retry_at - time.time():.1f}s")

    print(f"\nDelivery log: {len(dispatcher.delivery_log)} attempts")
    print(f"Pending retries: {dispatcher.pending_retry_count}")

    # Process retries immediately (for demo)
    if dispatcher.pending_retry_count > 0:
        print("\nProcessing retries...")
        retry_attempts = dispatcher.process_retries()
        for att in retry_attempts:
            print(f"  [{att.status.value:10s}] {att.url} (attempt #{att.attempt_number})")
