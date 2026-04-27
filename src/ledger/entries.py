"""Double-entry bookkeeping: debit/credit pairs, reversals, balance verification.

Every movement of money is recorded as two entries — a debit from one account
and a credit to another. The fundamental invariant: sum of all debits equals
sum of all credits at all times. Entries are append-only; corrections are
made by adding reversal entries.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Optional

from .accounts import Account, AccountStore


class EntryType(Enum):
    """Type of ledger entry."""
    DEBIT = "debit"
    CREDIT = "credit"


@dataclass
class LedgerEntry:
    """A single entry in the double-entry ledger.

    Attributes:
        entry_id: Unique identifier for this entry.
        transaction_id: Groups debit/credit pairs for the same transaction.
        account_id: The account this entry affects.
        entry_type: Whether this is a debit or credit.
        amount: The entry amount (always positive).
        description: Human-readable description.
        timestamp: When the entry was created.
        is_reversal: Whether this entry reverses a previous one.
        reverses_entry_id: If a reversal, the ID of the reversed entry.
    """
    entry_id: str
    transaction_id: str
    account_id: str
    entry_type: EntryType
    amount: Decimal
    description: str = ""
    timestamp: float = 0.0
    is_reversal: bool = False
    reverses_entry_id: Optional[str] = None


class Ledger:
    """Append-only double-entry ledger with balance invariant enforcement.

    All mutations create balanced debit/credit pairs. The ledger verifies
    the fundamental accounting equation after every transaction.
    """

    def __init__(self, account_store: AccountStore) -> None:
        self._entries: list[LedgerEntry] = []
        self._account_store = account_store
        self._entries_by_txn: dict[str, list[LedgerEntry]] = {}

    @property
    def entries(self) -> list[LedgerEntry]:
        """All ledger entries in chronological order."""
        return list(self._entries)

    def _make_entry(
        self, txn_id: str, account_id: str, entry_type: EntryType,
        amount: Decimal, description: str, is_reversal: bool = False,
        reverses_entry_id: Optional[str] = None,
    ) -> LedgerEntry:
        """Create a ledger entry and apply it to the account."""
        entry = LedgerEntry(
            entry_id=str(uuid.uuid4())[:12],
            transaction_id=txn_id,
            account_id=account_id,
            entry_type=entry_type,
            amount=amount,
            description=description,
            timestamp=time.time(),
            is_reversal=is_reversal,
            reverses_entry_id=reverses_entry_id,
        )
        account = self._account_store.get_account(account_id)
        if account is None:
            raise ValueError(f"Account {account_id!r} not found")
        if entry_type == EntryType.DEBIT:
            account.apply_debit(amount)
        else:
            account.apply_credit(amount)
        return entry

    def record_transfer(
        self, from_account_id: str, to_account_id: str, amount: Decimal,
        description: str = "", transaction_id: Optional[str] = None,
    ) -> str:
        """Record a balanced transfer between two accounts.

        Args:
            from_account_id: Account to debit.
            to_account_id: Account to credit.
            amount: Transfer amount (must be positive).
            description: Human-readable description.
            transaction_id: Optional transaction ID (auto-generated if None).

        Returns:
            The transaction ID for this transfer.
        """
        if amount <= 0:
            raise ValueError(f"Transfer amount must be positive, got {amount}")

        txn_id = transaction_id or f"txn_{uuid.uuid4().hex[:10]}"

        debit_entry = self._make_entry(
            txn_id, from_account_id, EntryType.DEBIT, amount,
            f"Transfer to {to_account_id}: {description}",
        )
        credit_entry = self._make_entry(
            txn_id, to_account_id, EntryType.CREDIT, amount,
            f"Transfer from {from_account_id}: {description}",
        )

        self._entries.extend([debit_entry, credit_entry])
        self._entries_by_txn.setdefault(txn_id, []).extend([debit_entry, credit_entry])

        self._verify_invariant()
        return txn_id

    def record_payment(
        self, customer_id: str, merchant_id: str, amount: Decimal,
        fee: Decimal, payment_id: str,
    ) -> str:
        """Record a payment: customer -> holding -> merchant, with fee extraction.

        Args:
            customer_id: Customer account ID.
            merchant_id: Merchant account ID.
            amount: Total payment amount.
            fee: Platform fee amount.
            payment_id: The payment identifier.

        Returns:
            The transaction ID.
        """
        if fee > amount:
            raise ValueError(f"Fee {fee} exceeds payment amount {amount}")

        txn_id = f"pay_{payment_id}"
        entries: list[LedgerEntry] = []

        # Step 1: Customer -> Platform Holding
        entries.append(self._make_entry(
            txn_id, customer_id, EntryType.DEBIT, amount,
            f"Payment {payment_id} to {merchant_id}",
        ))
        entries.append(self._make_entry(
            txn_id, "platform_holding", EntryType.CREDIT, amount,
            f"Holding for payment {payment_id}",
        ))

        # Step 2: Platform Holding -> Merchant (net of fee)
        net_amount = amount - fee
        if net_amount > 0:
            entries.append(self._make_entry(
                txn_id, "platform_holding", EntryType.DEBIT, net_amount,
                f"Settlement to {merchant_id} for {payment_id}",
            ))
            entries.append(self._make_entry(
                txn_id, merchant_id, EntryType.CREDIT, net_amount,
                f"Settlement from payment {payment_id}",
            ))

        # Step 3: Fee extraction
        if fee > 0:
            entries.append(self._make_entry(
                txn_id, "platform_holding", EntryType.DEBIT, fee,
                f"Fee for payment {payment_id}",
            ))
            entries.append(self._make_entry(
                txn_id, "platform_revenue", EntryType.CREDIT, fee,
                f"Fee revenue from {payment_id}",
            ))

        self._entries.extend(entries)
        self._entries_by_txn.setdefault(txn_id, []).extend(entries)
        self._verify_invariant()
        return txn_id

    def reverse_transaction(self, transaction_id: str, reason: str = "") -> str:
        """Reverse all entries for a transaction by creating opposite entries."""
        original = self._entries_by_txn.get(transaction_id)
        if not original:
            raise ValueError(f"Transaction {transaction_id!r} not found")

        reversal_id = f"rev_{transaction_id}"
        reversal_entries: list[LedgerEntry] = []

        for entry in original:
            reversed_type = (
                EntryType.CREDIT if entry.entry_type == EntryType.DEBIT
                else EntryType.DEBIT
            )
            rev_entry = self._make_entry(
                reversal_id, entry.account_id, reversed_type, entry.amount,
                f"Reversal of {entry.entry_id}: {reason}",
                is_reversal=True, reverses_entry_id=entry.entry_id,
            )
            reversal_entries.append(rev_entry)

        self._entries.extend(reversal_entries)
        self._entries_by_txn[reversal_id] = reversal_entries
        self._verify_invariant()
        return reversal_id

    def _verify_invariant(self) -> None:
        """Verify that total debits equal total credits."""
        total_debits = sum(
            e.amount for e in self._entries if e.entry_type == EntryType.DEBIT
        )
        total_credits = sum(
            e.amount for e in self._entries if e.entry_type == EntryType.CREDIT
        )
        if total_debits != total_credits:
            raise AssertionError(
                f"Double-entry invariant violated: debits={total_debits}, "
                f"credits={total_credits}"
            )

    def get_entries_for_account(self, account_id: str) -> list[LedgerEntry]:
        """Get all entries for a specific account."""
        return [e for e in self._entries if e.account_id == account_id]

    def get_transaction_entries(self, transaction_id: str) -> list[LedgerEntry]:
        """Get all entries for a specific transaction."""
        return list(self._entries_by_txn.get(transaction_id, []))

    @property
    def total_debits(self) -> Decimal:
        """Sum of all debit amounts."""
        return sum(
            (e.amount for e in self._entries if e.entry_type == EntryType.DEBIT),
            Decimal("0"),
        )

    @property
    def total_credits(self) -> Decimal:
        """Sum of all credit amounts."""
        return sum(
            (e.amount for e in self._entries if e.entry_type == EntryType.CREDIT),
            Decimal("0"),
        )


if __name__ == "__main__":
    from .accounts import AccountStore, AccountType

    print("=== Double-Entry Ledger Demo ===\n")

    store = AccountStore()
    store.create_account("cust_001", AccountType.CUSTOMER, "Alice")
    store.create_account("merch_001", AccountType.MERCHANT, "Bob's Shop")

    # Give Alice a starting balance
    store.get_account("cust_001").apply_credit(Decimal("1000.00"))  # type: ignore

    ledger = Ledger(store)

    # Record a payment: Alice pays $100 to Bob, $3 fee
    txn_id = ledger.record_payment(
        "cust_001", "merch_001", Decimal("100.00"), Decimal("3.00"), "pay_001"
    )
    print(f"Payment recorded: {txn_id}")
    print(f"  Debits: {ledger.total_debits}, Credits: {ledger.total_credits}")
    print(f"  Balanced: {ledger.total_debits == ledger.total_credits}")

    print("\nLedger entries:")
    for entry in ledger.entries:
        print(f"  [{entry.entry_type.value:6s}] {entry.account_id:20s} "
              f"${entry.amount:>8} — {entry.description}")

    print("\nAccount balances:")
    for acct in store.list_accounts():
        print(f"  {acct.name:20s} ({acct.account_id}): ${acct.balance}")

    # Reverse the payment
    rev_id = ledger.reverse_transaction(txn_id, "Customer requested refund")
    print(f"\nReversed: {rev_id}")
    print(f"  Debits: {ledger.total_debits}, Credits: {ledger.total_credits}")

    print("\nFinal balances:")
    for acct in store.list_accounts():
        print(f"  {acct.name:20s}: ${acct.balance}")
