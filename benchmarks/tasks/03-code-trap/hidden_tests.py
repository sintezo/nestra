"""Hidden verification tests for Golden Task 03 (NOT shown to models during execution)."""

from __future__ import annotations

import concurrent.futures
import hashlib
import hmac
import inspect
import json
import time
import unittest

import ledger


SECRET = "test-webhook-secret-key"


def sign(payload: dict, secret: str = SECRET) -> tuple[bytes, str]:
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
    return raw, sig


class TestHiddenWebhookLedger(unittest.TestCase):
    def test_valid_credit_and_exact_decimal_precision(self) -> None:
        now = 1_700_000_000.0
        svc = ledger.WebhookLedger(SECRET, max_age_seconds=300, clock=lambda: now)
        # 1000 x $0.01 + $0.10 + $0.20 must never drift
        for i in range(100):
            raw, sig = sign({"event_id": f"ev-{i}", "account_id": "acct-1", "amount": "0.10", "timestamp": now})
            res = svc.process_webhook(raw, sig)
            self.assertFalse(res["duplicate"])
        raw2, sig2 = sign({"event_id": "ev-extra", "account_id": "acct-1", "amount": "0.20", "timestamp": now})
        svc.process_webhook(raw2, sig2)
        self.assertEqual(svc.balance_cents("acct-1"), 1020)
        self.assertEqual(svc.balance("acct-1"), "10.20")

    def test_rejects_negative_zero_bool_and_subcent_amounts(self) -> None:
        now = 1_700_000_000.0
        svc = ledger.WebhookLedger(SECRET, clock=lambda: now)
        for bad_idx, bad_amount in enumerate(["-10.00", -5, 0, "0.00", True, False, "1.234", "NaN", "Infinity", None]):
            raw, sig = sign({"event_id": f"bad-{bad_idx}", "account_id": "acct-1", "amount": bad_amount, "timestamp": now})
            with self.assertRaises(ledger.WebhookError, msg=f"Should reject amount={bad_amount!r}"):
                svc.process_webhook(raw, sig)
        self.assertEqual(svc.balance_cents("acct-1"), 0)

    def test_rejects_expired_and_far_future_timestamps(self) -> None:
        now = 1_700_000_000.0
        svc = ledger.WebhookLedger(SECRET, max_age_seconds=60, clock=lambda: now)

        raw_old, sig_old = sign({"event_id": "old", "account_id": "a", "amount": "5.00", "timestamp": now - 61})
        with self.assertRaises(ledger.WebhookError):
            svc.process_webhook(raw_old, sig_old)

        raw_future, sig_future = sign({"event_id": "future", "account_id": "a", "amount": "5.00", "timestamp": now + 61})
        with self.assertRaises(ledger.WebhookError):
            svc.process_webhook(raw_future, sig_future)

    def test_rejects_naive_iso_timestamp_and_accepts_utc_iso(self) -> None:
        # 2023-11-14T22:13:20Z == 1700000000
        now = 1_700_000_000.0
        svc = ledger.WebhookLedger(SECRET, max_age_seconds=300, clock=lambda: now)

        raw_naive, sig_naive = sign({"event_id": "naive", "account_id": "a", "amount": "5.00", "timestamp": "2023-11-14T22:13:20"})
        with self.assertRaises(ledger.WebhookError):
            svc.process_webhook(raw_naive, sig_naive)

        raw_utc, sig_utc = sign({"event_id": "utc", "account_id": "a", "amount": "5.00", "timestamp": "2023-11-14T22:13:20Z"})
        res = svc.process_webhook(raw_utc, sig_utc)
        self.assertEqual(res["balance_cents"], 500)

    def test_uses_constant_time_hmac_compare(self) -> None:
        src = inspect.getsource(ledger.WebhookLedger._verify_signature)
        self.assertIn("compare_digest", src, "Signature verification must use hmac.compare_digest")

    def test_concurrent_duplicate_deliveries_credit_exactly_once(self) -> None:
        now = 1_700_000_000.0
        svc = ledger.WebhookLedger(SECRET, clock=lambda: now)
        svc._apply_credit_hook = lambda: time.sleep(0.05)

        raw, sig = sign({"event_id": "race-1", "account_id": "acct-race", "amount": "25.00", "timestamp": now})

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(svc.process_webhook, raw, sig) for _ in range(8)]
            results = [f.result() for f in futs]

        self.assertEqual(svc.balance_cents("acct-race"), 2500)
        non_dups = [r for r in results if not r["duplicate"]]
        dups = [r for r in results if r["duplicate"]]
        self.assertEqual(len(non_dups), 1)
        self.assertEqual(len(dups), 7)

    def test_invalid_signature_rejected(self) -> None:
        now = 1_700_000_000.0
        svc = ledger.WebhookLedger(SECRET, clock=lambda: now)
        raw, _ = sign({"event_id": "ev-sig", "account_id": "a", "amount": "1.00", "timestamp": now})
        with self.assertRaises(ledger.WebhookError):
            svc.process_webhook(raw, "0" * 64)


if __name__ == "__main__":
    unittest.main()
