"""Daily reconciliation: match internal ledger records against external processor reports.

Compares internal transaction records with settlement reports from payment
processors to find discrepancies — missing transactions, amount mismatches,
and status mismatches. Uses configurable tolerance for amount comparisons
and ID normalization for fuzzy matching.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Optional


class DiscrepancyType(Enum):
    """Types of reconciliation discrepancies."""
    MISSING_INTERNAL = "missing_internal"    # In processor report but not in ledger
    MISSING_EXTERNAL = "missing_external"    # In ledger but not in processor report
    AMOUNT_MISMATCH = "amount_mismatch"
    STATUS_MISMATCH = "status_mismatch"


@dataclass
class InternalRecord:
    """A transaction record from the internal ledger.

    Attributes:
        transaction_id: Internal transaction identifier.
        amount: Transaction amount.
        status: Current status (authorized, captured, settled, etc.).
        currency: ISO 4217 currency code.
        timestamp: When the transaction was recorded.
    """
    transaction_id: str
    amount: Decimal
    status: str
    currency: str = "USD"
    timestamp: float = 0.0


@dataclass
class ExternalRecord:
    """A transaction record from the external processor's settlement report.

    Attributes:
        transaction_id: Processor's transaction identifier.
        amount: Settlement amount.
        status: Processor's status.
        currency: ISO 4217 currency code.
        settlement_date: Date of settlement.
    """
    transaction_id: str
    amount: Decimal
    status: str
    currency: str = "USD"
    settlement_date: str = ""


@dataclass
class Discrepancy:
    """A single reconciliation discrepancy.

    Attributes:
        discrepancy_type: The type of mismatch.
        transaction_id: The transaction involved.
        internal_value: Value from internal records (if available).
        external_value: Value from external records (if available).
        details: Human-readable description.
    """
    discrepancy_type: DiscrepancyType
    transaction_id: str
    internal_value: Optional[str] = None
    external_value: Optional[str] = None
    details: str = ""


@dataclass
class ReconciliationReport:
    """Summary of a reconciliation run.

    Attributes:
        report_date: The date being reconciled.
        total_internal: Number of internal records.
        total_external: Number of external records.
        matched: Number of fully matched records.
        discrepancies: List of found discrepancies.
        total_discrepancy_amount: Sum of amount mismatches.
        run_time_seconds: How long reconciliation took.
    """
    report_date: str
    total_internal: int = 0
    total_external: int = 0
    matched: int = 0
    discrepancies: list[Discrepancy] = field(default_factory=list)
    total_discrepancy_amount: Decimal = Decimal("0")
    run_time_seconds: float = 0.0

    @property
    def is_clean(self) -> bool:
        """Whether reconciliation found no discrepancies."""
        return len(self.discrepancies) == 0

    def summary(self) -> str:
        """Generate a human-readable summary."""
        status = "CLEAN" if self.is_clean else f"{len(self.discrepancies)} DISCREPANCIES"
        lines = [
            f"Reconciliation Report — {self.report_date}",
            f"  Status: {status}",
            f"  Internal records: {self.total_internal}",
            f"  External records: {self.total_external}",
            f"  Matched: {self.matched}",
            f"  Discrepancy amount: ${self.total_discrepancy_amount}",
            f"  Run time: {self.run_time_seconds:.3f}s",
        ]
        if self.discrepancies:
            lines.append("  Details:")
            for d in self.discrepancies:
                lines.append(f"    [{d.discrepancy_type.value}] {d.transaction_id}: "
                             f"{d.details}")
        return "\n".join(lines)


def _normalize_id(txn_id: str) -> str:
    """Normalize a transaction ID for matching.

    Strips whitespace, lowercases, and removes common prefixes
    that differ between internal and external systems.

    Args:
        txn_id: Raw transaction ID.

    Returns:
        Normalized ID string.
    """
    normalized = txn_id.strip().lower()
    for prefix in ("pay_", "txn_", "ref_", "ext_"):
        if normalized.startswith(prefix):
            normalized = normalized[len(prefix):]
    return normalized


class ReconciliationEngine:
    """Compares internal ledger records against external processor reports.

    Uses configurable amount tolerance for fuzzy matching (handles rounding
    differences) and ID normalization for cross-system matching.

    Attributes:
        amount_tolerance: Maximum allowed difference for amount matching.
    """

    def __init__(self, amount_tolerance: Decimal = Decimal("0.01")) -> None:
        self.amount_tolerance = amount_tolerance

    def reconcile(
        self, internal: list[InternalRecord], external: list[ExternalRecord],
        report_date: str = "",
    ) -> ReconciliationReport:
        """Run reconciliation between internal and external records.

        Args:
            internal: Records from the internal ledger.
            external: Records from the processor's settlement report.
            report_date: The date being reconciled.

        Returns:
            A reconciliation report with all findings.
        """
        start = time.time()
        report = ReconciliationReport(
            report_date=report_date or time.strftime("%Y-%m-%d"),
            total_internal=len(internal),
            total_external=len(external),
        )

        # Build lookup maps with normalized IDs
        internal_map: dict[str, InternalRecord] = {
            _normalize_id(r.transaction_id): r for r in internal
        }
        external_map: dict[str, ExternalRecord] = {
            _normalize_id(r.transaction_id): r for r in external
        }

        all_ids = set(internal_map.keys()) | set(external_map.keys())

        for norm_id in sorted(all_ids):
            int_rec = internal_map.get(norm_id)
            ext_rec = external_map.get(norm_id)

            if int_rec is None:
                report.discrepancies.append(Discrepancy(
                    discrepancy_type=DiscrepancyType.MISSING_INTERNAL,
                    transaction_id=ext_rec.transaction_id,  # type: ignore
                    external_value=str(ext_rec.amount),  # type: ignore
                    details=f"Found in processor report but not in ledger",
                ))
                continue

            if ext_rec is None:
                report.discrepancies.append(Discrepancy(
                    discrepancy_type=DiscrepancyType.MISSING_EXTERNAL,
                    transaction_id=int_rec.transaction_id,
                    internal_value=str(int_rec.amount),
                    details=f"Found in ledger but not in processor report",
                ))
                continue

            # Both exist — compare amounts and status
            amount_diff = abs(int_rec.amount - ext_rec.amount)
            if amount_diff > self.amount_tolerance:
                report.discrepancies.append(Discrepancy(
                    discrepancy_type=DiscrepancyType.AMOUNT_MISMATCH,
                    transaction_id=int_rec.transaction_id,
                    internal_value=str(int_rec.amount),
                    external_value=str(ext_rec.amount),
                    details=f"Amount differs by ${amount_diff}",
                ))
                report.total_discrepancy_amount += amount_diff
                continue

            if int_rec.status.lower() != ext_rec.status.lower():
                report.discrepancies.append(Discrepancy(
                    discrepancy_type=DiscrepancyType.STATUS_MISMATCH,
                    transaction_id=int_rec.transaction_id,
                    internal_value=int_rec.status,
                    external_value=ext_rec.status,
                    details=f"Status: internal={int_rec.status}, "
                            f"external={ext_rec.status}",
                ))
                continue

            report.matched += 1

        report.run_time_seconds = time.time() - start
        return report


if __name__ == "__main__":
    print("=== Reconciliation Engine Demo ===\n")

    internal_records = [
        InternalRecord("pay_001", Decimal("100.00"), "captured"),
        InternalRecord("pay_002", Decimal("250.50"), "captured"),
        InternalRecord("pay_003", Decimal("75.00"), "captured"),
        InternalRecord("pay_004", Decimal("500.00"), "authorized"),  # Not settled
    ]

    external_records = [
        ExternalRecord("ext_001", Decimal("100.00"), "captured", settlement_date="2024-01-15"),
        ExternalRecord("ext_002", Decimal("250.49"), "captured", settlement_date="2024-01-15"),
        ExternalRecord("ext_003", Decimal("75.00"), "declined", settlement_date="2024-01-15"),
        ExternalRecord("ext_005", Decimal("200.00"), "captured", settlement_date="2024-01-15"),
    ]

    engine = ReconciliationEngine(amount_tolerance=Decimal("0.02"))
    report = engine.reconcile(internal_records, external_records, "2024-01-15")

    print(report.summary())
    print(f"\nClean: {report.is_clean}")
