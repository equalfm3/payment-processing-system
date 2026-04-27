"""Feature extraction for fraud scoring.

Extracts transaction features from raw payment data and customer history.
Features include amount statistics, velocity metrics, geographic signals,
and device fingerprinting. These features feed into both the rule engine
and the ML scoring model.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Optional


@dataclass
class TransactionFeatures:
    """Extracted features for a single transaction.

    Attributes:
        amount: Transaction amount.
        currency: ISO 4217 currency code.
        customer_id: Customer identifier.
        merchant_id: Merchant identifier.
        country: Two-letter country code.
        timestamp: Transaction timestamp.
        amount_mean: Customer's historical average transaction amount.
        amount_std: Standard deviation of customer's transaction amounts.
        amount_zscore: How many std devs this amount is from the mean.
        velocity_1h: Number of transactions in the last hour.
        velocity_24h: Number of transactions in the last 24 hours.
        distinct_countries_24h: Number of distinct countries in 24h.
        is_new_device: Whether the device fingerprint is new.
        is_blocklisted_card: Whether the card is on a blocklist.
        hour_of_day: Hour of the transaction (0-23).
        is_weekend: Whether the transaction is on a weekend.
    """
    amount: Decimal
    currency: str = "USD"
    customer_id: str = ""
    merchant_id: str = ""
    country: str = "US"
    timestamp: float = 0.0
    amount_mean: Decimal = Decimal("0")
    amount_std: Decimal = Decimal("0")
    amount_zscore: float = 0.0
    velocity_1h: int = 0
    velocity_24h: int = 0
    distinct_countries_24h: int = 1
    is_new_device: bool = False
    is_blocklisted_card: bool = False
    hour_of_day: int = 12
    is_weekend: bool = False

    def to_vector(self) -> list[float]:
        """Convert features to a numeric vector for ML scoring.

        Returns:
            List of float values representing the feature vector.
        """
        return [
            float(self.amount),
            self.amount_zscore,
            float(self.velocity_1h),
            float(self.velocity_24h),
            float(self.distinct_countries_24h),
            1.0 if self.is_new_device else 0.0,
            1.0 if self.is_blocklisted_card else 0.0,
            float(self.hour_of_day) / 24.0,
            1.0 if self.is_weekend else 0.0,
        ]


@dataclass
class TransactionRecord:
    """A historical transaction for building customer profiles.

    Attributes:
        amount: Transaction amount.
        country: Country code.
        timestamp: When the transaction occurred.
        device_fingerprint: Device identifier hash.
    """
    amount: Decimal
    country: str = "US"
    timestamp: float = 0.0
    device_fingerprint: str = ""


class FeatureExtractor:
    """Extracts fraud-relevant features from transaction data and history.

    Maintains per-customer transaction history to compute velocity,
    amount statistics, and geographic diversity signals.
    """

    def __init__(self) -> None:
        self._history: dict[str, list[TransactionRecord]] = {}
        self._blocklist: set[str] = set()
        self._known_devices: dict[str, set[str]] = {}

    def add_to_history(
        self, customer_id: str, record: TransactionRecord
    ) -> None:
        """Add a transaction to a customer's history.

        Args:
            customer_id: The customer identifier.
            record: The transaction record to add.
        """
        self._history.setdefault(customer_id, []).append(record)
        if record.device_fingerprint:
            self._known_devices.setdefault(customer_id, set()).add(
                record.device_fingerprint
            )

    def add_to_blocklist(self, card_hash: str) -> None:
        """Add a card hash to the blocklist.

        Args:
            card_hash: Hash of the compromised card number.
        """
        self._blocklist.add(card_hash)

    def extract(
        self, amount: Decimal, customer_id: str, merchant_id: str = "",
        country: str = "US", device_fingerprint: str = "",
        card_hash: str = "", currency: str = "USD",
    ) -> TransactionFeatures:
        """Extract features for a transaction.

        Args:
            amount: Transaction amount.
            customer_id: Customer identifier.
            merchant_id: Merchant identifier.
            country: Two-letter country code.
            device_fingerprint: Device identifier hash.
            card_hash: Hash of the card number.
            currency: ISO 4217 currency code.

        Returns:
            Extracted features ready for scoring.
        """
        now = time.time()
        history = self._history.get(customer_id, [])

        # Amount statistics
        amounts = [float(r.amount) for r in history]
        if len(amounts) >= 2:
            mean = sum(amounts) / len(amounts)
            variance = sum((a - mean) ** 2 for a in amounts) / len(amounts)
            std = math.sqrt(variance) if variance > 0 else 1.0
            zscore = (float(amount) - mean) / std
        elif len(amounts) == 1:
            mean = amounts[0]
            std = max(mean * 0.5, 1.0)
            zscore = (float(amount) - mean) / std
        else:
            mean, std, zscore = float(amount), 1.0, 0.0

        # Velocity
        one_hour_ago = now - 3600
        one_day_ago = now - 86400
        velocity_1h = sum(1 for r in history if r.timestamp > one_hour_ago)
        velocity_24h = sum(1 for r in history if r.timestamp > one_day_ago)

        # Geographic diversity
        recent_countries = {
            r.country for r in history if r.timestamp > one_day_ago
        }
        recent_countries.add(country)

        # Device check
        known = self._known_devices.get(customer_id, set())
        is_new_device = bool(device_fingerprint and device_fingerprint not in known)

        # Time features
        local_time = time.localtime(now)
        hour_of_day = local_time.tm_hour
        is_weekend = local_time.tm_wday >= 5

        return TransactionFeatures(
            amount=amount,
            currency=currency,
            customer_id=customer_id,
            merchant_id=merchant_id,
            country=country,
            timestamp=now,
            amount_mean=Decimal(str(round(mean, 2))),
            amount_std=Decimal(str(round(std, 2))),
            amount_zscore=round(zscore, 4),
            velocity_1h=velocity_1h,
            velocity_24h=velocity_24h,
            distinct_countries_24h=len(recent_countries),
            is_new_device=is_new_device,
            is_blocklisted_card=card_hash in self._blocklist,
            hour_of_day=hour_of_day,
            is_weekend=is_weekend,
        )


if __name__ == "__main__":
    print("=== Feature Extraction Demo ===\n")

    extractor = FeatureExtractor()

    # Build customer history
    now = time.time()
    for i in range(10):
        extractor.add_to_history("cust_001", TransactionRecord(
            amount=Decimal(str(50 + i * 10)),
            country="US",
            timestamp=now - (i * 7200),
            device_fingerprint="device_abc",
        ))

    # Extract features for a normal transaction
    features = extractor.extract(
        amount=Decimal("75.00"), customer_id="cust_001",
        merchant_id="merch_001", country="US",
        device_fingerprint="device_abc",
    )
    print(f"Normal transaction features:")
    print(f"  Amount: ${features.amount}, Z-score: {features.amount_zscore:.2f}")
    print(f"  Velocity 1h: {features.velocity_1h}, 24h: {features.velocity_24h}")
    print(f"  New device: {features.is_new_device}")
    print(f"  Feature vector: {features.to_vector()}")

    # Extract features for a suspicious transaction
    features_sus = extractor.extract(
        amount=Decimal("5000.00"), customer_id="cust_001",
        merchant_id="merch_999", country="RU",
        device_fingerprint="device_unknown",
    )
    print(f"\nSuspicious transaction features:")
    print(f"  Amount: ${features_sus.amount}, Z-score: {features_sus.amount_zscore:.2f}")
    print(f"  Countries in 24h: {features_sus.distinct_countries_24h}")
    print(f"  New device: {features_sus.is_new_device}")

    # Blocklisted card
    extractor.add_to_blocklist("card_compromised_hash")
    features_block = extractor.extract(
        amount=Decimal("100.00"), customer_id="cust_002",
        card_hash="card_compromised_hash",
    )
    print(f"\nBlocklisted card: {features_block.is_blocklisted_card}")
