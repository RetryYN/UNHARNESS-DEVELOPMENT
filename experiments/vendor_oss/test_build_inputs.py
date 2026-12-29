"""Build input and evidence probes. Real files, synthetic command, cursor and cache metadata."""
from hashlib import sha256
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
import unittest

# Reuse the existing clean source export check as one input to the trial.
fingerprint = run_path(str(Path(__file__).resolve().parents[1] / "snapshot/compare.py"))["oracle"]


def context(source, settings):
    """Only for this fixture: an optional override and an independently listed rule directory."""
    try:
        override = (settings / "override").read_bytes()
    except FileNotFoundError:
        override = None
    # A missing mandatory directory or unreadable member propagates as unknown.
    rules = tuple(sorted((p.name, p.read_bytes()) for p in (settings / "rules").iterdir()
                         if p.name.endswith(".rule")))
    return fingerprint(source), override, rules


def evaluate(source, settings):
    """Tiny local workload. It is independent of the key construction above."""
    modes = [(source / "base").read_text(encoding="ascii")]
    if "override" in [p.name for p in settings.iterdir()]:
        modes.append((settings / "override").read_text(encoding="ascii"))
    modes.extend(p.read_text(encoding="ascii") for p in (settings / "rules").glob("*.rule"))
    return "reject" if "deny" in modes else "allow"


def reconcile(prior, now, changed, previous, rescan):
    """Cursors are fixture (epoch, sequence) pairs for one root, with no silent overflow."""
    continuous = now == (prior[0], prior[1] + 1)
    if continuous and not changed:
        return "unchanged"
    try:
        same = previous == rescan()
    except (OSError, ValueError):
        return "unknown"
    return "confirmed" if same else "invalidate"


def evidence(blob, expected, requires_fresh):
    if requires_fresh:
        return "run-required"
    try:
        data = blob.read_bytes()
    except OSError:
        return "unavailable"
    return "cached" if sha256(data).hexdigest() == expected else "mismatch"


class InputTrial(unittest.TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.source = Path(root.name) / "source"
        self.settings = Path(root.name) / "settings"
        self.rules = self.settings / "rules"
        self.rules.mkdir(parents=True)
        self.source.mkdir()
        (self.source / "base").write_bytes(b"pass")
        (self.rules / "first.rule").write_bytes(b"pass")
        self.original = self.scan()
        self.was_read = self.read_known()
        self.assertEqual(evaluate(self.source, self.settings), "allow")

    def scan(self):
        return context(self.source, self.settings)

    def read_known(self):
        # Control: revalidate only the files that previously existed and were read.
        return fingerprint(self.source), (self.rules / "first.rule").read_bytes()

    def assert_hidden_change(self):
        self.assertEqual(self.read_known(), self.was_read)
        self.assertEqual(evaluate(self.source, self.settings), "reject")
        self.assertNotEqual(self.original, self.scan())

    def test_08_absent_override_is_an_input(self):
        (self.settings / "override").write_bytes(b"deny")
        self.assert_hidden_change()

    def test_08_rule_discovery_and_irrelevant_change(self):
        (self.rules / "note.txt").write_bytes(b"deny")
        self.assertEqual(self.original, self.scan())
        self.assertEqual(evaluate(self.source, self.settings), "allow")
        (self.rules / "added.rule").write_bytes(b"deny")
        self.assert_hidden_change()

    def test_08_same_file_count_and_size_different_bytes(self):
        (self.rules / "first.rule").write_bytes(b"deny")
        self.assertEqual(evaluate(self.source, self.settings), "reject")
        self.assertNotEqual(self.original, self.scan())

    def test_47_empty_notice_after_gap_is_not_evidence_of_no_change(self):
        # A watch dropped event 11. Batch 12 contains no further paths.
        (self.settings / "override").write_bytes(b"deny")
        paths = []
        self.assertFalse(paths)
        self.assertEqual(evaluate(self.source, self.settings), "reject")
        self.assertEqual(reconcile((1, 10), (1, 12), paths, self.original, self.scan),
                         "invalidate")
        self.assertEqual(reconcile((1, 10), (2, 11), paths, self.original, self.scan),
                         "invalidate")

    def test_47_unavailable_is_not_empty_and_other_roots_can_continue(self):
        self.rules.rename(self.settings / "offline")
        self.assertEqual(reconcile((1, 10), (1, 12), [], self.original, self.scan), "unknown")
        self.assertEqual(reconcile((3, 4), (3, 5), [], "another root",
                                   lambda: self.fail("unrelated scan")), "unchanged")
        (self.settings / "offline").rename(self.rules)
        self.assertEqual(reconcile((1, 10), (1, 12), [], self.original, self.scan), "confirmed")

    def test_13_cached_output_is_not_a_fresh_run(self):
        result = self.settings / "artifact"
        expected = sha256(b"ok").hexdigest()
        self.assertEqual(evidence(result, expected, False), "unavailable")
        result.write_bytes(b"no")
        self.assertEqual(evidence(result, expected, False), "mismatch")
        result.write_bytes(b"ok")
        self.assertEqual(evidence(result, expected, False), "cached")
        self.assertEqual(evidence(result, expected, True), "run-required")


if __name__ == "__main__":
    unittest.main()
