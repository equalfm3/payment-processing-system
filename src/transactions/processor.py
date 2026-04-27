"""External payment processor interface (simulated Visa/Mastercard).

Simulates communication with an external payment processor for
authorization, capture, void, and refund operations. In production,
this would wrap HTTP calls to Visa/Mastercard/Stripe APIs.
Includes configurable failure rates for testing resilience.
"""

from __future__ import annotations

import random
import time
import uuid
from dataclasses import dataclass
from enum import Enum
from decimal import Decimal
from typing import Optional


class ProcessorStatus(Enum):
    """Status returned by the payment processor."""
    AUTHORIZED = "authorized"
    CAPTURED = "captured"
    DECLINED = "declined"
    VOIDED = "voided"
    REFUNDED = "refunded"
    ERROR = "error"


@dataclass
class ProcessorResponse:
    """Response from the external payment processor.

    Attributes:
        status: The outcome of the operation.
        authorization_code: Code from the processor (for authorized/captured).
        processor_transaction_id: The processor's internal transaction ID.
        decline_reason: Reason for decline (if declined).
        amount: The processed amount.
        timestamp: When the processor responded.
        latency_ms: How long the processor took to respond.
    """
    status: ProcessorStatus
    authorization_code: str = ""
    processor_transaction_id: str = ""
    decline_reason: str = ""
    amount: Decimal = Decimal("0")
    timestamp: float = 0.0
    latency_ms: float = 0.0


class PaymentProcessor:
    """Simulated external payment processor.

    Provides authorize, capture, void, and refund operations with
    configurable failure and decline rates for testing.

    Attributes:
        processor_name: Name of the simulated processor.
        decline_rate: Probability of declining a transaction (0.0 to 1.0).
        error_rate: Probability of a processing error (0.0 to 1.0).
    """

    def __init__(
        self,
        processor_name: str = "SimulatedVisa",
        decline_rate: float = 0.05,
        error_rate: float = 0.02,
    ) -> None:
        self.processor_name = processor_name
        self.decline_rate = decline_rate
        self.error_rate = error_rate
        self._authorizations: dict[str, dict] = {}

    def authorize(self, amount: Decimal, card_token: str, currency: str = "USD") -> ProcessorResponse:
        """Request authorization for a payment amount.

        Args:
            amount: The amount to authorize.
            card_token: Tokenized card identifier.
            currency: ISO 4217 currency code.

        Returns:
            Processor response with authorization result.
        """
        start = time.time()
        proc_txn_id = f"proc_{uuid.uuid4().hex[:10]}"

        # Simulate processing
        if random.random() < self.error_rate:
            return ProcessorResponse(
                status=ProcessorStatus.ERROR,
                processor_transaction_id=proc_txn_id,
                amount=amount,
                timestamp=time.time(),
                latency_ms=(time.time() - start) * 1000,
            )

        if random.random() < self.decline_rate:
            reasons = [
                "insufficient_funds", "card_expired", "do_not_honor",
                "invalid_card", "suspected_fraud",
            ]
            return ProcessorResponse(
                status=ProcessorStatus.DECLINED,
                processor_transaction_id=proc_txn_id,
                decline_reason=random.choice(reasons),
                amount=amount,
                timestamp=time.time(),
                latency_ms=(time.time() - start) * 1000,
            )

        auth_code = f"AUTH_{uuid.uuid4().hex[:8].upper()}"
        self._authorizations[auth_code] = {
            "amount": amount, "card_token": card_token,
            "currency": currency, "proc_txn_id": proc_txn_id,
            "captured": False, "voided": False,
        }

        return ProcessorResponse(
            status=ProcessorStatus.AUTHORIZED,
            authorization_code=auth_code,
            processor_transaction_id=proc_txn_id,
            amount=amount,
            timestamp=time.time(),
            latency_ms=(time.time() - start) * 1000,
        )

    def capture(self, authorization_code: str, amount: Optional[Decimal] = None) -> ProcessorResponse:
        """Capture a previously authorized payment.

        Args:
            authorization_code: The authorization code from authorize().
            amount: Amount to capture (defaults to full authorized amount).

        Returns:
            Processor response with capture result.
        """
        start = time.time()
        auth = self._authorizations.get(authorization_code)

        if auth is None:
            return ProcessorResponse(
                status=ProcessorStatus.ERROR,
                timestamp=time.time(),
                latency_ms=(time.time() - start) * 1000,
            )

        if auth["voided"]:
            return ProcessorResponse(
                status=ProcessorStatus.ERROR,
                decline_reason="authorization_voided",
                timestamp=time.time(),
                latency_ms=(time.time() - start) * 1000,
            )

        capture_amount = amount or auth["amount"]
        auth["captured"] = True

        return ProcessorResponse(
            status=ProcessorStatus.CAPTURED,
            authorization_code=authorization_code,
            processor_transaction_id=auth["proc_txn_id"],
            amount=capture_amount,
            timestamp=time.time(),
            latency_ms=(time.time() - start) * 1000,
        )

    def void(self, authorization_code: str) -> ProcessorResponse:
        """Void a previously authorized payment (before capture).

        Args:
            authorization_code: The authorization code to void.

        Returns:
            Processor response with void result.
        """
        start = time.time()
        auth = self._authorizations.get(authorization_code)

        if auth is None:
            return ProcessorResponse(
                status=ProcessorStatus.ERROR,
                timestamp=time.time(),
                latency_ms=(time.time() - start) * 1000,
            )

        if auth["captured"]:
            return ProcessorResponse(
                status=ProcessorStatus.ERROR,
                decline_reason="already_captured",
                timestamp=time.time(),
                latency_ms=(time.time() - start) * 1000,
            )

        auth["voided"] = True
        return ProcessorResponse(
            status=ProcessorStatus.VOIDED,
            authorization_code=authorization_code,
            processor_transaction_id=auth["proc_txn_id"],
            amount=auth["amount"],
            timestamp=time.time(),
            latency_ms=(time.time() - start) * 1000,
        )

    def refund(self, processor_transaction_id: str, amount: Decimal) -> ProcessorResponse:
        """Refund a captured payment.

        Args:
            processor_transaction_id: The processor's transaction ID.
            amount: Amount to refund.

        Returns:
            Processor response with refund result.
        """
        start = time.time()
        return ProcessorResponse(
            status=ProcessorStatus.REFUNDED,
            processor_transaction_id=processor_transaction_id,
            amount=amount,
            timestamp=time.time(),
            latency_ms=(time.time() - start) * 1000,
        )


