"""One path, four shapes. Keep the switch logic, replace disk and locks."""
from collections import Counter
from contextlib import nullcontext
from itertools import product
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import resolve_edits as edits
import trial


def tree(shape, value):
    return ({}, {"item": value}, {"item/": b""}, {"item/": b"", "item/child": value})[shape]


def valid(entries):
    if "item" in entries and ("item/" in entries or "item/child" in entries):
        raise AssertionError("file/subtree")
    if "item/child" in entries and "item/" not in entries:
        raise AssertionError("orphan")


def visible(base, source, work, notices, ignored=()):
    for key in (base.keys() | source.keys()) - set(ignored):
        if source.get(key) != base.get(key) and source.get(key) != work.get(key) and key not in notices:
            raise AssertionError("lost " + ("edit" if key in source else "deletion"))


class Site:
    root = Path("site")

    def stage(self, root, entries):
        valid(entries)
        self.name = "stage" + str(len(self.disk))
        self.staged = entries
        return self

    def rename(self, path):
        self.disk[path.name] = self.staged
        return path

    def write(self, root, row):
        self.row = row
        return row

    def publish(self, root, current, target, data, files, observed, staging=None, directory=None,
                unapplied=None, edits=None, shared=None):
        if directory or target not in self.disk:
            self.disk[directory or target] = files
        work = self.stage(root, edits).rename(root / ("work-" + self.name)) if edits is not None else None
        return trial._replace(root, current, target, directory, unapplied, work, shared)

    def mock(self):
        return patch.multiple(trial, _verified=lambda data, key: self.base[key],
                              _baseline=lambda root, key: self.base[key],
                              _tree=lambda path: self.disk[path.name], _check_tree=lambda *_: None,
                              _current=lambda root: self.row, _write_current=self.write,
                              _switch_lock=lambda root: nullcontext(), _stage=self.stage, _publish=self.publish)

    def work(self):
        return self.disk[trial.workspace(self.root, self.row).name]

    def choose(self, folder, key, choice):
        before, work = self.row.copy(), self.work().copy()
        row = edits.apply(edits.select(self.root, folder, key, choice))
        if row.get("state") == "held":
            if self.row != before or self.work() != work:
                raise AssertionError("changed while held")
            return
        source = self.disk[folder] if choice == "carry" else self.base[before["active"]]
        if choice == "hold" or self.work().get(key) != source.get(key):
            raise AssertionError("wrong choice")

    def start(self, a, b, left, right):
        self.row, self.disk = None, {}
        self.base = {"A": tree(a, b"zip"), "B": tree(b, b"zip")}
        for target in "AB":
            trial.install(self.root, None, target)
        self.disk.update(A=tree(left, b"left"), B=tree(right, b"right"))
        trial.restore(self.root, "B", 2, "A", None)

    def revisit(self, change):
        shared = self.row.get("shared", {})
        prior = self.disk["B"]
        work = self.work()
        notices = self.row.get("unapplied", {})
        consumed = self.row.get("resolved_previous", {})
        if change is not None:
            self.disk["B"] = tree(change, b"new")
        source = self.disk["B"]
        ignored = set(notices.get("B", {})) | {k for k in consumed if prior.get(k) == source.get(k)}
        previous = trial.workspace(self.root, self.row).name
        row = trial.restore(self.root, "A", self.row["generation"], "B", None)
        pending = row.get("unapplied", {})
        current = self.work()
        for key in ignored:
            if current.get(key) == b"right" and work.get(key) != b"right":
                raise AssertionError("revived")
        visible(self.base["B"], source, current, pending.get("B", {}), ignored)
        # New, explicit selections and edits in the work copy remain recoverable.
        for key, value in work.items():
            if value in (b"left", b"right") and current.get(key) != value and key not in pending.get(previous, {}):
                if key not in shared:
                    raise AssertionError("lost work")
        self.resolve_all()

    def resolve_all(self):
        pending = self.row.get("unapplied", {})
        keys = {key for changes in pending.values() for key in changes}
        base = self.base[self.row["active"]]
        # Only the conflicted path is being reset. Independent edits and
        # intentional, unopposed deletions must survive resolution.
        if not keys:
            return
        missing = {k for k in base if not k.endswith("/") and k not in self.work()}
        unreported = missing - keys
        for folder, changes in pending.items():
            for key in sorted(changes):
                self.choose(folder, key, "baseline")
        remaining = self.row.get("unapplied", {})
        if unreported:
            raise AssertionError("missing without notice")
        for key in keys | base.keys():
            if self.work().get(key) != base.get(key) and not any(key in group for group in remaining.values()):
                raise AssertionError("baseline mismatch")


