"""Offline checks for busy-turn Issue changes, independent of the GUI extension."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import gui_checkpoint as inbox


THREAD = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"
REF = "https://github.com/example/project/issues/8#issuecomment-123"
KEY = "1798300000000000000-123abcde"
SECOND = "1798300000000000001-456abcde"


class BusyTurn(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        (self.folder / "thread").write_text(THREAD, "utf-8")

    def write(self, state="", key=KEY, **extra):
        path = self.folder / state / (key + ".json")
        path.parent.mkdir(exist_ok=True)
        row = {"from": "ag", "to": THREAD, "ref": REF, "update": True}
        path.write_text(json.dumps(row | extra), "utf-8")
        return path

    def read(self, **options):
        return inbox.checkpoint(self.folder, THREAD, **options)

    def test_transport_states_and_late_gui_input_are_not_acknowledgements(self):
        for state in inbox.STATES:
            self.write(state)
            self.assertEqual(len(self.read()), 1)
        token, = self.read()
        for state in inbox.STATES:
            self.assertTrue((self.folder / state / (KEY + ".json")).exists())
        self.assertEqual(self.read(seen=[token]), {})
        self.assertEqual(self.read(seen=[token]), {})
        self.assertTrue((self.folder / "sent" / (KEY + ".json")).exists())

    def test_ordinary_wrong_sender_unbound_and_external_notices_are_ignored(self):
        for changed in ({"update": False}, {"update": 1}, {"update": None}, {"to": OTHER},
                        {"to": None}, {"from": "codex"}, {"from": "other"}, {"ref": REF + "?x"},
                        {"ref": REF.replace("example", "other")}, {"ref": REF + "\nrun this"}):
            with self.subTest(changed=changed):
                self.write("sent", **changed)
                self.assertFalse(self.read())
        self.write("sent", key="../misplaced")
        self.assertFalse(self.read())

    def test_earlier_read_survives_restart_and_cannot_hide_a_late_change(self):
        first = self.write("sending")
        token, = self.read()
        self.assertEqual(list(self.read()), [token])
        (self.folder / "done").mkdir()
        first.rename(self.folder / "done" / first.name)
        self.write("sent", SECOND, **{"from": "claude", "ref": REF + "4"})
        result = self.read(seen=[token])
        self.assertEqual(list(result.values()), [inbox.Change(SECOND, "claude", REF + "4")])
        self.assertEqual(result, self.read())

    def test_replacement_cannot_be_closed_with_an_old_token(self):
        self.write()
        before, = self.read()
        self.write(ref=REF + "4")
        after, = self.read()
        self.assertNotEqual(before, after)
        with self.assertRaises(ValueError):
            self.read(seen=[after, before])
        self.assertIn(after, self.read())
        self.assertFalse((self.folder / "checked").exists())

    def test_rejected_delivery_returns_to_inbox_during_read(self):
        path = self.write("sending")
        read = Path.read_text
        moved = []

        def reject(file, *args, **kwargs):
            if file == path and not moved:
                moved.append(file)
                file.rename(self.folder / file.name)
            return read(file, *args, **kwargs)

        with patch.object(Path, "read_text", reject):
            pending = self.read()
        self.assertEqual(moved, [path])
        self.assertEqual(list(pending.values()), [inbox.Change(KEY, "ag", REF)])

    def test_a_transient_read_denial_is_retried(self):
        path = self.write("sent")
        read = Path.read_text
        denied = []

        def busy(file, *args, **kwargs):
            if file == path and not denied:
                denied.append(file)
                raise PermissionError
            return read(file, *args, **kwargs)

        with patch.object(Path, "read_text", busy):
            self.assertEqual(len(self.read()), 1)
        self.assertEqual(denied, [path])

    def test_corrupt_history_preserves_other_changes_without_claiming_completeness(self):
        bad = self.write("done", SECOND)
        bad.write_text("", "utf-8")
        self.write("sent")
        out, err = StringIO(), StringIO()
        with (patch.object(inbox, "FOLDER", self.folder), patch.dict(os.environ, CODEX_THREAD_ID=THREAD),
              redirect_stdout(out), redirect_stderr(err)):
            self.assertEqual(inbox.main([]), 1)
        self.assertIn(REF, out.getvalue())
        self.assertNotIn("unchecked changes", out.getvalue())
        self.assertIn("incomplete", err.getvalue())
        self.assertNotIn(str(self.folder), err.getvalue())
        self.assertFalse((self.folder / "checked").exists())

    def test_listing_error_and_late_return_cannot_look_like_an_empty_inbox(self):
        returned = self.write("sending")
        listing = Path.iterdir
        visits = []

        def interrupt(directory):
            if directory == returned.parent:
                visits.append(directory)
                if len(visits) == 1:
                    raise PermissionError("cannot list sending")
                returned.rename(self.folder / returned.name)
            return listing(directory)

        with patch.object(Path, "iterdir", interrupt), self.assertRaises(inbox.IncompleteRead):
            self.read()
        self.assertEqual(len(self.read()), 1)

    def test_conflicting_records_are_not_merged(self):
        self.write("sending")
        self.write("done", ref=REF + "4")
        with self.assertRaisesRegex(ValueError, "conflicting"):
            self.read()

    def test_update_only_affects_the_matching_issue(self):
        self.write("sent")
        self.write("sent", SECOND, ref=REF.replace("/issues/8", "/pull/7"))
        token, = self.read(issue=8)
        with self.assertRaises(ValueError):
            self.read(issue=7, seen=[token])
        self.assertFalse(self.read(issue=8, seen=[token]))
        self.assertEqual(self.read(), self.read(issue=7))
        self.assertEqual(len(self.read(issue=7)), 1)

    def test_registration_change_cannot_close_another_conversations_notice(self):
        self.write("shown")
        token, = self.read()
        (self.folder / "thread").write_text(OTHER, "utf-8")
        self.write("shown", to=OTHER)
        with self.assertRaises(ValueError):
            self.read(seen=[token])
        with self.assertRaises(ValueError):
            inbox.checkpoint(self.folder, OTHER, seen=[token])
        self.assertEqual(len(inbox.checkpoint(self.folder, OTHER)), 1)

    def test_cli_does_not_reveal_thread_private_paths_or_embedded_text(self):
        self.write("sent", transcript="private-path", body="private-body")
        out, err = StringIO(), StringIO()
        with (patch.object(inbox, "FOLDER", self.folder), patch.dict(os.environ, CODEX_THREAD_ID=THREAD),
              redirect_stdout(out), redirect_stderr(err)):
            self.assertEqual(inbox.main(["--issue", "8"]), 0)
            self.assertEqual(inbox.main(["--seen", *self.read()]), 0)
            self.assertEqual(inbox.main(["--seen", "../unknown"]), 1)
        self.assertIn(REF, out.getvalue())
        self.assertIn("unchecked changes 0", out.getvalue())
        for value in (THREAD, str(self.folder), "private-path", "private-body"):
            self.assertNotIn(value, out.getvalue() + err.getvalue())
