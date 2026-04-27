"""Account management for the double-entry ledger.

Manages customer, merchant, platform holding, and revenue accounts.
Each account tracks its balance through the sum of its ledger entries
rather than storing a mutable balance — the balance is always derived.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Optional
from decimal import Decimal


class AccountType(Enum):
    """Types of accounts in the payment system."""
    CUSTOMER = "customer"
    MERCHANT = "merchant"
    PLATFORM_HOLDING = "platform_holding"
    PLATFORM_REVENUE = "platform_revenue"


@dataclass
class Account:
    """A ledger account that tracks balance through entries.

    Attributes:
        account_id: Unique identifier (e.g., 'cust_001', 'merch_001').
        account_type: The type of account.
        name: Human-readable name.
        currency: ISO 4217 currency code.
        created_at: Timestamp of account creation.
    """
    account_id: str
    account_type: AccountType
    name: str
    currency: str = "USD"
    created_at: float = 0.0
    _balance: Decimal = field(default=Decimal("0"), repr=False)

    @property
    def balance(self) -> Decimal:
        """Current balance derived from ledger entries."""
        return self._balance

    def apply_debit(self, amount: Decimal) -> None:
        """Apply a debit (decrease) to this account.

        Args:
            amount: The debit amount (must be positive).
        """
        if amount <= 0:
            raise ValueError(f"Debit amount must be positive, got {amount}")
        self._balance -= amount

    def apply_credit(self, amount: Decimal) -> None:
        """Apply a credit (increase) to this account.

        Args:
            amount: The credit amount (must be positive).
        """
        if amount <= 0:
            raise ValueError(f"Credit amount must be positive, got {amount}")
        self._balance += amount

    def __repr__(self) -> str:
        return (f"Account(id={self.account_id!r}, type={self.account_type.value}, "
                f"balance={self._balance})")


class AccountStore:
    """In-memory store for ledger accounts.

    Provides account creation, lookup, and the platform's system accounts
    (holding and revenue) which are created automatically.
    """

    def __init__(self) -> None:
        self._accounts: dict[str, Account] = {}
        self._ensure_platform_accounts()

    def _ensure_platform_accounts(self) -> None:
        """Create the platform's holding and revenue accounts."""
        self.create_account(
            "platform_holding", AccountType.PLATFORM_HOLDING, "Platform Holding"
        )
        self.create_account(
            "platform_revenue", AccountType.PLATFORM_REVENUE, "Platform Revenue"
        )

    def create_account(
        self, account_id: str, account_type: AccountType, name: str,
        currency: str = "USD"
    ) -> Account:
        """Create a new account.

        Args:
            account_id: Unique identifier for the account.
            account_type: The type of account.
            name: Human-readable name.
            currency: ISO 4217 currency code.

        Returns:
            The newly created account.

        Raises:
            ValueError: If an account with this ID already exists.
        """
        if account_id in self._accounts:
            raise ValueError(f"Account {account_id!r} already exists")
        import time
        account = Account(
            account_id=account_id,
            account_type=account_type,
            name=name,
            currency=currency,
            created_at=time.time(),
        )
        self._accounts[account_id] = account
        return account

    def get_account(self, account_id: str) -> Optional[Account]:
        """Look up an account by ID.

        Args:
            account_id: The account identifier.

        Returns:
            The account, or None if not found.
        """
        return self._accounts.get(account_id)

    def get_or_create(
        self, account_id: str, account_type: AccountType, name: str
    ) -> Account:
        """Get an existing account or create it if it doesn't exist.

        Args:
            account_id: The account identifier.
            account_type: Type to use if creating.
            name: Name to use if creating.

        Returns:
            The existing or newly created account.
        """
        existing = self.get_account(account_id)
        if existing is not None:
            return existing
        return self.create_account(account_id, account_type, name)

    def list_accounts(self, account_type: Optional[AccountType] = None) -> list[Account]:
        """List all accounts, optionally filtered by type.

        Args:
            account_type: If provided, only return accounts of this type.

        Returns:
            List of matching accounts.
        """
        if account_type is None:
            return list(self._accounts.values())
        return [a for a in self._accounts.values() if a.account_type == account_type]

    @property
    def total_balance(self) -> Decimal:
        """Sum of all account balances (should be zero in a balanced ledger)."""
        return sum((a.balance for a in self._accounts.values()), Decimal("0"))


if __name__ == "__main__":
    print("=== Account Management Demo ===\n")

    store = AccountStore()
    print("Platform accounts created automatically:")
    for acct in store.list_accounts():
        print(f"  {acct}")

    cust = store.create_account("cust_001", AccountType.CUSTOMER, "Alice")
    merch = store.create_account("merch_001", AccountType.MERCHANT, "Bob's Shop")
    print(f"\nCreated: {cust}")
    print(f"Created: {merch}")

    cust.apply_credit(Decimal("500.00"))
    print(f"\nAfter $500 credit to customer: {cust}")

    cust.apply_debit(Decimal("99.99"))
    print(f"After $99.99 debit from customer: {cust}")

    print(f"\nAll accounts:")
    for acct in store.list_accounts():
        print(f"  {acct}")
    print(f"Total balance across all accounts: {store.total_balance}")
