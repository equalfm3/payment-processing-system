"""HMAC-SHA256 payload signing and verification for webhooks.

Each webhook includes a signature so the recipient can verify that the
payload was sent by the payment system and hasn't been tampered with.
The signature covers both a timestamp and the payload body to prevent
replay attacks.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time


class WebhookSigner:
    """Signs and verifies webhook payloads using HMAC-SHA256.

    The signature format is: t=<timestamp>,v1=<hex_signature>
    The signed content is: <timestamp>.<payload>

    This prevents replay attacks (timestamp is part of the signature)
    and tampering (HMAC guarantees integrity).

    Attributes:
        tolerance_seconds: Maximum age of a valid signature.
    """

    def __init__(self, secret: str = "", tolerance_seconds: int = 300) -> None:
        self._secret = secret or secrets.token_hex(32)
        self.tolerance_seconds = tolerance_seconds

    @property
    def secret(self) -> str:
        """The signing secret (share with webhook recipients)."""
        return self._secret

    def sign(self, payload: str, timestamp: Optional[int] = None) -> str:
        """Sign a webhook payload.

        Args:
            payload: The JSON payload string.
            timestamp: Unix timestamp (defaults to current time).

        Returns:
            Signature string in format 't=<ts>,v1=<hex>'.
        """
        ts = timestamp if timestamp is not None else int(time.time())
        signed_content = f"{ts}.{payload}"
        signature = hmac.new(
            self._secret.encode("utf-8"),
            signed_content.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        return f"t={ts},v1={signature}"

    def verify(self, payload: str, signature_header: str) -> bool:
        """Verify a webhook signature.

        Checks that the signature is valid and the timestamp is within
        the tolerance window (prevents replay attacks).

        Args:
            payload: The received JSON payload string.
            signature_header: The signature header value.

        Returns:
            True if the signature is valid and fresh.
        """
        try:
            parts = dict(p.split("=", 1) for p in signature_header.split(","))
        except (ValueError, AttributeError):
            return False

        ts_str = parts.get("t")
        received_sig = parts.get("v1")
        if not ts_str or not received_sig:
            return False

        try:
            ts = int(ts_str)
        except ValueError:
            return False

        # Check timestamp freshness
        now = int(time.time())
        if abs(now - ts) > self.tolerance_seconds:
            return False

        # Recompute and compare
        signed_content = f"{ts}.{payload}"
        expected = hmac.new(
            self._secret.encode("utf-8"),
            signed_content.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        return hmac.compare_digest(expected, received_sig)

    @staticmethod
    def generate_secret() -> str:
        """Generate a new random signing secret.

        Returns:
            A 64-character hex string suitable for HMAC signing.
        """
        return secrets.token_hex(32)


# Type alias for optional import
from typing import Optional


if __name__ == "__main__":
    print("=== Webhook Signing Demo ===\n")

    secret = WebhookSigner.generate_secret()
    signer = WebhookSigner(secret=secret, tolerance_seconds=300)
    print(f"Secret: {secret[:16]}...{secret[-8:]}")

    payload = '{"event": "payment.completed", "amount": 99.99}'
    signature = signer.sign(payload)
    print(f"\nPayload: {payload}")
    print(f"Signature: {signature}")

    # Verify valid signature
    is_valid = signer.verify(payload, signature)
    print(f"Valid: {is_valid}")

    # Tampered payload
    tampered = '{"event": "payment.completed", "amount": 999.99}'
    is_valid_tampered = signer.verify(tampered, signature)
    print(f"Tampered payload valid: {is_valid_tampered}")

    # Wrong secret
    wrong_signer = WebhookSigner(secret="wrong_secret")
    is_valid_wrong = wrong_signer.verify(payload, signature)
    print(f"Wrong secret valid: {is_valid_wrong}")

    # Expired signature
    old_sig = signer.sign(payload, timestamp=int(time.time()) - 600)
    is_valid_old = signer.verify(payload, old_sig)
    print(f"Expired signature valid: {is_valid_old}")
