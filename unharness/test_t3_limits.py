import unittest

from t3_limits import read_limits


WEEK = dict(id="secondary", kind="weekly", label="private", usedPercent=64.999,
            resetsAt="2026-12-31T00:00:00Z")


def snapshot(*windows, **flags):
    return read_limits(dict(checkedAt="2026-12-24T09:00:00.123+09:00", windows=list(windows),
                            **flags), "alpha", "provider")


class UsageLimits(unittest.TestCase):
    def test_units_scope_and_independent_windows(self):
        result = snapshot(
            WEEK, dict(WEEK, id="hour", kind="session", usedPercent=0),
            dict(WEEK, id="restricted", modelIds=["alpha"], providerIds=["provider"], usedPercent=97.001),
            dict(WEEK, id="other_model", modelIds=["beta"]),
            dict(WEEK, id="other_provider", providerIds=["other"]),
            dict(WEEK, id="none", modelIds=[]),
            dict(id="monthly_spend", kind="monthly", label="private", usedPercent=100))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["checked_ms"], 1798070400123)
        self.assertEqual([w["remaining_bp"] for w in result["windows"]], [3500, 10000, 299, 0])
        self.assertEqual(result["windows"][0]["reset_ms"] - result["checked_ms"], 604800000 - 123)
        self.assertIsNone(result["windows"][-1]["reset_ms"])

    def test_failed_probe_retains_no_old_percents(self):
        for reason in ("unsupported", "probeFailed"):
            result = snapshot(WEEK, unavailable=dict(reason=reason, message="private"))
            self.assertEqual(result["status"], reason)
            self.assertEqual(result["windows"], [])
            self.assertNotIn("private", repr(result))
        result = snapshot(WEEK, needsUsageAccess=True)
        self.assertEqual((result["status"], result["windows"]), ("needsUsageAccess", []))
        self.assertEqual(snapshot()["status"], "missing")
        self.assertEqual(snapshot(dict(WEEK, providerIds=["other"]))["status"], "missing")

    def test_no_account_details_or_reset_credit_in_capacity(self):
        result = snapshot(WEEK, zeroSpendCap=True, credentialFingerprint="private",
                          externalUsage=dict(url="private"), resetCredits=dict(availableCount=8))
        self.assertTrue(result["zero_spend_cap"])
        self.assertEqual(result["windows"][0]["remaining_bp"], 3500)
        self.assertNotIn("private", repr(result))
        self.assertEqual(snapshot(zeroSpendCap=True)["windows"], [])

    def test_ambiguous_or_invalid_snapshot_rejected(self):
        with self.assertRaises(ValueError):
            read_limits(dict(windows=[WEEK]), "alpha", "provider")
        with self.assertRaises(ValueError):
            snapshot(WEEK, WEEK)
        for bad in ({"usedPercent": n} for n in (-1, 100.1, None, True, "65", float("nan"), float("inf"))):
            with self.assertRaises(ValueError):
                snapshot(dict(WEEK, **bad))
        for bad in (dict(resetsAt="2026-12-24T10:00:00"), dict(modelIds="alpha"),
                    dict(providerIds=[None]), dict(kind="new"), dict(id="private invalid")):
            with self.assertRaisesRegex(ValueError, "^(?!.*private)"):
                snapshot(dict(WEEK, **bad))
