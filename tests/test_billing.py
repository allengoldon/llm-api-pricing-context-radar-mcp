"""Unit tests for exact micro-USD PPE BillingLedger and infinite-budget handling."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from src.billing import (
    EVENT_ACTOR_START,
    EVENT_MODEL_RECORD_EMITTED,
    EVENT_PRICING_FEED_QUERY,
    BillingLedger,
    get_pricing_plan_dict,
    normalize_budget_micro_usd,
)

PACKAGE_ROOT = Path(__file__).resolve().parent.parent


class BillingTests(unittest.TestCase):
    def test_infinite_and_nan_budget_do_not_overflow(self) -> None:
        self.assertIsNone(normalize_budget_micro_usd(float("inf")))
        self.assertIsNone(normalize_budget_micro_usd(float("nan")))
        self.assertIsNone(normalize_budget_micro_usd(None))
        ledger = BillingLedger(max_budget_usd=float("inf"))
        self.assertTrue(ledger.is_unlimited)
        self.assertTrue(ledger.charge(EVENT_ACTOR_START, 1))
        self.assertTrue(ledger.charge(EVENT_PRICING_FEED_QUERY, 2))
        self.assertTrue(ledger.charge(EVENT_MODEL_RECORD_EMITTED, 25))
        self.assertEqual(ledger.total_usd, 0.04)

    def test_soft_budget_cap_stops_cleanly(self) -> None:
        ledger = BillingLedger(max_budget_usd=0.017)
        self.assertTrue(ledger.charge(EVENT_ACTOR_START, 1))           # $0.005
        self.assertTrue(ledger.charge(EVENT_PRICING_FEED_QUERY, 2))    # $0.010 -> $0.015
        self.assertTrue(ledger.charge(EVENT_MODEL_RECORD_EMITTED, 2))  # $0.002 -> $0.017
        self.assertFalse(ledger.charge(EVENT_MODEL_RECORD_EMITTED, 1))
        self.assertTrue(ledger.budget_stopped)
        self.assertEqual(ledger.total_usd, 0.017)
        self.assertEqual(ledger.remaining_micro_usd(), 0)

    def test_pay_per_event_plan_matches_constants(self) -> None:
        plan_file = PACKAGE_ROOT / ".actor" / "pay_per_event_plan.json"
        file_plan = json.loads(plan_file.read_text(encoding="utf-8"))
        self.assertEqual(file_plan, get_pricing_plan_dict())
        prices = {e["eventName"]: e["priceUsd"] for e in file_plan["events"]}
        self.assertEqual(prices[EVENT_ACTOR_START], 0.005)
        self.assertEqual(prices[EVENT_PRICING_FEED_QUERY], 0.005)
        self.assertEqual(prices[EVENT_MODEL_RECORD_EMITTED], 0.001)


if __name__ == "__main__":
    unittest.main()
