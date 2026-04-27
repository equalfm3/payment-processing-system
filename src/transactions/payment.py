"""Payment intent creation, authorization, capture, and refund.

The PaymentEngine orchestrates the full payment lifecycle: idempotency
checking, fraud scoring, ledger recording, processor communication,
and webhook dispatch. This is the main entry point for processing
payments through the system.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Optional

from .idempotency import IdempotencyStore
from .processor import PaymentProcessor, ProcessorStatus
from ..fraud.scoring import FraudScorer, FraudAction, FraudDecision
from ..ledger.accounts import AccountStore, AccountType
from ..ledger.entries import Ledger
from ..webhooks.dispatcher import WebhookDispatcher
from ..webhooks.subscriptions import SubscriptionStore


class PaymentStatus(Enum):
    """Status of a payment intent."""
    CREATED = "created"
    FRAUD_CHECK = "fraud_check"
    AUTHORIZED = "authorized"
    CAPTURED = "captured"
    DECLINED = "declined"
    VOIDED = "voided"
    REFUNDED = "refunded"
    FAILED = "failed"


@dataclass
class PaymentIntent:
    """A payment intent tracking the full lifecycle."""
    payment_id: str
    idempotency_key: str
    amount: Decimal
    currency: str
    customer_id: str
    merchant_id: str
    status: PaymentStatus = PaymentStatus.CREATED
    fraud_decision: Optional[FraudDecision] = None
    authorization_code: str = ""
    processor_transaction_id: str = ""
    fee: Decimal = Decimal("0")
    created_at: float = 0.0
    updated_at: float = 0.0
    decline_reason: str = ""


class PaymentEngine:
    """Orchestrates the full payment processing pipeline.

    Coordinates idempotency, fraud scoring, ledger recording,
    processor communication, and webhook dispatch.
    """

    def __init__(self, fee_rate: Decimal = Decimal("0.029")) -> None:
        self.fee_rate = fee_rate
        self._idempotency = IdempotencyStore()
        self._fraud_scorer = FraudScorer()
        self._account_store = AccountStore()
        self._ledger = Ledger(self._account_store)
        self._processor = PaymentProcessor(decline_rate=0.0, error_rate=0.0)
        self._webhook_store = SubscriptionStore()
        self._webhook_dispatcher = WebhookDispatcher(self._webhook_store)
        self._payments: dict[str, PaymentIntent] = {}

    @property
    def ledger(self) -> Ledger:
        """Access the ledger for inspection."""
        return self._ledger

    @property
    def account_store(self) -> AccountStore:
        """Access the account store."""
        return self._account_store

    @property
    def webhook_store(self) -> SubscriptionStore:
        """Access webhook subscriptions."""
        return self._webhook_store

    @property
    def fraud_scorer(self) -> FraudScorer:
        """Access the fraud scorer for configuration."""
        return self._fraud_scorer

    def process_payment(
        self, amount: Decimal, currency: str, customer_id: str,
        merchant_id: str, idempotency_key: str,
        card_token: str = "card_default", country: str = "US",
    ) -> PaymentIntent:
        """Process a payment through the full pipeline.

        Steps: idempotency check, account setup, fraud scoring,
        processor authorization/capture, ledger recording, webhooks.

        Args:
            amount: Payment amount.
            currency: ISO 4217 currency code.
            customer_id: Customer identifier.
            merchant_id: Merchant identifier.
            idempotency_key: Client-provided idempotency key.
            card_token: Tokenized card identifier.
            country: Two-letter country code.

        Returns:
            The payment intent with final status.
        """
        # Step 1: Idempotency check
        acquired, entry = self._idempotency.try_acquire(idempotency_key)
        if not acquired and entry is not None:
            if entry.response is not None:
                return entry.response
            # In progress by another request — return existing
            existing = self._payments.get(entry.key)
            if existing:
                return existing

        # Create payment intent
        payment = PaymentIntent(
            payment_id=f"pi_{uuid.uuid4().hex[:10]}",
            idempotency_key=idempotency_key,
            amount=amount,
            currency=currency,
            customer_id=customer_id,
            merchant_id=merchant_id,
            fee=Decimal(str(round(float(amount) * float(self.fee_rate), 2))),
            created_at=time.time(),
            updated_at=time.time(),
        )
        self._payments[payment.payment_id] = payment

        # Step 2: Ensure accounts exist
        self._account_store.get_or_create(
            customer_id, AccountType.CUSTOMER, f"Customer {customer_id}"
        )
        self._account_store.get_or_create(
            merchant_id, AccountType.MERCHANT, f"Merchant {merchant_id}"
        )
        # Give customer sufficient balance for the payment
        cust_acct = self._account_store.get_account(customer_id)
        if cust_acct and cust_acct.balance < amount:
            cust_acct.apply_credit(amount)

        # Step 3: Fraud scoring
        payment.status = PaymentStatus.FRAUD_CHECK
        fraud_decision = self._fraud_scorer.score_transaction(
            amount=amount, customer_id=customer_id,
            merchant_id=merchant_id, country=country,
        )
        payment.fraud_decision = fraud_decision

        if fraud_decision.action == FraudAction.DECLINE:
            payment.status = PaymentStatus.DECLINED
            payment.decline_reason = f"Fraud score {fraud_decision.score:.3f}"
            payment.updated_at = time.time()
            self._idempotency.complete(idempotency_key, payment)
            self._dispatch_event("payment.declined", payment)
            return payment

        # Step 4: Authorize with processor
        auth_resp = self._processor.authorize(amount, card_token, currency)

        if auth_resp.status == ProcessorStatus.DECLINED:
            payment.status = PaymentStatus.DECLINED
            payment.decline_reason = auth_resp.decline_reason
            payment.updated_at = time.time()
            self._idempotency.complete(idempotency_key, payment)
            self._dispatch_event("payment.declined", payment)
            return payment

        if auth_resp.status == ProcessorStatus.ERROR:
            payment.status = PaymentStatus.FAILED
            payment.updated_at = time.time()
            self._idempotency.fail(idempotency_key)
            return payment

        payment.authorization_code = auth_resp.authorization_code
        payment.processor_transaction_id = auth_resp.processor_transaction_id
        payment.status = PaymentStatus.AUTHORIZED

        # Step 5: Record ledger entries and capture
        self._ledger.record_payment(
            customer_id, merchant_id, amount, payment.fee, payment.payment_id,
        )

        cap_resp = self._processor.capture(auth_resp.authorization_code)
        if cap_resp.status == ProcessorStatus.CAPTURED:
            payment.status = PaymentStatus.CAPTURED
        else:
            payment.status = PaymentStatus.FAILED

        payment.updated_at = time.time()
        self._idempotency.complete(idempotency_key, payment)

        # Step 6: Dispatch webhooks
        if payment.status == PaymentStatus.CAPTURED:
            self._dispatch_event("payment.completed", payment)

        return payment

    def refund_payment(self, payment_id: str, reason: str = "") -> PaymentIntent:
        """Refund a captured payment.

        Args:
            payment_id: The payment to refund.
            reason: Reason for the refund.

        Returns:
            The updated payment intent.
        """
        payment = self._payments.get(payment_id)
        if payment is None:
            raise ValueError(f"Payment {payment_id!r} not found")
        if payment.status != PaymentStatus.CAPTURED:
            raise ValueError(f"Cannot refund payment in {payment.status.value} state")

        # Reverse ledger entries
        txn_id = f"pay_{payment.payment_id}"
        self._ledger.reverse_transaction(txn_id, reason)

        # Refund via processor
        self._processor.refund(
            payment.processor_transaction_id, payment.amount
        )

        payment.status = PaymentStatus.REFUNDED
        payment.updated_at = time.time()

        self._dispatch_event("payment.refunded", payment)
        return payment

    def _dispatch_event(self, event_type: str, payment: PaymentIntent) -> None:
        """Dispatch a webhook event for a payment."""
        self._webhook_dispatcher.dispatch(event_type, {
            "payment_id": payment.payment_id,
            "amount": str(payment.amount),
            "currency": payment.currency,
            "status": payment.status.value,
            "customer_id": payment.customer_id,
            "merchant_id": payment.merchant_id,
        })

    def get_payment(self, payment_id: str) -> Optional[PaymentIntent]:
        """Look up a payment by ID."""
        return self._payments.get(payment_id)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Process a payment")
    parser.add_argument("--amount", type=float, default=99.99)
    parser.add_argument("--currency", default="USD")
    parser.add_argument("--customer", default="cust_001")
    parser.add_argument("--merchant", default="merch_001")
    parser.add_argument("--key", default="key_demo_001")
    args = parser.parse_args()

    print("=== Payment Processing Demo ===\n")
    engine = PaymentEngine()
    engine.webhook_store.create(
        url="https://merchant.example.com/webhooks", secret="demo_secret",
        event_types={"payment.completed", "payment.refunded"},
    )

    payment = engine.process_payment(
        amount=Decimal(str(args.amount)), currency=args.currency,
        customer_id=args.customer, merchant_id=args.merchant,
        idempotency_key=args.key,
    )
    print(f"Payment: {payment.payment_id}")
    print(f"  Status: {payment.status.value}, Amount: ${payment.amount} {payment.currency}")
    print(f"  Fee: ${payment.fee}")
    if payment.fraud_decision:
        print(f"  Fraud: {payment.fraud_decision.score:.3f} ({payment.fraud_decision.action.value})")

    # Idempotent retry
    retry = engine.process_payment(
        amount=Decimal(str(args.amount)), currency=args.currency,
        customer_id=args.customer, merchant_id=args.merchant,
        idempotency_key=args.key,
    )
    print(f"\nIdempotent retry same payment: {retry.payment_id == payment.payment_id}")

    # Refund and ledger
    refunded = engine.refund_payment(payment.payment_id, "Customer request")
    print(f"Refund: {refunded.status.value}")
    print(f"Ledger balanced: {engine.ledger.total_debits == engine.ledger.total_credits}")
    for acct in engine.account_store.list_accounts():
        print(f"  {acct.name}: ${acct.balance}")
