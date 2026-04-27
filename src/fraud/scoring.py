"""Fraud score computation: rule-based + ML signal fusion.

Combines rule engine scores with a lightweight ML model to produce
a final fraud score. The scorer provides explainability — each signal's
contribution is tracked so fraud analysts can understand why a
transaction was flagged or approved.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Optional

from .features import FeatureExtractor, TransactionFeatures
from .rules import RuleEngine, RuleResult


class FraudAction(Enum):
    """Action to take based on fraud score."""
    APPROVE = "approve"
    REVIEW = "review"
    DECLINE = "decline"


@dataclass
class SignalContribution:
    """A single signal's contribution to the fraud score.

    Attributes:
        signal_name: Name of the signal.
        raw_score: The signal's raw score before weighting.
        weighted_score: The signal's contribution after weighting.
        explanation: Why this signal fired (empty if it didn't).
    """
    signal_name: str
    raw_score: float
    weighted_score: float
    explanation: str = ""


@dataclass
class FraudDecision:
    """Complete fraud scoring decision with explainability.

    Attributes:
        score: Final fraud score (0.0 to 1.0).
        action: Recommended action based on thresholds.
        rule_score: Aggregate score from rule engine.
        ml_score: Score from ML model.
        contributions: Per-signal breakdown.
        features: The extracted features used for scoring.
    """
    score: float
    action: FraudAction
    rule_score: float
    ml_score: float
    contributions: list[SignalContribution] = field(default_factory=list)
    features: Optional[TransactionFeatures] = None

    def explain(self) -> str:
        """Generate a human-readable explanation of the decision.

        Returns:
            Multi-line explanation string.
        """
        lines = [
            f"Fraud Decision: {self.action.value.upper()} (score: {self.score:.3f})",
            f"  Rule score: {self.rule_score:.3f}, ML score: {self.ml_score:.3f}",
        ]
        triggered = [c for c in self.contributions if c.weighted_score > 0]
        if triggered:
            lines.append("  Signals:")
            for c in sorted(triggered, key=lambda x: -x.weighted_score):
                lines.append(
                    f"    {c.signal_name}: {c.weighted_score:.3f} — {c.explanation}"
                )
        else:
            lines.append("  No signals triggered")
        return "\n".join(lines)


class MLScorer:
    """Lightweight ML fraud scorer using logistic regression on features.

    Uses pre-set weights to simulate a trained model. In production,
    this would load a serialized model from disk.
    """

    def __init__(self, weights: Optional[list[float]] = None, bias: float = -2.0) -> None:
        # Default weights correspond to TransactionFeatures.to_vector() order:
        # [amount, zscore, vel_1h, vel_24h, countries, new_device, blocklist, hour, weekend]
        self._weights = weights or [
            0.0003,  # amount (small weight, large values)
            0.4,     # amount z-score
            0.15,    # velocity 1h
            0.05,    # velocity 24h
            0.3,     # distinct countries
            0.2,     # new device
            2.0,     # blocklisted card (strong signal)
            0.1,     # hour of day
            0.05,    # weekend
        ]
        self._bias = bias

    def score(self, features: TransactionFeatures) -> float:
        """Score a transaction using the ML model.

        Args:
            features: Extracted transaction features.

        Returns:
            Fraud probability between 0.0 and 1.0.
        """
        vector = features.to_vector()
        if len(vector) != len(self._weights):
            raise ValueError(
                f"Feature vector length {len(vector)} != "
                f"weight vector length {len(self._weights)}"
            )
        logit = self._bias + sum(w * x for w, x in zip(self._weights, vector))
        return 1.0 / (1.0 + math.exp(-logit))


class FraudScorer:
    """Combines rule-based and ML scoring with configurable thresholds.

    The final score is a weighted combination of rule and ML scores.
    Actions are determined by comparing the score against two thresholds:
    approve below low threshold, review between thresholds, decline above high.

    Attributes:
        rule_weight: Weight for rule-based score (0 to 1).
        ml_weight: Weight for ML score (0 to 1).
        threshold_low: Below this score, approve.
        threshold_high: Above this score, decline.
    """

    def __init__(
        self,
        rule_weight: float = 0.6,
        ml_weight: float = 0.4,
        threshold_low: float = 0.3,
        threshold_high: float = 0.7,
    ) -> None:
        if abs((rule_weight + ml_weight) - 1.0) > 1e-6:
            raise ValueError("Rule and ML weights must sum to 1.0")
        self.rule_weight = rule_weight
        self.ml_weight = ml_weight
        self.threshold_low = threshold_low
        self.threshold_high = threshold_high
        self._rule_engine = RuleEngine()
        self._ml_scorer = MLScorer()
        self._feature_extractor = FeatureExtractor()

    @property
    def rule_engine(self) -> RuleEngine:
        """Access the rule engine for configuration."""
        return self._rule_engine

    @property
    def feature_extractor(self) -> FeatureExtractor:
        """Access the feature extractor for history management."""
        return self._feature_extractor

    def score_transaction(
        self, amount: Decimal, customer_id: str, merchant_id: str = "",
        country: str = "US", device_fingerprint: str = "",
        card_hash: str = "",
    ) -> FraudDecision:
        """Score a transaction for fraud with full explainability.

        Args:
            amount: Transaction amount.
            customer_id: Customer identifier.
            merchant_id: Merchant identifier.
            country: Two-letter country code.
            device_fingerprint: Device identifier hash.
            card_hash: Hash of the card number.

        Returns:
            Complete fraud decision with score, action, and explanations.
        """
        features = self._feature_extractor.extract(
            amount=amount, customer_id=customer_id, merchant_id=merchant_id,
            country=country, device_fingerprint=device_fingerprint,
            card_hash=card_hash,
        )

        # Rule-based scoring
        rule_results = self._rule_engine.evaluate(features)
        rule_score = self._rule_engine.aggregate_score(rule_results)

        # ML scoring
        ml_score = self._ml_scorer.score(features)

        # Combined score
        final_score = self.rule_weight * rule_score + self.ml_weight * ml_score
        final_score = min(max(final_score, 0.0), 1.0)

        # Determine action
        if final_score >= self.threshold_high:
            action = FraudAction.DECLINE
        elif final_score >= self.threshold_low:
            action = FraudAction.REVIEW
        else:
            action = FraudAction.APPROVE

        # Build contributions
        contributions: list[SignalContribution] = []
        for r in rule_results:
            contributions.append(SignalContribution(
                signal_name=f"rule:{r.rule_name}",
                raw_score=r.score,
                weighted_score=r.score * self.rule_weight if r.triggered else 0.0,
                explanation=r.explanation,
            ))
        contributions.append(SignalContribution(
            signal_name="ml_model",
            raw_score=ml_score,
            weighted_score=ml_score * self.ml_weight,
            explanation=f"ML probability: {ml_score:.4f}",
        ))

        return FraudDecision(
            score=final_score,
            action=action,
            rule_score=rule_score,
            ml_score=ml_score,
            contributions=contributions,
            features=features,
        )

    def score_features(self, features: TransactionFeatures) -> FraudDecision:
        """Score pre-extracted features (useful for batch scoring)."""
        rule_results = self._rule_engine.evaluate(features)
        rule_score = self._rule_engine.aggregate_score(rule_results)
        ml_score = self._ml_scorer.score(features)
        final_score = min(max(
            self.rule_weight * rule_score + self.ml_weight * ml_score, 0.0
        ), 1.0)

        if final_score >= self.threshold_high:
            action = FraudAction.DECLINE
        elif final_score >= self.threshold_low:
            action = FraudAction.REVIEW
        else:
            action = FraudAction.APPROVE

        return FraudDecision(
            score=final_score, action=action,
            rule_score=rule_score, ml_score=ml_score, features=features,
        )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Score a transaction for fraud")
    parser.add_argument("--amount", type=float, default=99.99)
    parser.add_argument("--customer", default="cust_001")
    parser.add_argument("--velocity", type=int, default=1)
    parser.add_argument("--country", default="US")
    args = parser.parse_args()

    print("=== Fraud Scoring Demo ===\n")

    scorer = FraudScorer()

    # Normal transaction
    decision = scorer.score_transaction(
        amount=Decimal(str(args.amount)),
        customer_id=args.customer,
        country=args.country,
    )
    print(decision.explain())

    # Suspicious transaction
    print("\n--- Suspicious Transaction ---")
    decision2 = scorer.score_transaction(
        amount=Decimal("9999.99"),
        customer_id="cust_new",
        country="NG",
        device_fingerprint="unknown_device",
        card_hash="compromised_card",
    )
    scorer.feature_extractor.add_to_blocklist("compromised_card")
    decision2 = scorer.score_transaction(
        amount=Decimal("9999.99"),
        customer_id="cust_new",
        country="NG",
        device_fingerprint="unknown_device",
        card_hash="compromised_card",
    )
    print(decision2.explain())