if __name__ == "__main__":
    print("=== Payment Processor Demo ===\n")

    processor = PaymentProcessor(decline_rate=0.0, error_rate=0.0)

    # Authorize
    auth_resp = processor.authorize(Decimal("99.99"), "card_tok_abc")
    print(f"Authorize: {auth_resp.status.value}")
    print(f"  Auth code: {auth_resp.authorization_code}")
    print(f"  Processor txn: {auth_resp.processor_transaction_id}")

    # Capture
    cap_resp = processor.capture(auth_resp.authorization_code)
    print(f"\nCapture: {cap_resp.status.value}")
    print(f"  Amount: ${cap_resp.amount}")

    # Refund
    ref_resp = processor.refund(auth_resp.processor_transaction_id, Decimal("50.00"))
    print(f"\nPartial refund: {ref_resp.status.value}")
    print(f"  Amount: ${ref_resp.amount}")

    # Authorize and void
    auth2 = processor.authorize(Decimal("200.00"), "card_tok_xyz")
    print(f"\nAuthorize #2: {auth2.status.value}")
    void_resp = processor.void(auth2.authorization_code)
    print(f"Void: {void_resp.status.value}")

    # Try to capture voided auth
    cap2 = processor.capture(auth2.authorization_code)
    print(f"Capture voided: {cap2.status.value} ({cap2.decline_reason})")

    # Simulate with failures
    print("\n--- With 100% decline rate ---")
    failing = PaymentProcessor(decline_rate=1.0)
    resp = failing.authorize(Decimal("100.00"), "card_tok_test")
    print(f"Authorize: {resp.status.value} ({resp.decline_reason})")
