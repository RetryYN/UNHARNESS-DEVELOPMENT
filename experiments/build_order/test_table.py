"""表の下書きが、判定の区別と入力の食い違いを落とさないことを小例で確かめる。"""
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from order import load
from table import findings, for21, pairs, removal_order, remove_one, report, split

ROWS = load([Path(__file__).with_name("pr_merge.json")])


def row(ident, guarantee, needs=(), **extra):
    return dict(ROWS["gate-judge"], id=ident, part=ident, guarantee=guarantee, needs=list(needs),
                removal="removable", used_by=[], frees=[], **extra)


class TableTest(unittest.TestCase):
    def test_unobserved_external_condition_is_held_not_rejected(self):
        rows = {"a": row("a", "A", [["ext:event"]]), "b": row("b", "B", [["a"]])}
        self.assertEqual(remove_one(rows, "a")[0], "保留")
        self.assertEqual(remove_one(rows, "a", {"ext:event"})[0], "不成立")  # 成立すれば保証の喪失が出る

    def test_pairs_ignore_removal_class_and_consumers(self):
        rows = {i: row(i, "G") | {"removal": "keep", "used_by": ["unknown:x"]} for i in "ab"}
        self.assertEqual([p[:2] for p in pairs(rows)], [("a", "b")])

    def test_inconsistent_rows_are_listed_without_being_changed(self):
        rows = {"a": row("a", "A") | {"used_by": ["b", "画面"]}, "b": row("b", "B"),
                "c": row("c", "C", [["b"]])}
        found = "\n".join(findings(rows))
        for text in ("used_by の b は needs に", "c の needs にあるが used_by に無い", "画面 は行の id でも", "置換先の行が無い"):
            self.assertIn(text, found)
        self.assertEqual(rows["a"]["used_by"], ["b", "画面"])

    def test_assumed_replacement_is_kept_apart_from_confirmed_rows(self):
        rows = {"old": row("old", "G") | {"removal": "replace_then_remove"},
                "new": row("new", "G") | {"basis": "assumed", "removal": "keep"}}
        sure, unsure = split(rows)
        self.assertEqual(([s[0] for s in sure], [u[0] for u in unsure]), ([], ["old", "new"]))
        self.assertEqual((removal_order(rows, set(rows)), removal_order(rows, {"old"})), (["old"], []))
        self.assertIn("old の代わり: new", for21(rows))

    def test_output_for_the_issue_keeps_the_warnings(self):
        rows = {"b": row("b", "B"), "c": row("c", "C", [["b"]])}
        self.assertIn("- b: c の needs にあるが used_by に無い", for21(rows))

    def test_draft_matches_the_output_from_the_pinned_cases(self):
        here = Path(__file__).resolve().parent
        draft = (here / "cases_draft.md").read_text(encoding="utf-8")
        pins = re.findall(r"`([0-9a-f]{40})` の `cases/(\w+\.json)`", draft)
        self.assertEqual(len(pins), 3)
        with tempfile.TemporaryDirectory() as folder:
            paths = []
            for blob, name in pins:  # 下書きは、固定した内容（git blob の SHA-1、改行は LF）の事例から作ったもの
                raw = (here / "cases" / name).read_bytes().replace(b"\r\n", b"\n")
                self.assertEqual(hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest(), blob, name)
                paths.append(shutil.copy(here / "cases" / name, folder))
            made = subprocess.check_output([sys.executable, "-B", str(here / "table.py"), "--for21", *paths])
        self.assertEqual(draft.split("## 事例ごとの表（出力）\n\n", 1)[1].rstrip(), made.decode("utf-8").rstrip())

    def test_report_has_every_row(self):
        text = report(ROWS)
        self.assertTrue(all(f"| {ident}（" in text for ident in ROWS))


if __name__ == "__main__":
    unittest.main()
