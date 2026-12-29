"""Synthetic AG adapter and real filesystem notifications. Never contacts any provider."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from gui_notify import Signal, ag_context, ag_signal, file_signal, listen_files, notify
import test_gui_relay as fixture


class Notifications(unittest.TestCase):
    def setUp(self):
        self.case = fixture.Relay()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.case.offer()
        self.ui = self.case.ui["ag"]
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.endpoint = Signal(self.case.host.scope, "ag", 1, 400, file_signal(self.folder.name))

    def test_two_requests_one_wake_no_ack_reconnect_and_receipt(self):
        other = fixture.task_for("two", target="other")
        self.case.offer(other)
        with ThreadPoolExecutor(5) as pool:
            wake = pool.submit(listen_files, self.folder.name, set(), 3)
            sends = list(pool.map(lambda _: notify(self.ui, self.endpoint, approved=True), range(4)))
            self.assertEqual(sends.count("signalled"), 1)
            marker, = wake.result()
        self.assertEqual((Path(self.folder.name) / marker).read_bytes(), b"check-inbox\n")
        self.assertEqual(listen_files(self.folder.name, {marker}, 0), [])
        self.assertEqual(len(self.ui.listen()), 2)
        self.assertEqual(self.case.host.status("one")["phase"], "offered")
        self.case.complete("ag", other, "done")
        self.assertEqual(notify(self.ui, self.endpoint, approved=True), "signalled")
        self.assertEqual(len(listen_files(self.folder.name, {marker}, 0)), 1)

    def test_lost_delivery_is_not_retried_or_translated_to_another_route(self):
        broken = Mock(side_effect=TimeoutError())
        self.assertEqual(notify(self.ui, replace(self.endpoint, deliver=broken), approved=True), "unknown")
        self.assertEqual(notify(self.ui, self.endpoint, approved=True), "no-new-notices")
        self.assertEqual(notify(self.ui, self.endpoint, approved=True, reconnected=True), "no-new-notices")
        self.assertEqual(listen_files(self.folder.name, set(), 0), [])
        self.assertEqual(len(self.ui.listen()), 1)
        self.assertNotIn("run", self.case.host.status("one"))

    def test_progress_only_no_delivery(self):
        run = self.case.take("ag", self.case.job)
        self.ui.report("one", 1, run, "progress", "p1")
        endpoint = replace(self.endpoint, actor="codex")
        self.assertEqual(notify(self.case.source, endpoint, approved=True), "no-new-notices")
        self.assertEqual(self.case.source.listen()[0]["item"], "p1")

    def test_probe_never_returns_a_hub_address_or_token(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(ag_context(None), "unbound")
            os.environ.update(ANTIGRAVITY_CONVERSATION_ID="here", ANTIGRAVITY_CSRF_TOKEN="test-only")
            for address in ("", "127.0.0.1:0", "127.0.0.1:65536", "example.invalid:42", "localhost",
                            "localhost:0", "localhost:65536", "localhost.example.invalid:42",
                            "user" + chr(64) + "localhost:42", "http://localhost:42", "localhost:42/path"):
                os.environ["ANTIGRAVITY_LS_ADDRESS"] = address
                self.assertEqual(ag_context("here"), "no-hub")
            # The hub listens on "localhost" and documents that spelling for its own shells.
            for address in ("127.0.0.1:15", "localhost:15"):
                os.environ["ANTIGRAVITY_LS_ADDRESS"] = address
                self.assertEqual(ag_context("other"), "unbound")
                self.assertEqual(ag_context("here"), "local-hub")

    def test_ag_only_in_bound_gui_with_host_approval(self):
        run = Mock(return_value=SimpleNamespace(returncode=0))
        deliver = ag_signal(Path(self.folder.name) / "agy.exe", "synthetic-id", run=run)
        endpoint = replace(self.endpoint, deliver=deliver)
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(deliver("one"))
            self.assertEqual(notify(self.ui, endpoint, approved=False), "not-authorized")
            self.assertEqual(notify(self.ui, replace(endpoint, epoch=2), approved=True), "unbound")
            self.assertEqual(notify(self.ui, replace(endpoint, expires=11), approved=True), "not-authorized")
            run.assert_not_called()
            os.environ.update(ANTIGRAVITY_CONVERSATION_ID="synthetic-id",
                              ANTIGRAVITY_LS_ADDRESS="127.0.0.1:1", ANTIGRAVITY_CSRF_TOKEN="test-only")
            os.environ["UNRELATED"] = "other"
            self.assertEqual(notify(self.ui, endpoint, approved=True), "signalled")
            self.assertNotIn("UNRELATED", run.call_args.kwargs["env"])
        run.assert_called_once()
        args = run.call_args.args[0]
        self.assertEqual(args[1:4], ["agentapi", "send-message", "synthetic-id"])
        self.assertFalse({"--as-user", "new-conversation", "test-only"} & set(args))
        self.assertEqual(len(self.ui.listen()), 1)

    def test_absent_hub_preserves_request_and_reports_unavailable(self):
        run = Mock()
        deliver = ag_signal(Path(self.folder.name) / "agy.exe", "synthetic-id", run=run)
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(notify(self.ui, replace(self.endpoint, deliver=deliver), approved=True),
                             "unavailable")
        run.assert_not_called()
        self.assertEqual(self.ui.listen()[0]["kind"], "request")
        self.assertEqual(notify(self.ui, self.endpoint, approved=True), "no-new-notices")
        self.assertEqual(notify(self.ui, self.endpoint, approved=True, reconnected=True), "signalled")

    def test_localhost_can_request_a_fixed_receipt_only_once(self):
        binary = Path(self.folder.name) / "agy.exe"
        run = Mock(return_value=SimpleNamespace(returncode=0))
        for value in ("", "inject", "e" * 23, "e" * 25, "e" * 24 + "\n", 1):
            with self.assertRaises(ValueError):
                ag_signal(binary, "here", run=run, acknowledgment=value)
        code = "deca" * 6
        signal = replace(self.endpoint, deliver=ag_signal(binary, "here", run=run, acknowledgment=code))
        with patch.dict(os.environ, ANTIGRAVITY_CONVERSATION_ID="here",
                        ANTIGRAVITY_LS_ADDRESS="localhost:42", ANTIGRAVITY_CSRF_TOKEN="test"):
            self.assertEqual(notify(self.ui, signal, approved=True), "signalled")
            self.assertEqual(notify(self.ui, signal, approved=True), "no-new-notices")
        run.assert_called_once()
        args = run.call_args.args[0]
        self.assertEqual(args[1:4], ["agentapi", "send-message", "here"])
        self.assertTrue(args[-1].endswith(code))
        self.assertNotIn("ACK UH-" + code, args[-1])  # A displayed prompt cannot pass as its own ACK.
        self.assertNotIn("--as-user", args)
        self.assertEqual(len(self.ui.listen()), 1)
        self.assertEqual(len(self.ui.listen()), 1)
