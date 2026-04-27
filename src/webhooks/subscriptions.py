"""Webhook endpoint registration and event filtering.

Manages webhook subscriptions — each subscription maps a URL to a set
of event types it wants to receive. Supports enabling/disabling
subscriptions and filtering events by type.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class WebhookSubscription:
    """A registered webhook endpoint.

    Attributes:
        subscription_id: Unique identifier.
        url: The endpoint URL to deliver webhooks to.
        secret: Shared secret for HMAC signing.
        event_types: Set of event types this subscription receives.
            Empty set means all events.
        active: Whether the subscription is currently active.
        created_at: When the subscription was created.
        metadata: Optional key-value metadata.
    """
    subscription_id: str
    url: str
    secret: str
    event_types: set[str] = field(default_factory=set)
    active: bool = True
    created_at: float = 0.0
    metadata: dict[str, str] = field(default_factory=dict)

    def accepts_event(self, event_type: str) -> bool:
        """Check if this subscription should receive an event type.

        Args:
            event_type: The event type (e.g., 'payment.completed').

        Returns:
            True if the subscription accepts this event type.
        """
        if not self.active:
            return False
        if not self.event_types:
            return True  # Empty set = all events
        return event_type in self.event_types


class SubscriptionStore:
    """In-memory store for webhook subscriptions.

    Provides CRUD operations and event-based filtering to find
    which subscriptions should receive a given event.
    """

    def __init__(self) -> None:
        self._subscriptions: dict[str, WebhookSubscription] = {}

    def create(
        self, url: str, secret: str, event_types: Optional[set[str]] = None,
        metadata: Optional[dict[str, str]] = None,
    ) -> WebhookSubscription:
        """Register a new webhook subscription.

        Args:
            url: The endpoint URL.
            secret: Shared secret for signing.
            event_types: Event types to subscribe to (None = all).
            metadata: Optional metadata.

        Returns:
            The created subscription.
        """
        sub = WebhookSubscription(
            subscription_id=f"whsub_{uuid.uuid4().hex[:10]}",
            url=url,
            secret=secret,
            event_types=event_types or set(),
            created_at=time.time(),
            metadata=metadata or {},
        )
        self._subscriptions[sub.subscription_id] = sub
        return sub

    def get(self, subscription_id: str) -> Optional[WebhookSubscription]:
        """Look up a subscription by ID.

        Args:
            subscription_id: The subscription identifier.

        Returns:
            The subscription, or None if not found.
        """
        return self._subscriptions.get(subscription_id)

    def deactivate(self, subscription_id: str) -> bool:
        """Deactivate a subscription.

        Args:
            subscription_id: The subscription to deactivate.

        Returns:
            True if the subscription was found and deactivated.
        """
        sub = self._subscriptions.get(subscription_id)
        if sub is None:
            return False
        sub.active = False
        return True

    def activate(self, subscription_id: str) -> bool:
        """Reactivate a subscription.

        Args:
            subscription_id: The subscription to activate.

        Returns:
            True if the subscription was found and activated.
        """
        sub = self._subscriptions.get(subscription_id)
        if sub is None:
            return False
        sub.active = True
        return True

    def delete(self, subscription_id: str) -> bool:
        """Remove a subscription.

        Args:
            subscription_id: The subscription to remove.

        Returns:
            True if the subscription was found and removed.
        """
        return self._subscriptions.pop(subscription_id, None) is not None

    def find_for_event(self, event_type: str) -> list[WebhookSubscription]:
        """Find all active subscriptions that accept a given event type.

        Args:
            event_type: The event type to match.

        Returns:
            List of matching active subscriptions.
        """
        return [
            sub for sub in self._subscriptions.values()
            if sub.accepts_event(event_type)
        ]

    def list_all(self, active_only: bool = False) -> list[WebhookSubscription]:
        """List all subscriptions.

        Args:
            active_only: If True, only return active subscriptions.

        Returns:
            List of subscriptions.
        """
        subs = list(self._subscriptions.values())
        if active_only:
            return [s for s in subs if s.active]
        return subs


if __name__ == "__main__":
    print("=== Webhook Subscriptions Demo ===\n")

    store = SubscriptionStore()

    # Register subscriptions
    sub1 = store.create(
        url="https://merchant.example.com/webhooks",
        secret="secret_abc",
        event_types={"payment.completed", "payment.refunded"},
        metadata={"merchant": "merch_001"},
    )
    print(f"Created: {sub1.subscription_id} -> {sub1.url}")
    print(f"  Events: {sub1.event_types}")

    sub2 = store.create(
        url="https://analytics.example.com/events",
        secret="secret_xyz",
        # No event_types = receives all events
    )
    print(f"Created: {sub2.subscription_id} -> {sub2.url} (all events)")

    sub3 = store.create(
        url="https://accounting.example.com/hooks",
        secret="secret_123",
        event_types={"payment.completed"},
    )
    print(f"Created: {sub3.subscription_id} -> {sub3.url}")

    # Find subscriptions for events
    print("\nSubscriptions for 'payment.completed':")
    for s in store.find_for_event("payment.completed"):
        print(f"  {s.subscription_id} -> {s.url}")

    print("\nSubscriptions for 'payment.refunded':")
    for s in store.find_for_event("payment.refunded"):
        print(f"  {s.subscription_id} -> {s.url}")

    print("\nSubscriptions for 'payment.failed':")
    for s in store.find_for_event("payment.failed"):
        print(f"  {s.subscription_id} -> {s.url}")

    # Deactivate a subscription
    store.deactivate(sub3.subscription_id)
    print(f"\nDeactivated {sub3.subscription_id}")
    print(f"Active subscriptions for 'payment.completed': "
          f"{len(store.find_for_event('payment.completed'))}")