class Shapes(unittest.TestCase):
    def test_real_replacements(self):
        for reverse, manual in ((False, False), (True, False), (True, True)):
            with self.subTest(reverse=reverse, manual=manual), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                original = "item/child" if reverse else "item"
                replacement = "item" if reverse else "item/child"
                files = {"unharness/runtime.py": b"# safe", original: b"zip"}
                first, second = (trial._archive(label, files) for label in "AB")
                a, b = map(trial._digest, (first, second))
                trial.install(root, first, a)
                trial.install(root, second, b)
                (root / a / original).write_bytes(b"left")
                (root / b / original).unlink()
                if reverse:
                    (root / b / "item").rmdir()
                else:
                    (root / b / "item").mkdir()
                (root / b / replacement).write_bytes(b"right")
                row = trial.restore(root, b, 2, a, first)
                choices = [(b, "item")] if reverse else [
                    (b, "item/child"), (b, "item/"), (b, "item"), (a, "item")]
                for folder, key in choices:
                    row = edits.apply(edits.select(root, folder, key, "baseline"))
                    self.assertNotEqual(row.get("state"), "held")
                if manual:
                    def carry():
                        return edits.apply(edits.select(root, a, original, "carry"))
                    self.assertEqual(carry()["state"], "held")
                    self.assertEqual(trial._current(root), row)
                    (trial.workspace(root, row) / "item").mkdir()
                    chosen = carry()
                    self.assertEqual((trial.workspace(root, chosen) / original).read_bytes(), b"left")
                    continue
                (root / b / replacement).write_bytes(b"newer")
                row = trial.restore(root, a, row["generation"], b, second)
                self.assertEqual(row["active"], b)
                self.assertIn(replacement, row["unapplied"][b])
                self.assertEqual((root / b / replacement).read_bytes(), b"newer")
                self.assertFalse(list(root.glob(".unpack-*")))
                if not reverse:
                    for key in sorted(row["unapplied"][b], reverse=True):
                        row = edits.apply(edits.select(root, b, key, "baseline"))
                    self.assertNotIn("unapplied", row)
                    self.assertEqual(trial._tree(trial.workspace(root, row)), files | {"unharness/": b""})
                    third = trial._archive("C", files)
                    row = trial.install(root, third, trial._digest(third))
                    self.assertNotIn("changes", row)
                    self.assertEqual(trial._tree(trial.workspace(root, row)), files | {"unharness/": b""})

    def test_sequences(self):
        site = Site()
        errors, examples, total = Counter(), {}, 0
        with site.mock():
            for shapes in product(range(4), repeat=4):
                site.start(*shapes)
                notices = site.row.get("unapplied", {})
                for folder in "AB":
                    visible(site.base[folder], site.disk[folder], site.work(), notices.get(folder, {}))
                steps = [(folder, key) for folder in "BA" for key in sorted(notices.get(folder, {}), reverse=True)]
                plans = [[]] + [[(f, k, c)] for f, k in steps for c in ("carry", "baseline", "hold")]
                if steps:
                    plans.append([(f, k, "baseline") for f, k in steps])
                initial, disk = site.row, site.disk.copy()
                for plan in plans:
                    site.row, site.disk = initial, disk.copy()
                    for step in plan:
                        site.choose(*step)
                    selected, saved = site.row, site.disk.copy()
                    for change in (None, 0, 1, 2, 3):
                        site.row, site.disk = selected, saved.copy()
                        total += 1
                        try:
                            site.revisit(change)
                        except Exception as error:
                            kind = str(error)
                            errors[kind] += 1
                            examples.setdefault(kind, (shapes, plan, change))
        self.assertFalse(errors, (total, errors, examples))
        self.assertEqual(total, 6650)


if __name__ == "__main__":
    unittest.main()
