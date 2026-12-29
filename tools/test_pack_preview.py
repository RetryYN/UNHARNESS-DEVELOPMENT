"""Synthetic checks for the offline Pack preview, separate from real #7 runtime evidence."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from pack_preview import lookup, preview, simulate


class PackPreview(unittest.TestCase):
    def setUp(self):
        self.policy = {"name": "unharness", "bin": "unharness",
                       "profile_pointer": "/unharness/artifactProfile", "profile": "pack",
                       "repository_policy": "omit-until-configured", "implicit_origin_allowed": False}
        self.proposal = {"state": "preview", "applied": False, "target": "example-owner/UNHARNESS",
                         "slug": "unharness", "pack_target": None, "generated_package": self.policy}
        self.expected = {"name": "unharness", "bin": {"unharness": "./src/cli.ts"},
                         "unharness": {"artifactProfile": "pack"}}

    def dry_run(self):
        with patch("pack_preview.identity_plan.plan", return_value=self.proposal):
            return preview("synthetic")

    def test_preview_without_external_io(self):
        with (patch.dict(os.environ, {"DEMO_AGENT_UPDATE_CHECK_REMOTE": "SECRET",
                                     "UNHARNESS_UPDATE_CHECK_REMOTE": "SECRET"}),
              patch("subprocess.Popen", side_effect=AssertionError("spawn")),
              patch("socket.socket", side_effect=AssertionError("socket")),
              patch("builtins.open", side_effect=AssertionError("file")),
              patch("io.open", side_effect=AssertionError("file"))):
            report = self.dry_run()
            self.assertEqual(report, self.dry_run())
        self.assertEqual(report["state"], "preview")
        self.assertFalse(report["applied"])
        self.assertEqual(report["package_identity"], self.expected)
        self.assertNotIn("SECRET", json.dumps(report))
        self.assertEqual(report["update"], {"state": "hold", "reason": "pack-target-unset"})
        self.assertIn("network-observation", report["not_run"])
        probe = report["simulation"]
        self.assertEqual(probe["local_requests"], 1)
        self.assertEqual(probe["legacy_control"], "rejected")
        self.assertEqual([s["release"] for s in probe["steps"]], ["A", "B", "A"])
        a, b, restored = [s["manifest_sha256"] for s in probe["steps"]]
        self.assertEqual(a, restored)
        self.assertNotEqual(a, b)

    def test_no_implicit_or_external_route(self):
        requests = []
        self.assertIsNone(lookup(None, requests))
        for target in ("", "origin", "cache", "manifest", "memory:local-pack/other",
                       "https://example.invalid/test", "git" + chr(64) + "github.com:example-owner/DEMOAPP-MIGRATION.git",
                       "https://github.com/example-source/DEMO_AGENT-HARNESS-Pack"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                lookup(target, requests)
        self.assertEqual(requests, [])
        self.assertEqual(lookup("memory:local-pack", requests), "B")
        self.assertEqual(requests, ["memory:local-pack"])

    def test_regenerated_repository_and_legacy_references(self):
        for injected in ({"repository": {"url": "https://example.invalid/new"}},
                         {"scripts": {"test": "gh release download -R example-source/old"}},
                         {"cache": "https://github.com/%65xample-source/new"}):
            with self.subTest(injected=injected), self.assertRaisesRegex(ValueError, "unexpected-pack"):
                simulate({**self.expected, **injected})

    def test_invalid_identity_stops_before_simulation(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / ".git").mkdir()
            result = preview(root)
            self.assertEqual(result["state"], "hold")
            self.assertNotIn("simulation", result)
            self.assertNotIn(str(root), json.dumps(result))
        for change in ({"pack_target": "https://example.invalid/SECRET"},
                       {"generated_package": {**self.policy, "implicit_origin_allowed": True}},
                       {"generated_package": {**self.policy, "repository_policy": "manifest"}},
                       {"generated_package": {**self.policy, "profile_pointer": "/demoAgent/artifactProfile"}},
                       {"generated_package": {**self.policy, "name": "demo-agent"}}):
            with self.subTest(change=change), patch.dict(self.proposal, change):
                result = self.dry_run()
                self.assertEqual(result["state"], "hold")
                self.assertNotIn("simulation", result)
                self.assertNotIn("SECRET", json.dumps(result))

    def test_missing_positive_or_negative_control_is_not_success(self):
        with patch("pack_preview.lookup", return_value=None):
            self.assertEqual(self.dry_run()["blockers"], ["missed-negative-control"])
        with patch("pack_preview.lookup", side_effect=[None, ValueError("forbidden-destination"), "B"]):
            self.assertEqual(self.dry_run()["blockers"], ["missing-or-unexpected-fixture-request"])


if __name__ == "__main__":
    unittest.main()
