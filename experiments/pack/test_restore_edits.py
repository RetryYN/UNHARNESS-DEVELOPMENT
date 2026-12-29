"""Recovery keeps a verified launch tree and a separate editable tree."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import trial


INDEX = "docs/design/index.md"
DOC = "REQUIREMENTS.md"


class RestoreEdits(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.files = {"unharness/runtime.py": b"# safe", INDEX: b"generated",
                      DOC: b"base", "both": b"base", "removed": b"base"}
        self.a = trial._archive("A", self.files)
        self.b = trial._archive("B", self.files | {"only-b": b"new"})
        self.old, self.new = map(trial._digest, (self.a, self.b))
        self.left = self.root / self.old
        self.right = self.root / self.new
        trial.install(self.root, self.a, self.old)

    def update(self):
        trial.install(self.root, self.b, self.new)

    def restore(self):
        originals = [trial._tree(d) for d in (self.left, self.right)]
        result = trial.restore(self.root, self.new, 2, self.old, self.a)
        self.assertEqual(result, trial._current(self.root))
        self.assertEqual([trial._tree(d) for d in (self.left, self.right)], originals)
        trial._check_tree(trial._active(self.root, result), self.files)
        return result, self.root / result.get("workspace", result.get("directory", self.old))

    def test_same_deletion(self):
        (self.left / INDEX).unlink()
        self.update()
        record, work = self.restore()
        self.assertFalse((work / INDEX).exists())
        self.assertNotIn("unapplied", record)

    def test_same_edit(self):
        (self.left / DOC).write_bytes(b"mine")
        self.update()
        record, work = self.restore()
        self.assertEqual((work / DOC).read_bytes(), b"mine")
        self.assertNotIn("unapplied", record)

    def test_delete_carried_addition_on_either_side(self):
        for name in ("left.txt", "right.txt"):
            (self.left / name).write_bytes(b"added")
        self.update()
        (self.left / "left.txt").unlink()
        (self.right / "right.txt").unlink()
        (self.right / DOC).write_bytes(b"independent")
        record, work = self.restore()
        self.assertEqual((work / DOC).read_bytes(), b"independent")
        self.assertFalse((work / "left.txt").exists())
        self.assertFalse((work / "right.txt").exists())
        self.assertNotIn("unapplied", record)

    def test_revert_carried_edit_on_either_side(self):
        for name in (DOC, "both"):
            (self.left / name).write_bytes(b"edited")
        self.update()
        (self.left / DOC).write_bytes(self.files[DOC])
        (self.right / "both").write_bytes(self.files["both"])
        record, work = self.restore()
        self.assertEqual((work / DOC).read_bytes(), self.files[DOC])
        self.assertEqual((work / "both").read_bytes(), self.files["both"])
        self.assertNotIn("unapplied", record)

    def test_revert_while_other_side_changes_again(self):
        (self.left / DOC).write_bytes(b"shared")
        self.update()
        (self.left / DOC).write_bytes(b"later")
        (self.right / DOC).write_bytes(self.files[DOC])
        (self.right / INDEX).unlink()
        record, work = self.restore()
        self.assertEqual(record["unapplied"], {
            self.old: {DOC: "edited"}, self.new: {DOC: "edited"}})
        self.assertFalse((work / INDEX).exists())

    def test_opposite_types_after_install(self):
        self.update()
        for name, file_side, dir_side in (("one", self.left, self.right), ("two", self.right, self.left)):
            (file_side / name).write_bytes(b"file")
            (dir_side / name).mkdir()
            (dir_side / name / "child").write_bytes(b"child")
        (self.right / DOC).write_bytes(b"independent")
        record, work = self.restore()
        self.assertEqual((work / DOC).read_bytes(), b"independent")
        self.assertEqual(record["unapplied"], {
            self.old: {"one": "added", "two/": "added", "two/child": "added"},
            self.new: {"two": "added", "one/": "added", "one/child": "added"}})
        self.assertFalse((work / "one").exists())
        self.assertFalse((work / "two").exists())

    def test_user_file_against_incoming_directory(self):
        (self.left / "item").write_bytes(b"local")
        self.check_type_change({"item/child": b"pack"})

    def test_user_directory_against_incoming_file(self):
        (self.left / "item").mkdir()
        (self.left / "item/child").write_bytes(b"local")
        self.check_type_change({"item": b"pack"})

    def test_replaced_parent_against_incoming_child(self):
        (self.left / INDEX).unlink()
        (self.left / "docs/design").rmdir()
        (self.left / "docs/design").write_bytes(b"local")
        self.check_type_change({"docs/design/new": b"pack"}, "docs/design/")

    def check_type_change(self, extra, conflict="item"):
        before = trial._tree(self.left)
        pack = trial._archive("B", self.files | extra)
        result = trial.install(self.root, pack, trial._digest(pack))
        self.assertEqual(result["state"], "held")
        self.assertIn(conflict, result["conflicts"])
        self.assertEqual(trial._tree(self.left), before)
        self.assertEqual(trial._current(self.root)["generation"], 1)
        self.assertEqual(list(self.root.glob(".unpack-*")), [])

    def test_recreate_carried_deletion(self):
        (self.left / INDEX).unlink()
        self.update()
        (self.right / INDEX).write_bytes(self.files[INDEX])
        record, work = self.restore()
        self.assertEqual((work / INDEX).read_bytes(), self.files[INDEX])
        self.assertNotIn("unapplied", record)

    def test_revert_in_second_workspace(self):
        self.update()
        (self.right / DOC).write_bytes(b"bad")
        _, first = self.restore()
        candidate = trial._archive("C", self.files)
        key = trial._digest(candidate)
        second = trial.workspace(self.root, trial.install(self.root, candidate, key))
        (second / DOC).write_bytes(self.files[DOC])
        record = trial.restore(self.root, key, 4, self.old, self.a)
        self.assertEqual((trial.workspace(self.root, record) / DOC).read_bytes(), self.files[DOC])
        self.assertEqual((first / DOC).read_bytes(), b"bad")
        self.assertNotIn("unapplied", record)

    def test_delete_against_different_baseline(self):
        self.b = trial._archive("B", self.files | {DOC: b"new"})
        self.new = trial._digest(self.b)
        self.right = self.root / self.new
        self.update()
        (self.right / DOC).unlink()
        record, work = self.restore()
        self.assertEqual(record["unapplied"], {self.new: {DOC: "deleted"}})
        self.assertEqual((work / DOC).read_bytes(), self.files[DOC])

    def test_edit_against_replacement_subtree(self):
        self.update()
        (self.left / DOC).write_bytes(b"edited")
        (self.right / DOC).unlink()
        (self.right / DOC).mkdir()
        (self.right / DOC / "child").write_bytes(b"new")
        record, work = self.restore()
        self.assertEqual(record["unapplied"], {
            self.old: {DOC: "edited"},
            self.new: {DOC: "deleted", DOC + "/": "added", DOC + "/child": "added"}})
        self.assertFalse((work / DOC).is_dir())

    def test_directory_deletion_kept_pending_for_new_child(self):
        self.update()
        (self.left / "docs/design/new").write_bytes(b"new")
        (self.right / INDEX).unlink()
        (self.right / "docs/design").rmdir()
        record, work = self.restore()
        self.assertEqual((work / "docs/design/new").read_bytes(), b"new")
        self.assertFalse((work / INDEX).exists())
        self.assertEqual(record["unapplied"], {self.new: {"docs/design/": "deleted"}})

    def test_mixed(self):
        (self.left / "both").write_bytes(b"left")
        (self.left / "removed").unlink()
        self.update()
        (self.right / "both").write_bytes(b"right")
        (self.right / "removed").write_bytes(b"right")
        (self.right / "only-b").write_bytes(b"edited")
        (self.right / DOC).write_bytes(b"mine")
        (self.right / INDEX).unlink()
        record, work = self.restore()
        self.assertEqual((work / DOC).read_bytes(), b"mine")
        self.assertFalse((work / INDEX).exists())
        self.assertFalse((work / "removed").exists())
        self.assertEqual((work / "both").read_bytes(), self.files["both"])
        self.assertFalse((work / "only-b").exists())
        self.assertEqual(record["unapplied"], {
            self.old: {"both": "edited", "removed": "deleted"},
            self.new: {"both": "edited", "removed": "edited", "only-b": "edited"}})
        retry = trial.install(self.root, self.a, self.old)
        self.assertNotIn("both", retry["changes"])
        self.assertEqual(retry["unapplied"], record["unapplied"])

    def test_next_install_and_restore(self):
        (self.left / INDEX).unlink()
        self.update()
        (self.right / DOC).write_bytes(b"mine")
        record, work = self.restore()
        # A user file in the work copy must never become a recovery entry point.
        (work / "unharness/runtime.py").write_bytes(b"untrusted")
        again = trial.install(self.root, self.a, self.old)
        self.assertEqual(again["generation"], record["generation"])
        self.assertEqual(again["changes"], {
            INDEX: "deleted", DOC: "edited", "unharness/runtime.py": "edited"})
        candidate = trial._archive("C", self.files)
        key = trial._digest(candidate)
        current = trial.install(self.root, candidate, key)
        self.assertEqual(current["generation"], 4)
        self.assertEqual(trial._tree(trial.workspace(self.root, current)), trial._tree(work))
        trial._check_tree(trial._active(self.root, current), self.files)
        (work / "later.txt").write_bytes(b"older side")
        restored = trial.restore(self.root, key, 4, self.old, self.a)
        self.assertEqual(restored["generation"], 5)
        self.assertNotIn("unapplied", restored)
        trial._check_tree(trial._active(self.root, restored), self.files)
        self.assertEqual(trial._tree(trial.workspace(self.root, restored)), trial._tree(work))
        self.assertEqual((self.root / (self.old + ".zip")).read_bytes(), self.a)

    def test_exit_during_work_copy(self):
        (self.left / DOC).write_bytes(b"my edit")
        self.update()
        before = trial._current(self.root)
        code = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import trial
root = Path.cwd()
write = Path.write_bytes
def interrupt(path, data):
    size = write(path, data)
    if path.name == "REQUIREMENTS.md" and data == b"my edit":
        os._exit(73)
    return size
Path.write_bytes = interrupt
trial.restore(root, sys.argv[2], 2, sys.argv[3], (root / (sys.argv[3] + ".zip")).read_bytes())
"""
        child = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", code,
                                Path(__file__).resolve().parent, self.new, self.old],
                               cwd=self.root, timeout=30)
        self.assertEqual(child.returncode, 73)
        self.assertEqual(trial._current(self.root), before)
        self.assertEqual(list(self.root.glob("work-*")), [])
        self.assertEqual((self.left / DOC).read_bytes(), b"my edit")
        self.assertEqual((self.right / DOC).read_bytes(), b"my edit")
        _, work = self.restore()
        self.assertEqual((work / DOC).read_bytes(), b"my edit")

    def test_edit_during_staging_holds_publication(self):
        self.update()
        (self.right / DOC).write_bytes(b"first")
        stage = trial._stage

        def change(root, entries):
            result = stage(root, entries)
            (self.right / DOC).write_bytes(b"latest")
            return result

        with patch.object(trial, "_stage", change):
            result = trial.restore(self.root, self.new, 2, self.old, self.a)
        self.assertEqual(result, dict(state="held", folder=self.new, changes={DOC: "edited"}))
        self.assertEqual(trial._current(self.root)["generation"], 2)
        _, work = self.restore()
        self.assertEqual((work / DOC).read_bytes(), b"latest")


if __name__ == "__main__":
    unittest.main()
