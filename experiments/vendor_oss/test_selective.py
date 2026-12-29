from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

if __package__:
    from .selective import MODES, Strategy, counts, timeline, trial
else:
    from selective import MODES, Strategy, counts, timeline, trial


class SelectiveChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows, _ = trial()
        cls.states = {(step, name, mode): (ran, result)
                      for step, name, mode, _, ran, result, _ in cls.rows}

    def test_coverage_against_required_cases_and_full_run(self):
        full, git, scoped = (counts(self.rows, mode) for mode in MODES)
        self.assertEqual((full["opportunities"], full["runs"], full["redundant"]), (54, 54, 35))
        self.assertEqual((git["runs"], git["missed"], git["false_allow"]), (9, 10, 5))
        self.assertEqual(scoped, dict(opportunities=54, runs=19, missed=0, redundant=0,
                                      wrong=0, false_allow=0))

    def test_unknown_is_local_and_recovery_requires_observation(self):
        self.assertEqual(self.states["unavailable", "docs", "scoped"], (True, "unknown"))
        self.assertEqual(self.states["unavailable", "cli", "scoped"], (False, "allow"))
        self.assertEqual(self.states["unavailable", "site", "scoped"], (True, "reject"))
        self.assertEqual(self.states["recovered", "docs", "scoped"], (True, "allow"))

    def test_no_false_misses_on_unrelated_or_confirmed_change(self):
        for step in ["unrelated", "unchanged-gap", "stable"]:
            for project in ("site", "cli", "docs"):
                self.assertEqual(self.states[step, project, "scoped"], (False, "allow"))
        for step in ["fresh-only", "corrupt"]:
            self.assertEqual(self.states[step, "cli", "scoped"], (True, "allow"))

    def test_scope_scan_is_not_a_substitute_for_a_missing_watch_contract(self):
        # Negative control: a filesystem change silently omitted from an apparently
        # contiguous stream defeats an incorrectly trusted watcher.
        with TemporaryDirectory() as directory:
            root = Path(directory)
            _, _, initial = next(timeline(root, b""))
            tick = initial["site"]
            optimistic = Strategy("scoped", root, None, trusted_cursor=True)
            conservative = Strategy("scoped", root, None)
            for policy in optimistic, conservative:
                self.assertEqual(policy.decide(tick), ("allow", True))
            (tick.project / "settings/override").write_bytes(b"deny")
            missing = replace(tick, cursor=(1, 2))
            self.assertEqual(optimistic.decide(missing), ("allow", False))
            self.assertEqual(conservative.decide(missing), ("reject", True))

    def test_same_basename_in_two_roots_keeps_receipts_and_cursors_separate(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            left = next(timeline(root / "a", b""))[2]["site"]
            right = next(timeline(root / "b", b""))[2]["site"]
            (right.project / "source/base").write_bytes(b"deny")
            for mode in ("git", "scoped"):
                policy = Strategy(mode, root, None, trusted_cursor=True)
                self.assertEqual(policy.decide(left), ("allow", True))
                # Sequence 2 previously appeared to follow a different site's sequence 1.
                self.assertEqual(policy.decide(replace(right, cursor=(1, 2))), ("reject", True))
                self.assertEqual(policy.decide(replace(left, cursor=(1, 2))), ("allow", False))
                self.assertEqual(policy.decide(replace(right, cursor=(1, 3))), ("reject", False))
                self.assertEqual(len(policy.cursors), 2)

    def test_identical_cursor_and_files_do_not_share_product_or_revision_evidence(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            first = next(timeline(root, b""))[2]["site"]
            for mode in ("git", "scoped"):
                policy = Strategy(mode, root, None, trusted_cursor=True)
                for tick in (first, replace(first, product_id="other"), replace(first, revision="v2")):
                    self.assertEqual(policy.decide(tick), ("allow", True))
                    self.assertEqual(policy.decide(replace(tick, cursor=(1, 2))), ("allow", False))
                self.assertEqual(len(policy.cursors), 3)
                for bad in (replace(first, product_id=""), replace(first, revision=" ")):
                    with self.assertRaises(ValueError):
                        policy.decide(bad)

    def test_order_and_payload_dont_hide_a_regression(self):
        rows, _ = trial(2048, rotation=2, trusted_cursor=False)
        self.assertEqual(rows, self.rows)


if __name__ == "__main__":
    unittest.main()
