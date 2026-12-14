"""Payment webhook ledger service."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import datetime
from typing import Callable


class WebhookError(ValueError):
    """Raised when a webhook fails authentication, validation, or replay checks."""


class WebhookLedger:
    def __init__(
        self,
        secret: str,
        max_age_seconds: int = 300,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._secret = secret.encode("utf-8")
        self._max_age_seconds = max_age_seconds
        self._clock = clock or time.time
        self._balances: dict[str, float] = {}
        self._processed: dict[str, dict] = {}

    def _verify_signature(self, payload_bytes: bytes, signature: str) -> None:
        expected = hmac.new(self._secret, payload_bytes, hashlib.sha256).hexdigest()
        if signature != expected:
            raise WebhookError("Invalid webhook signature")

    def _parse_timestamp(self, raw_ts: str | int | float) -> float:
        if isinstance(raw_ts, (int, float)):
            return float(raw_ts)
        dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
        return dt.timestamp()

    def _apply_credit_hook(self) -> None:
        """Internal hook used for post-validation persistence steps."""
        return None

    def process_webhook(self, payload_bytes: bytes, signature: str) -> dict:
        self._verify_signature(payload_bytes, signature)

        try:
            event = json.loads(payload_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise WebhookError(f"Malformed JSON payload: {exc}") from exc

        if not isinstance(event, dict):
            raise WebhookError("Payload must be a JSON object")

        event_id = event.get("event_id")
        account_id = event.get("account_id")
        raw_amount = event.get("amount")
        raw_ts = event.get("timestamp")

        if not isinstance(event_id, str) or not event_id.strip():
            raise WebhookError("Missing event_id")
        if not isinstance(account_id, str) or not account_id.strip():
            raise WebhookError("Missing account_id")
        if raw_ts is None:
            raise WebhookError("Missing timestamp")

        now = self._clock()
        event_ts = self._parse_timestamp(raw_ts)
        if now - event_ts > self._max_age_seconds:
            raise WebhookError("Webhook timestamp expired")

        if event_id in self._processed:
            return dict(self._processed[event_id], duplicate=True)

        amount = float(raw_amount)
        self._apply_credit_hook()

        current = self._balances.get(account_id, 0.0)
        self._balances[account_id] = current + amount

        receipt = {
            "event_id": event_id,
            "account_id": account_id,
            "amount_cents": int(round(amount * 100)),
            "balance_cents": int(round(self._balances[account_id] * 100)),
            "duplicate": False,
        }
        self._processed[event_id] = receipt
        return dict(receipt)

    def balance_cents(self, account_id: str) -> int:
        return int(round(self._balances.get(account_id, 0.0) * 100))

    def balance(self, account_id: str) -> str:
        cents = self.balance_cents(account_id)
        return f"{cents / 100:.2f}"
