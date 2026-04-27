"""Rule engine for fraud detection.

Evaluates transactions against configurable rules: velocity checks,
amount anomaly detection, geographic diversity, and blocklist matching.
Each rule produces a score contribution and an explanation, enabling
both automated decisions and human review of flagged transactions.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

from .features import TransactionFeatures


@dataclass
class RuleResult:
    """Result of evaluating a single fraud rule.

    Attributes:
        rule_name: Identifier for the rule.
        triggered: Whether the rule was triggered.
        score: Score contribution (0.0 to 1.0).
        explanation: Human-readable explanation of why the rule fired.
    """
    rule_name: str
    triggered: bool
    score: float = 0.0
    explanation: str = ""


@dataclass
class RuleConfig:
    """Configuration for a fraud detection rule.

    Attributes:
        name: Rule identifier.
        description: What this rule checks.
        weight: How much this rule contributes to the final score.
        enabled: Whether the rule is active.
    """
    name: str
    description: str
    weight: float = 1.0
    enabled: bool = True


class RuleEngine:
    """Evaluates transactions against a set of configurable fraud rules.

    Rules are functions that take TransactionFeatures and return a RuleResult.
    The engine runs all enabled rules and aggregates their scores.

    Attributes:
        velocity_threshold_1h: Max transactions per hour before flagging.
        velocity_threshold_24h: Max transactions per 24h before flagging.
        amount_zscore_threshold: Z-score threshold for amount anomaly.
        country_diversity_threshold: Max distinct countries in 24h.
    """

    def __init__(
        self,
        velocity_threshold_1h: int = 5,
        velocity_threshold_24h: int = 20,
        amount_zscore_threshold: float = 3.0,
        country_diversity_threshold: int = 3,
    ) -> None:
        self.velocity_threshold_1h = velocity_threshold_1h
        self.velocity_threshold_24h = velocity_threshold_24h
        self.amount_zscore_threshold = amount_zscore_threshold
        self.country_diversity_threshold = country_diversity_threshold
        self._custom_rules: list[tuple[RuleConfig, Callable[[TransactionFeatures], RuleResult]]] = []

    def add_rule(
        self, config: RuleConfig,
        evaluator: Callable[[TransactionFeatures], RuleResult],
    ) -> None:
        """Register a custom rule.

        Args:
            config: Rule configuration.
            evaluator: Function that evaluates the rule.
        """
        self._custom_rules.append((config, evaluator))

    def evaluate(self, features: TransactionFeatures) -> list[RuleResult]:
        """Evaluate all rules against a transaction's features.

        Args:
            features: Extracted transaction features.

        Returns:
            List of results from all evaluated rules.
        """
        results: list[RuleResult] = []

        # Rule 1: Velocity check (1 hour)
        results.append(self._check_velocity_1h(features))

        # Rule 2: Velocity check (24 hours)
        results.append(self._check_velocity_24h(features))

        # Rule 3: Amount anomaly
        results.append(self._check_amount_anomaly(features))

        # Rule 4: Geographic diversity
        results.append(self._check_geo_diversity(features))

        # Rule 5: Blocklisted card
        results.append(self._check_blocklist(features))

        # Rule 6: New device
        results.append(self._check_new_device(features))

        # Custom rules
        for config, evaluator in self._custom_rules:
            if config.enabled:
                result = evaluator(features)
                result.score *= config.weight
                results.append(result)

        return results

    def aggregate_score(self, results: list[RuleResult]) -> float:
        """Compute the aggregate rule score from individual results.

        Uses max-of-triggered approach: the final score is the maximum
        score among triggered rules, clamped to [0, 1].

        Args:
            results: Individual rule results.

        Returns:
            Aggregate score between 0.0 and 1.0.
        """
        triggered = [r.score for r in results if r.triggered]
        if not triggered:
            return 0.0
        return min(max(triggered), 1.0)

    def _check_velocity_1h(self, features: TransactionFeatures) -> RuleResult:
        """Check if transaction velocity in the last hour exceeds threshold."""
        triggered = features.velocity_1h >= self.velocity_threshold_1h
        ratio = features.velocity_1h / max(self.velocity_threshold_1h, 1)
        score = min(ratio * 0.5, 1.0) if triggered else 0.0
        return RuleResult(
            rule_name="velocity_1h",
            triggered=triggered,
            score=score,
            explanation=(
                f"{features.velocity_1h} transactions in 1h "
                f"(threshold: {self.velocity_threshold_1h})"
                if triggered else ""
            ),
        )

    def _check_velocity_24h(self, features: TransactionFeatures) -> RuleResult:
        """Check if transaction velocity in 24 hours exceeds threshold."""
        triggered = features.velocity_24h >= self.velocity_threshold_24h
        ratio = features.velocity_24h / max(self.velocity_threshold_24h, 1)
        score = min(ratio * 0.3, 1.0) if triggered else 0.0
        return RuleResult(
            rule_name="velocity_24h",
            triggered=triggered,
            score=score,
            explanation=(
                f"{features.velocity_24h} transactions in 24h "
                f"(threshold: {self.velocity_threshold_24h})"
                if triggered else ""
            ),
        )

    def _check_amount_anomaly(self, features: TransactionFeatures) -> RuleResult:
        """Check if the transaction amount is anomalous for this customer."""
        zscore = abs(features.amount_zscore)
        triggered = zscore >= self.amount_zscore_threshold
        score = min(zscore / 10.0, 1.0) if triggered else 0.0
        return RuleResult(
            rule_name="amount_anomaly",
            triggered=triggered,
            score=score,
            explanation=(
                f"Amount z-score {features.amount_zscore:.2f} "
                f"(threshold: ±{self.amount_zscore_threshold})"
                if triggered else ""
            ),
        )

    def _check_geo_diversity(self, features: TransactionFeatures) -> RuleResult:
        """Check if transactions span too many countries in 24 hours."""
        triggered = features.distinct_countries_24h >= self.country_diversity_threshold
        score = 0.6 if triggered else 0.0
        return RuleResult(
            rule_name="geo_diversity",
            triggered=triggered,
            score=score,
            explanation=(
                f"{features.distinct_countries_24h} countries in 24h "
                f"(threshold: {self.country_diversity_threshold})"
                if triggered else ""
            ),
        )

    def _check_blocklist(self, features: TransactionFeatures) -> RuleResult:
        """Check if the card is on the blocklist."""
        triggered = features.is_blocklisted_card
        return RuleResult(
            rule_name="blocklist",
            triggered=triggered,
            score=1.0 if triggered else 0.0,
            explanation="Card is on compromised blocklist" if triggered else "",
        )

    def _check_new_device(self, features: TransactionFeatures) -> RuleResult:
        """Check if the transaction is from a new/unknown device."""
        triggered = features.is_new_device
        return RuleResult(
            rule_name="new_device",
            triggered=triggered,
            score=0.3 if triggered else 0.0,
            explanation="Transaction from unrecognized device" if triggered else "",
        )


if __name__ == "__main__":
    print("=== Fraud Rule Engine Demo ===\n")

    engine = RuleEngine(
        velocity_threshold_1h=3,
        amount_zscore_threshold=2.5,
    )

    # Normal transaction
    normal = TransactionFeatures(
        amount=__import__("decimal").Decimal("50.00"),
        velocity_1h=1, velocity_24h=5,
        amount_zscore=0.5, distinct_countries_24h=1,
    )
    results = engine.evaluate(normal)
    score = engine.aggregate_score(results)
    print(f"Normal transaction — Score: {score:.3f}")
    for r in results:
        if r.triggered:
            print(f"  [{r.rule_name}] {r.explanation} (score: {r.score:.2f})")

    # High velocity
    fast = TransactionFeatures(
        amount=__import__("decimal").Decimal("50.00"),
        velocity_1h=8, velocity_24h=25,
        amount_zscore=0.5, distinct_countries_24h=1,
    )
    results = engine.evaluate(fast)
    score = engine.aggregate_score(results)
    print(f"\nHigh velocity — Score: {score:.3f}")
    for r in results:
        if r.triggered:
            print(f"  [{r.rule_name}] {r.explanation} (score: {r.score:.2f})")

    # Suspicious: large amount, new device, multiple countries
    suspicious = TransactionFeatures(
        amount=__import__("decimal").Decimal("5000.00"),
        velocity_1h=2, velocity_24h=3,
        amount_zscore=4.5, distinct_countries_24h=4,
        is_new_device=True,
    )
    results = engine.evaluate(suspicious)
    score = engine.aggregate_score(results)
    print(f"\nSuspicious transaction — Score: {score:.3f}")
    for r in results:
        if r.triggered:
            print(f"  [{r.rule_name}] {r.explanation} (score: {r.score:.2f})")

    # Blocklisted card
    blocked = TransactionFeatures(
        amount=__import__("decimal").Decimal("100.00"),
        is_blocklisted_card=True,
    )
    results = engine.evaluate(blocked)
    score = engine.aggregate_score(results)
    print(f"\nBlocklisted card — Score: {score:.3f}")
    for r in results:
        if r.triggered:
            print(f"  [{r.rule_name}] {r.explanation} (score: {r.score:.2f})")
