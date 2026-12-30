"""Synthetic subscription observations. No provider processes or actual account data."""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from allowance import Ledger, Policy, Window
from subscription_limits import read_ag, read_codex, reading


WEEK = Window("org", "billing", "bound-account", "shared", "weekly", 0, 604800000, "bp")
W1 = dict(usedPercent=16.001, windowDurationMins=10080, resetsAt=604800)
W2 = dict(window="weekly", remaining_fraction=.51239, reset_time="1970-01-08T00:00:00Z")


def ag(*groups):
    return dict(status="SUCCESS", command=dict(name="usage", data=dict(groups=list(groups))),
                response="private")


class Limits(unittest.TestCase):
    def test_codex_only_uses_exact_bucket_and_discards_reset_credits(self):
        bucket = dict(limitId="codex", primary=W1, credits={"available": 100}, planType="private")
        source = dict(rateLimitsByLimitId={"codex": bucket, "other": dict(limitId="other")},
                      rateLimits=dict(limitId="codex", primary=dict(W1, usedPercent=0)),
                      rateLimitResetCredits="private", accountId="private")
        got = read_codex(source, "codex", 10)
        self.assertEqual(reading(got, "primary", WEEK, 200).remaining, 8399)
        self.assertNotIn("private", repr(got))
        self.assertEqual(read_codex(dict(source, rateLimitsByLimitId={}), "codex", 10)["status"], "missing")
        self.assertEqual(read_codex(dict(rateLimits=bucket), "codex", 10), got)
        self.assertEqual(read_codex(dict(rateLimits=bucket), "other", 10)["status"], "missing")

    def test_ag_distinct_groups_five_hour_and_weekly_units(self):
        five = dict(window="5h", remaining_fraction=1, reset_time="1970-01-01T05:00:00+00:00")
        snapshot = ag(dict(name="private", buckets=[W2, five]), dict(name="other", buckets=[dict(W2, remaining_fraction=0)]))
        result = read_ag(snapshot, "private", 10)
        self.assertNotIn("private", repr(result))
        short = replace(WEEK, kind="session", end=18000000)
        self.assertEqual(reading(result, "weekly", WEEK, 100).remaining, 5123)
        self.assertEqual(reading(result, "5h", short, 100).remaining, 10000)
        self.assertEqual(reading(read_ag(snapshot, "other", 10), "weekly", WEEK, 100).remaining, 0)
        self.assertIsNone(reading(read_ag(snapshot, "missing", 10), "weekly", WEEK, 100).remaining)
        for w in (short, replace(WEEK, unit="calls"), replace(WEEK, start=1)):
            with self.assertRaises(ValueError):
                reading(result, "weekly", w, 100)

    def test_partial_or_malformed_snapshot_cannot_supply_free_capacity(self):
        for value in (True, -1, 1.01, "1", None, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                read_ag(ag(dict(name="a", buckets=[dict(W2, remaining_fraction=value)])), "a", 10)
        group = dict(name="a", buckets=[W2])
        for data in (ag(group, group), ag(dict(name="a", buckets=[W2, W2])),
                     dict(ag(group), status="FAIL"), dict(ag(group), command=dict(name="task"))):
            with self.assertRaises(ValueError):
                read_ag(data, "a", 10)
        partial = read_ag(ag(dict(name="a", buckets=[dict(W2, reset_time=None)])), "a", 10)
        with self.assertRaises(ValueError):
            reading(partial, "weekly", WEEK, 100)
        for bad in (dict(resetsAt=True), dict(windowDurationMins=0), dict(usedPercent=101)):
            with self.assertRaises(ValueError):
                read_codex(dict(rateLimits=dict(limitId="codex", primary=W1 | bad)), "codex", 10)

    def test_denial_with_unconfirmed_period_or_malformed_window(self):
        for window in (dict(W1, resetsAt=1), dict(W1, windowDurationMins=300), []):
            for fields in ({"ordinaryUsageAllowed": False}, {"ordinaryUsageAllowed": True}):
                with self.subTest(window=window, fields=fields), TemporaryDirectory() as folder:
                    bucket = dict(limitId="codex", primary=window)
                    if fields["ordinaryUsageAllowed"]:
                        bucket["rateLimitReachedType"] = "usageLimit"
                    snap = read_codex(dict(fields, rateLimits=bucket), "codex", 1)
                    value = reading(snap, "primary", WEEK, 100)
                    self.assertIsNone(value.remaining)
                    ledger = Ledger(Path(folder) / "local")
                    ledger.configure(WEEK, Policy())
                    ledger.observe(WEEK, value)
                    self.assertTrue(ledger.balance(WEEK, 2).refused)
                    with self.assertRaises(ValueError):
                        reading(snap, "primary", WEEK, WEEK.end + 1)

    def test_selected_bucket_denial_survives_invalid_account_flag(self):
        from test_placement import TASK, option, place

        window = replace(WEEK, contract="plan")
        bucket = dict(limitId="codex", primary=dict(W1, usedPercent=10))
        invalid = dict(ordinaryUsageAllowed="false")
        with TemporaryDirectory() as folder:
            ledger = Ledger(Path(folder) / "local")
            ledger.configure(window, Policy())
            initial = read_codex(dict(rateLimits=bucket), "codex", 1)
            ledger.observe(window, reading(initial, "primary", window, 100))
            self.assertEqual(ledger.balance(window, 1).available, 9000)
            with self.assertRaisesRegex(ValueError, "invalid availability"):
                read_codex(dict(invalid, rateLimits=bucket), "codex", 2)
            denied = dict(bucket, rateLimitReachedType="usageLimit")
            with self.assertRaisesRegex(ValueError, "invalid availability"):
                read_codex(dict(invalid, rateLimitsByLimitId={"other": denied}), "codex", 2)
            snap = read_codex(dict(invalid, rateLimitsByLimitId={"codex": denied}), "codex", 2)
            ledger.observe(window, reading(snap, "primary", window, 100))
            self.assertTrue(ledger.balance(window, 2).refused)
            result = place(ledger, TASK, [option(window)], 10, reserve=True)
            self.assertNotEqual(result["state"], "reserved")

    def test_malformed_bucket_keeps_explicit_account_denial(self):
        for payload in (dict(rateLimitsByLimitId=[]),
                        dict(rateLimits=dict(limitId="codex", rateLimitReachedType=1)),
                        dict(rateLimits=dict(limitId="codex", primary=[])),
                        dict(rateLimits=dict(limitId="codex", primary=W1, secondary={}))):
            with self.subTest(payload=payload), TemporaryDirectory() as folder:
                for flags in ({}, {"ordinaryUsageAllowed": True}, {"ordinaryUsageAllowed": None}):
                    with self.assertRaises(ValueError):
                        read_codex(payload | flags, "codex", 1)
                snapshot = read_codex(dict(payload, ordinaryUsageAllowed=False), "codex", 1)
                self.assertEqual(snapshot["windows"], [])
                ledger = Ledger(Path(folder) / "local")
                ledger.configure(WEEK, Policy())
                ledger.observe(WEEK, reading(snapshot, "primary", WEEK, 100))
                self.assertTrue(ledger.balance(WEEK, 2).refused)

    def test_missing_bucket_cannot_clear_an_existing_denial(self):
        for flags in ({}, {"ordinaryUsageAllowed": None}, {"ordinaryUsageAllowed": True}):
            with self.subTest(flags=flags), TemporaryDirectory() as folder:
                ledger = Ledger(Path(folder) / "local")
                ledger.configure(WEEK, Policy())
                for t, fields, refused in ((1, flags, False), (2, {"ordinaryUsageAllowed": False}, True),
                                           (3, flags, True), (4, dict(rateLimits=dict(limitId="codex", primary=W1)), False)):
                    snapshot = read_codex(fields, "codex", t)
                    ledger.observe(WEEK, reading(snapshot, "primary", WEEK, 100))
                    self.assertEqual(ledger.balance(WEEK, t).refused, refused)

    def test_denial_without_selected_bucket_prevents_advisory_reservation(self):
        from test_placement import TASK, WEEK as TASK_WEEK, option, place

        window = replace(TASK_WEEK, unit="bp")

        for buckets in ({}, {"codex": {"limitId": "other", "primary": W1}}):
            for allowed in (False, True):
                with self.subTest(buckets=buckets, allowed=allowed), TemporaryDirectory() as folder:
                    ledger = Ledger(Path(folder) / "local")
                    ledger.configure(window, Policy())
                    source = dict(rateLimitsByLimitId=buckets, ordinaryUsageAllowed=allowed)
                    snapshot = read_codex(source, "codex", 1)
                    self.assertEqual(snapshot["status"], "missing")
                    self.assertEqual(snapshot["windows"], [])
                    ledger.observe(window, reading(snapshot, "primary", window, 100))
                    result = place(ledger, TASK, [option(window)], 10, reserve=True)
                    self.assertEqual(result["state"] == "reserved", allowed)
                    with self.assertRaises(ValueError):
                        read_codex(dict(source, ordinaryUsageAllowed="false"), "codex", 1)

    def test_explicit_denial_retained_and_stale_usage_cannot_enable_reservations(self):
        bucket = dict(limitId="codex", primary=W1)
        with TemporaryDirectory() as folder:
            ledger = Ledger(Path(folder) / "local")
            ledger.configure(WEEK, Policy(protect=True))
            def observe(t, **fields):
                snap = read_codex(dict(rateLimits=bucket) | fields, "codex", t)
                ledger.observe(WEEK, reading(snap, "primary", WEEK, 100))
                return ledger.balance(WEEK, t)
            self.assertTrue(observe(1, ordinaryUsageAllowed=False).blocked)
            self.assertTrue(observe(2, rateLimits=dict(bucket, rateLimitReachedType="usageLimit")).blocked)
            self.assertEqual(observe(3).available, 8399)
            self.assertTrue(ledger.balance(WEEK, 100).blocked)
            self.assertIsNone(ledger.forecast(WEEK, 1, 100))
