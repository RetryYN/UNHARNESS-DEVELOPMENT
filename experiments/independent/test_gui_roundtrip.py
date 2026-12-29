"""Synthetic peers exercising only the local transport. No assistant is launched."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import gui_roundtrip as probe


class Probe(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        directory = patch.object(probe.tempfile, "gettempdir", return_value=temp.name)
        directory.start()
        self.addCleanup(directory.stop)
        self.trial = probe.create()
        self.assertTrue((Path(temp.name) / self.trial).is_dir())

    def test_six_replies_not_process_or_delivery_counts(self):
        with ThreadPoolExecutor(3) as pool:
            joins = list(pool.map(lambda a: probe.probe(self.trial, "join", a, seconds=5), probe.PEERS))
        original = probe.probe(self.trial, "status")["directions"]
        self.assertEqual(len(original), 6)
        self.assertTrue(all(not d["read_at"] and not d["received_at"] for d in original))
        for actor, result in zip(probe.PEERS, joins):
            with self.assertRaises(ValueError):
                probe.probe(self.trial, "reply", actor, ["invalid", "code"])
            self.assertEqual(probe.probe(self.trial, "join", actor), result)
            for _ in range(2):
                probe.probe(self.trial, "reply", actor, result["reply_with"])
        for actor in probe.PEERS:
            outcome = probe.probe(self.trial, "collect", actor)
            self.assertEqual(set(outcome["received"]), set(probe.PEERS)-{actor})
        complete = probe.probe(self.trial, "status")["directions"]
        self.assertEqual(len(complete), 6)
        self.assertTrue(all(d["read_at"] and d["received_at"] >= d["read_at"] for d in complete))

    def test_no_peer_no_response_wrong_workspace_and_expiry(self):
        self.assertEqual(probe.probe(self.trial, "join", "codex"), {"waiting": "join"})
        with self.assertRaises(ValueError):
            probe.probe(self.trial, "reply", "claude", ["", ""])
        with patch.object(probe, "ROOT", Path("unrelated")):
            with self.assertRaises(ValueError):
                probe.probe(self.trial, "join", "ag")
        with patch.object(probe, "now_ms", return_value=2**60):
            with self.assertRaises(ValueError):
                probe.probe(self.trial, "join", "ag")
            self.assertEqual(len(probe.probe(self.trial, "status")["directions"]), 2)

    def test_two_peers_can_exchange_before_third_arrives(self):
        def send(action, peer=None, codes=()):
            return probe.probe(self.trial, action, peer, codes)
        send("join", "codex")
        early = send("join", "claude")["reply_with"]
        self.assertEqual(len(early), 1)
        send("reply", "codex", send("join", "codex")["reply_with"])
        # A third peer joining later cannot invalidate a previously displayed code.
        late = send("join", "ag")["reply_with"]
        self.assertEqual(send("reply", "claude", early), {"waiting": "collect", "received": ["codex"]})
        send("collect", "codex")
        self.assertEqual(sum(bool(m["received_at"]) for m in send("status")["directions"]), 2)
        send("reply", "claude", early)
        for peer in ("codex", "claude"):
            rest = send("join", peer)["reply_with"]
            self.assertEqual(len(rest), 1)
            send("reply", peer, rest)
        send("reply", "ag", late)
        for peer in probe.PEERS:
            self.assertEqual(send("join", peer), {"already_replied": True})
            self.assertEqual(len(send("collect", peer)["received"]), 2)
        self.assertTrue(all(m["received_at"] for m in send("status")["directions"]))
