"""Real files and separate switch processes for resolving recovery notices."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import resolve_edits as edits
import trial


CHILD = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import resolve_edits as edits
import trial
root = Path.cwd()
mode, folder = sys.argv[2:]
if mode == "update":
    data = Path("../C.zip").read_bytes()
    result = trial.install(root, data, trial._digest(data))
else:
    selection = edits.select(root, folder, "doc", "carry")
    replace = os.replace
    def interrupt(src, dst):
        if mode == "before":
            os._exit(73)
        replace(src, dst)
        if mode == "after":
            os._exit(73)
    os.replace = interrupt
    result = edits.apply(selection)
if not result or result.get("generation") != 4:
    raise AssertionError(result)
"""


class ResolveEdits(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "site"
        self.root.mkdir()
        self.files = {"unharness/runtime.py": b"# safe", "doc": b"base", "other": b"original"}
        a, b, self.c = [trial._archive(label, self.files) for label in "ABC"]
        (self.root.parent / "C.zip").write_bytes(self.c)
        self.a, self.b = trial._digest(a), trial._digest(b)
        trial.install(self.root, a, self.a)
        self.assertEqual(edits.check_legacy(self.root), "compatible")
        (self.root / self.a / "doc").write_bytes(b"left")
        (self.root / self.a / "other").unlink()
        trial.install(self.root, b, self.b)
        (self.root / self.b / "doc").write_bytes(b"right")
        (self.root / self.b / "other").write_bytes(b"changed")
        self.record = trial.restore(self.root, self.b, 2, self.a, a)
        self.work = trial.workspace(self.root, self.record)
        self.originals = {key: trial._tree(self.root / key) for key in (self.a, self.b)}

    def tearDown(self):
        for key, tree in self.originals.items():
            self.assertEqual(trial._tree(self.root / key), tree)
        trial._check_tree(trial._active(self.root, trial._current(self.root)), self.files)

    def select(self, choice="carry"):
        return edits.select(self.root, self.b, "doc", choice)

    def child(self, mode, code=0):
        result = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", CHILD,
                                 Path(__file__).resolve().parent, mode, self.b],
                                cwd=self.root, timeout=30, capture_output=True)
        self.assertEqual(result.returncode, code, result.stderr)

    def check_choice(self):
        record = trial._current(self.root)
        self.assertEqual(record["generation"], 4)
        self.assertEqual(record["previous"], self.b)
        self.assertEqual(record["unapplied"], {
            self.a: {"doc": "edited", "other": "deleted"}, self.b: {"other": "edited"}})
        self.assertEqual((trial.workspace(self.root, record) / "doc").read_bytes(), b"right")
        self.assertEqual((self.work / "doc").read_bytes(), b"base")

    def test_each_choice_and_last_notice(self):
        self.assertEqual(edits.apply(self.select("hold"))["state"], "held")
        self.assertEqual(trial._current(self.root), self.record)
        edits.apply(self.select())
        self.check_choice()
        result = edits.apply(edits.select(self.root, self.a, "doc", "baseline"))
        self.assertEqual((trial.workspace(self.root, result) / "doc").read_bytes(), b"base")
        result = edits.apply(edits.select(self.root, self.b, "other", "carry"))
        self.assertEqual((trial.workspace(self.root, result) / "other").read_bytes(), b"changed")
        result = edits.apply(edits.select(self.root, self.a, "other", "carry"))
        self.assertNotIn("unapplied", result)
        self.assertFalse((trial.workspace(self.root, result) / "other").exists())
        self.assertEqual(edits.check_legacy(self.root), "held")

    def test_work_edit_after_selection(self):
        choice = self.select()
        (self.work / "doc").write_bytes(b"later")
        self.assertEqual(edits.apply(choice)["state"], "held")
        self.assertEqual(trial._current(self.root), self.record)
        self.assertEqual((self.work / "doc").read_bytes(), b"later")

    def test_source_edit_after_selection(self):
        choice = self.select()
        (self.root / self.b / "doc").write_bytes(b"later")
        self.originals[self.b]["doc"] = b"later"
        self.assertEqual(edits.apply(choice)["state"], "held")
        self.assertEqual(trial._current(self.root), self.record)

    def test_unrelated_edit_during_staging(self):
        choice = self.select()
        stage = trial._stage

        def write_then_edit(*args):
            result = stage(*args)
            (self.work / "new").write_bytes(b"late")
            return result

        with patch.object(trial, "_stage", write_then_edit):
            self.assertEqual(edits.apply(choice)["state"], "held")
        self.assertEqual(trial._current(self.root), self.record)
        self.assertEqual((self.work / "new").read_bytes(), b"late")

    def test_carry_only_the_selected_directory_entry(self):
        source = self.root / self.b / "extra"
        source.mkdir()
        (source / "file").write_bytes(b"extra")
        self.originals[self.b] = trial._tree(self.root / self.b)
        self.record["unapplied"][self.b].update({"extra/": "added", "extra/file": "added"})
        trial._write_current(self.root, self.record)
        child = edits.select(self.root, self.b, "extra/file", "carry")
        self.assertEqual(edits.apply(child)["state"], "held")
        result = edits.apply(edits.select(self.root, self.b, "extra/", "carry"))
        self.assertEqual(list((trial.workspace(self.root, result) / "extra").iterdir()), [])
        self.assertIn("extra/file", result["unapplied"][self.b])

    def race(self, mode, operation):
        stage = trial._stage

        def interleave(*args):
            result = stage(*args)
            if trial._current(self.root) == self.record:
                self.child(mode)
            return result
        with patch.object(trial, "_stage", interleave):
            return operation()

    def test_update_wins(self):
        choice = self.select()
        result = self.race("update", lambda: edits.apply(choice))
        self.assertEqual(result["state"], "held")
        record = trial._current(self.root)
        self.assertEqual(record["active"], trial._digest(self.c))
        self.assertEqual(record["unapplied"], self.record["unapplied"])
        self.assertEqual(trial._tree(trial.workspace(self.root, record)), trial._tree(self.work))

    def test_choice_wins(self):
        result = self.race("apply", lambda: trial.install(self.root, self.c, trial._digest(self.c)))
        self.assertIsNone(result)
        self.check_choice()

    def test_exit_before_switch(self):
        self.child("before", 73)
        self.assertEqual(trial._current(self.root), self.record)
        edits.apply(self.select())
        self.check_choice()

    def test_exit_after_switch(self):
        choice = self.select()
        self.child("after", 73)
        self.assertEqual(edits.apply(choice)["state"], "held")
        self.check_choice()

    def test_legacy_check(self):
        result = subprocess.run([sys.executable, "-B", edits.__file__, self.root],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual((result.returncode, result.stdout.strip()), (1, "held"))
        self.assertEqual(trial._current(self.root), self.record)
        self.record["previous_workspace"] = self.record.pop("workspace")
        trial._write_current(self.root, self.record)
        self.assertEqual(edits.check_legacy(self.root), "held")


if __name__ == "__main__":
    unittest.main()
