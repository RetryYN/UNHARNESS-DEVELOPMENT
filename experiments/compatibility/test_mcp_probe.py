"""Synthetic replies for the probe. No subprocess, network or MCP package required."""
import unittest

from mcp_probe import LEGACY, MODERN, METHODS, check_legacy, classify, summarize

DISCOVER, LIST = METHODS
BASE = {"resultType": "complete", "ttlMs": 0, "cacheScope": "private"}
INFO = {**BASE, "supportedVersions": [MODERN], "capabilities": {"tools": {}}}
TOOLS = {**BASE, "tools": [{"name": "submit", "inputSchema": {"type": "object"}}]}


class ProbeTests(unittest.TestCase):
    def test_both_queries_required(self):
        replies = {DISCOVER: {"result": INFO}, LIST: {"result": TOOLS}}
        self.assertEqual(summarize(replies)["status"], "queries-passed")
        replies[LIST] = {"result": {**TOOLS, "tools": []}}
        self.assertEqual(summarize(replies)["status"], "inconclusive")

    def test_rejected_parameters_do_not_negotiate_a_version(self):
        error = {"error": {"code": -32602, "message": "invalid params"}}
        report = summarize({method: error for method in METHODS})
        self.assertEqual(report["status"], "unsupported")
        for probe in report["probes"].values():
            self.assertEqual(probe, {"status": "invalid-params", "code": -32602})

    def test_version_error_requires_consistent_details(self):
        data = {"requested": MODERN, "supported": [LEGACY]}
        error = {"code": -32022, "message": "unsupported version", "data": data}
        self.assertEqual(classify(DISCOVER, {"error": error})["status"], "unsupported-version")
        for wrong in [None, {}, {**data, "supported": [MODERN]}, {**data, "requested": LEGACY}]:
            reply = {"error": {**error, "data": wrong}}
            self.assertEqual(classify(DISCOVER, reply)["status"], "invalid-reply")

    def test_invalid_success_or_unrelated_error(self):
        for change in [{"supportedVersions": [LEGACY]}, {"capabilities": {}},
                       {"resultType": None}, {"ttlMs": -1}, {"ttlMs": True}, {"cacheScope": "unknown"}]:
            self.assertEqual(classify(DISCOVER, {"result": {**INFO, **change}})["status"],
                             "invalid-reply")
        error = {"error": {"code": -32603, "message": "internal error"}}
        self.assertEqual(summarize({m: error for m in METHODS})["status"], "inconclusive")
        self.assertEqual(classify(DISCOVER, {**error, "result": INFO})["status"], "invalid-reply")

    def test_missing_cache_fields_on_either_result(self):
        for method, result in [(DISCOVER, INFO), (LIST, TOOLS)]:
            for key in ("ttlMs", "cacheScope"):
                broken = dict(result)
                del broken[key]
                self.assertEqual(classify(method, {"result": broken})["status"], "invalid-reply")

    def test_legacy_replay_and_storage_regressions(self):
        first, replay, rows = {"status": 201, "id": 1}, {"status": 200, "id": 1}, [(1, "K", "one")]
        check_legacy(first, replay, rows)
        for actual in [(first, first, rows), (first, {**replay, "id": 2}, rows),
                       (first, replay, []), (first, replay, rows + [(2, "K", "one")])]:
            with self.assertRaises(RuntimeError):
                check_legacy(*actual)
