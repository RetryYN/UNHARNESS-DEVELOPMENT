"""Compare the disposable host's observations with the AT-10, AT-11 and AT-70 invariants."""
from importlib.util import find_spec
import json
from pathlib import Path
import subprocess
import sys
import unittest

from observe_runtime import probe_source


@unittest.skipUnless(sys.platform == "linux" and hasattr(sys, "monitoring") and find_spec("mcp"),
                     "Linux, CPython 3.12+ and the optional MCP SDK")
class Reconnect(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Fresh interpreter: never reuse a runtime imported by another experiment.
        probe = Path(__file__).with_name("reconnect.py")
        result = subprocess.run([sys.executable, "-B", str(probe), *probe_source()],
                                capture_output=True, text=True, timeout=150)
        if result.returncode:
            raise RuntimeError(result.stderr[-1500:])
        cls.data = json.loads(result.stdout)
        cls.cases, cls.versions = cls.data["cases"], cls.data["versions"]

    def test_disconnected_transport_preserves_exactly_one_result(self):
        states = {"mcp-claim": "claimed", "mcp-active": "running",
                  "mcp-reply": "finished", "cli-reply": "finished"}
        for key, prior in states.items():
            with self.subTest(case=key):
                trial = self.cases[key]
                self.assertFalse(trial["killed"])
                self.assertEqual(trial["before"]["ledger"], [trial["during"]])
                self.assertEqual(trial["during"]["state"], prior)
                self.assertEqual(trial["status"], trial["replay"])
                self.assertEqual(trial["status"], trial["final"])
                self.assertEqual(trial["status"]["state"], "finished")
                self.assertEqual(trial["status"]["code"], 0)
                after = trial["after"]
                self.assertEqual(after["registrations"], 1)
                self.assertEqual(after["ledger"], [trial["status"]])
                pid, = after["starts"]
                self.assertEqual(after["exits"], [[pid, 0]])
        self.assertIn(self.cases["mcp-active"]["signal"], {"R", "S", "D"})

    def test_receiver_loss_does_not_infer_completion_or_restart(self):
        for key, state, starts in (("lost-claim", "claimed", 0), ("lost-exit", "running", 1)):
            with self.subTest(case=key):
                trial = self.cases[key]
                self.assertTrue(trial["killed"])
                self.assertEqual(trial["before"], trial["after"])
                self.assertEqual(len(trial["after"]["starts"]), starts)
                self.assertEqual(trial["after"]["ledger"], [trial["final"]])
                for action in ("during", "status", "replay", "final"):
                    self.assertEqual(trial[action]["state"], state)
                    self.assertIsNone(trial[action]["code"])
        last = self.cases["lost-exit"]["after"]
        self.assertEqual(last["exits"], [[last["starts"][0], 0]])

    def test_revoked_history_and_rebinding(self):
        for case in self.cases.values():
            self.assertEqual(case["denied"], [{"state": "not_found"}] * 4)
        self.assertEqual(self.versions["different"], "rejected")

    def test_legacy_compatibility_and_negotiation(self):
        v = self.versions
        self.assertTrue(v["fallback"])
        self.assertNotEqual(v["fallback"], "2099-01-01")
        self.assertEqual(set(v["tools"]), {"dispatch", "status"})
        self.assertEqual(v["legacy"]["state"], "finished")
        self.assertEqual(v["legacy"]["code"], 0)
        self.assertEqual(v["legacy"], v["legacy_status"])
        self.assertEqual(v["final"]["ledger"], [v["legacy"]])
        self.assertEqual(len(v["final"]["starts"]), 1)

    def test_unsupported_mode_has_no_side_effect(self):
        v = self.versions
        for method in ("server/discover", "tools/list"):
            self.assertIn(v[method], (-32602, -32022))
        self.assertIn(v["tools/call"].get("error"), (-32602, -32022))
        for key in ("direct_effect", "mixed_effect"):
            self.assertEqual(v[key]["starts"], [])
            self.assertEqual(v[key]["ledger"], [])
        for method in ("mixed", "mixed_status"):
            self.assertIn(v[method].get("error"), ("tool", -32602, -32022))
