"""A resolution applies to the saved edit, not only to the notice on screen."""
from itertools import product
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import legacy_trial
import resolve_edits as edits
from test_resolve_edits import CHILD
import trial


class Revisit(unittest.TestCase):
    def conflict(self, root, installer, left=b"left", right=b"right", base=b"base", side=True):
        files = {"unharness/runtime.py": b"# safe", "side": b"base"}
        if base is not None:
            files["doc"] = base
        self.data = [trial._archive(label, files) for label in "AB"]
        self.keys = [trial._digest(data) for data in self.data]
        for key, data, value in zip(self.keys, self.data, (left, right)):
            installer.install(root, data, key)
            doc = root / key / "doc"
            if value is None:
                doc.unlink()
            else:
                doc.write_bytes(value)
            if side:
                (root / key / "side").write_bytes(key.encode())
            self.assertEqual(trial._tree(root / key).get("doc"), value)
        if installer is legacy_trial:  # Recovery must start from a record of the old shape.
            self.assertEqual(trial._current(root),
                             dict(active=self.keys[1], generation=2, previous=self.keys[0]))
        return self.back(root, 0)

    def back(self, root, index):
        row = trial._current(root)
        return trial.restore(root, row["active"], row["generation"], self.keys[index], self.data[index])

    def test_unverified_marker_survives_repaired_backup(self):
        files = {"unharness/runtime.py": b"# safe", "doc": b"base"}
        self.data = [trial._archive(label, files) for label in "AB"]
        self.keys = [trial._digest(data) for data in self.data]
        b = self.keys[1]
        third = trial._archive("C", files)
        for value in (b"base", b"edited"):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for data, key in zip(self.data, self.keys):
                    trial.install(root, data, key)
                (root / b / "doc").write_bytes(value)
                backup = root / (b + ".zip")
                backup.write_bytes(b"broken")
                marker = {".": "unverified"}
                self.assertEqual(self.back(root, 0)["unapplied"][b], marker)
                backup.write_bytes(self.data[1])
                row = self.back(root, 1)
                self.assertEqual(row["unapplied"][b], marker)
                self.assertEqual((trial.workspace(root, row) / "doc").read_bytes(), value)
                row = trial.install(root, third, trial._digest(third))
                self.assertEqual(row["unapplied"][b], marker)
                self.assertEqual((trial.workspace(root, row) / "doc").read_bytes(), value)

    def test_discard_both_then_restore_b(self):
        for installer in (trial, legacy_trial):
            with self.subTest(installer=installer.__name__), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.conflict(root, installer, side=False)
                for key in self.keys:
                    edits.apply(edits.select(root, key, "doc", "baseline"))
                row = self.back(root, 1)
                self.assertEqual((trial.workspace(root, row) / "doc").read_bytes(), b"base")
                self.assertNotIn("unapplied", row)

    def test_choices_in_either_order(self):
        options = ("baseline", "carry", "hold")
        variants = ((b"base", b"left", b"right"), (b"base", None, b"right"),
                    (b"base", b"left", None), (None, b"left", b"right"))
        for installer, values, order, first, second, revisit in product(
                (trial, legacy_trial), variants, ((0, 1), (1, 0)), options, options, (False, True)):
            with self.subTest(installer=installer.__name__, values=values, order=order,
                              choices=(first, second), revisit=revisit), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                base, left, right = values
                self.conflict(root, installer, left, right, base)
                expected = base if left is not None and right is not None else None
                pending = set(self.keys)

                def verify():
                    row = trial._current(root)
                    work = trial._tree(trial.workspace(root, row))
                    self.assertEqual(work.get("doc"), expected)
                    notices = row.get("unapplied", {})
                    self.assertEqual({k for k in notices if "doc" in notices[k]}, pending)
                    for key, original in zip(self.keys, (left, right)):
                        self.assertEqual(notices[key]["side"], "edited")
                        self.assertEqual(trial._tree(root / key).get("doc"), original)
                    trial._check_tree(trial._active(root, row), trial._baseline(root, row["active"]))

                verify()
                for index, choice in zip(order, (first, second)):
                    if revisit and index == order[1]:
                        self.back(root, 1)
                        verify()
                    key = self.keys[index]
                    result = edits.apply(edits.select(root, key, "doc", choice))
                    if choice == "hold":
                        self.assertEqual(result["state"], "held")
                    else:
                        pending.remove(key)
                        expected = base if choice == "baseline" else (left, right)[index]
                    verify()
                for index in ((0, 1) if revisit else (1, 0, 1)):
                    self.assertEqual(self.back(root, index)["active"], self.keys[index])
                    verify()

    def test_later_edit_of_consumed_source_is_new(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.conflict(root, trial)
            for key in self.keys:
                edits.apply(edits.select(root, key, "doc", "baseline"))
            (root / self.keys[1] / "doc").write_bytes(b"later")
            row = self.back(root, 1)
            self.assertEqual((trial.workspace(root, row) / "doc").read_bytes(), b"later")

    def test_file_subtree_after_resolution(self):
        for nested, reverse, change in product((False, True), (False, True), ("edit", "add", None)):
            with self.subTest(nested=nested, reverse=reverse, change=change), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.data = [trial._archive(label, {"unharness/runtime.py": b"# safe"}) for label in "AB"]
                self.keys = [trial._digest(data) for data in self.data]
                for data, key in zip(self.data, self.keys):
                    trial.install(root, data, key)
                a, b = self.keys
                folder, file = (a, b) if reverse else (b, a)
                prefix = "item/sub/" if nested else "item/"
                (root / folder / prefix).mkdir(parents=True)
                (root / folder / prefix / "child").write_bytes(b"right")
                (root / file / "item").write_bytes(b"left")
                row = self.back(root, 0)
                for key in (b, a):
                    for name in sorted(row["unapplied"][key]):
                        result = edits.apply(edits.select(root, key, name, "carry" if key == a else "baseline"))
                self.assertNotIn("unapplied", result)
                work = trial.workspace(root, result)
                if change:
                    name = "item" if reverse else prefix + ("child" if change == "edit" else "new_file")
                    if reverse and change == "add":
                        (root / b / name).unlink()
                    (root / b / name).write_bytes(b"newer")
                row = self.back(root, 1)
                self.assertEqual(row["active"], b)
                self.assertEqual(trial._current(root), row)
                self.assertFalse(list(root.glob(".unpack-*")))
                if change:
                    self.assertEqual(row["unapplied"][b][name], "added")
                    self.assertEqual((root / b / name).read_bytes(), b"newer")
                    self.assertIn(prefix + "child" if reverse else "item", row["unapplied"][work.name])
                else:
                    self.assertNotIn("unapplied", row)
                    self.assertEqual(trial._tree(trial.workspace(root, row)), trial._tree(work))

    def test_pending_source_changed_after_partial_choice(self):
        """One side is settled, then the user changes the file behind the other side's notice."""
        changes = {"delete": (None,), "edit": (b"later",), "put back": (None, b"original")}
        for first, choice, change, before, last in product(
                (0, 1), ("carry", "baseline"), changes, (0, 1, 2), ("carry", "baseline", "hold")):
            with self.subTest(first=first, choice=choice, change=change, before=before, last=last), \
                    tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.conflict(root, trial)
                settled, other = self.keys[first], self.keys[1 - first]
                edits.apply(edits.select(root, settled, "doc", choice))
                work = (b"left", b"right")[first] if choice == "carry" else b"base"
                turns = iter((1, 0) * 4)
                for _ in range(before):
                    self.back(root, next(turns))
                for value in changes[change]:
                    if value is None:
                        (root / other / "doc").unlink()
                    else:
                        (root / other / "doc").write_bytes(value)
                    row = self.back(root, next(turns))
                    self.check_pending(root, row, other, work, "deleted" if value is None else "edited")
                    self.assertNotIn("doc", row["unapplied"][settled])
                result = edits.apply(edits.select(root, other, "doc", last))
                if last == "hold":
                    self.assertEqual(trial._current(root), row)
                    self.check_pending(root, row, other, work, "deleted" if value is None else "edited")
                    continue
                # Neither side comes back, whichever way the next recoveries go.
                work = value if last == "carry" else b"base"
                for _ in range(3):
                    self.assertEqual(trial._tree(trial.workspace(root, result)).get("doc"), work)
                    self.assertEqual(result["unapplied"], {key: {"side": "edited"} for key in self.keys})
                    result = self.back(root, next(turns))
                self.assertEqual(trial._tree(root / other).get("doc"), value)

    def check_pending(self, root, row, key, work, kind):
        self.assertEqual(row["unapplied"][key], {"doc": kind, "side": "edited"})
        self.assertEqual(trial._tree(trial.workspace(root, row)).get("doc"), work)
        for choice in ("carry", "baseline", "hold"):
            edits.select(root, key, "doc", choice)

    def test_pending_source_deleted_around_an_interrupted_choice(self):
        for first, mode, last in product((0, 1), ("before", "after"), ("carry", "baseline")):
            with self.subTest(first=first, mode=mode, last=last), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                before = self.conflict(root, trial)
                settled, other = self.keys[first], self.keys[1 - first]
                run = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", CHILD,
                                      Path(__file__).resolve().parent, mode, settled],
                                     cwd=root, timeout=30, capture_output=True)
                self.assertEqual(run.returncode, 73, run.stderr)
                if mode == "before":
                    self.assertEqual(trial._current(root), before)
                    edits.apply(edits.select(root, settled, "doc", "carry"))
                (root / other / "doc").unlink()
                row = self.back(root, 1)
                self.check_pending(root, row, other, (b"left", b"right")[first], "deleted")
                edits.apply(edits.select(root, other, "doc", last))
                row = self.back(root, 0)
                self.assertEqual(trial._tree(trial.workspace(root, row)).get("doc"),
                                 None if last == "carry" else b"base")
                self.assertEqual(row["unapplied"], {key: {"side": "edited"} for key in self.keys})

    def test_pending_source_replaced_by_a_folder(self):
        for first, last in product((0, 1), ("carry", "baseline")):
            with self.subTest(first=first, last=last), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.conflict(root, trial)
                settled, other = self.keys[first], self.keys[1 - first]
                edits.apply(edits.select(root, settled, "doc", "carry"))
                for index in (1, 0):  # Past the turn that still compares B as the previous folder.
                    self.back(root, index)
                (root / other / "doc").unlink()
                (root / other / "doc").mkdir()
                (root / other / "doc/new").write_bytes(b"later")
                row = self.back(root, 1)
                self.assertEqual(row["unapplied"][other], {
                    "doc": "deleted", "doc/": "added", "doc/new": "added", "side": "edited"})
                for name in (("doc", "doc/", "doc/new") if last == "carry" else ("doc/new", "doc/", "doc")):
                    row = edits.apply(edits.select(root, other, name, last))
                    self.assertNotIn("state", row)
                for index in (0, 1):
                    tree = trial._tree(trial.workspace(root, row))
                    self.assertEqual({n: tree[n] for n in tree if n.startswith("doc")},
                                     {"doc/": b"", "doc/new": b"later"} if last == "carry" else {"doc": b"base"})
                    self.assertEqual(row["unapplied"], {key: {"side": "edited"} for key in self.keys})
                    row = self.back(root, index)

    def test_unreadable_pending_source_does_not_block_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.conflict(root, trial)
            a, b = self.keys
            edits.apply(edits.select(root, b, "doc", "carry"))
            aside = (root / a).rename(root / "aside")
            for index in (1, 0):  # The second turn also has to unpack A again.
                row = self.back(root, index)
                self.assertEqual(row["active"], self.keys[index])
                self.assertEqual(row["unapplied"][a], {"doc": "edited", "side": "edited"})
                self.assertEqual((trial.workspace(root, row) / "doc").read_bytes(), b"right")
            self.assertEqual((aside / "doc").read_bytes(), b"left")

    def test_choose_again_after_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.conflict(root, trial)
            edits.apply(edits.select(root, self.keys[1], "doc", "carry"))
            self.back(root, 1)
            edits.apply(edits.select(root, self.keys[0], "doc", "carry"))
            row = self.back(root, 0)
            self.assertEqual((trial.workspace(root, row) / "doc").read_bytes(), b"left")
            self.assertEqual(row["unapplied"], {k: {"side": "edited"} for k in self.keys})


if __name__ == "__main__":
    unittest.main()
