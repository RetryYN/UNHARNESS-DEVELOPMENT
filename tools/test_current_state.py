import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import current_state
from current_state import BEGIN, END, place, render

BODY = "\r\n".join(["## 現在地", "", "- **目的**: A", "- **今の状態**: old", "- **待ちの理由と次の担当**: old",
                    "- **報告の見方**: B", "", "---", "", "- **今の状態**: original text"])


def intake(**integration):
    row = dict(number=7, kind="candidate", ready=False, review="未確認", ci="未確認",
               next=[dict(who="独立査読者", resume="a|b\n<!-- x --> @y")] * 2)
    ready = dict(number=8, kind="candidate", ready=True, ready_since_ms=1, review="pass", ci={"passed": 2},
                 checked=True, draft=False, route="direct", in_main=False, hold=None,
                 next=[dict(who="統合担当", resume="c")])
    return dict(status="ok", timing=dict(report_ms=0),
                integration=dict(base="a" * 40, pulls=[row, ready], missing_pulls=[], invalid_rows=[]) | integration)


class Render(unittest.TestCase):
    def test_each_pull_request_shows_who_is_next(self):
        text = render(intake())
        self.assertIn("Open PR 2件、うち合流可 1件", text)
        self.assertIn("| #7 | 個別候補 | 不明 | 不明 | 独立査読者: a\\|b &lt;!-- x --> &#64;y |", text)
        self.assertIn("| #8 | 個別候補（合流可、1970-01-01 09:00 JST から） | 合格 | passed 2 | 統合担当: c |", text)
        self.assertIn("取得 不明", text)

    def test_missing_records_are_not_counted_or_guessed(self):
        text = render(intake(missing_pulls=[9]))
        self.assertIn("取得できないPR: #9", text)
        self.assertNotIn("合流可 1件", text)
        for broken in ({}, dict(status="未確認", integration=dict(status="未確認"))):
            with self.subTest(broken=broken):
                self.assertIn("Open PR の待ち状態: 不明", render(broken))
                self.assertIn("取りこぼし確認: 不明", render(broken))

    def test_ready_is_shown_only_when_nothing_contradicts_it(self):
        good = intake()["integration"]["pulls"][1]
        wrong = dict(kind=("source", "proposal", "未確認", None), review=("reject", "未確認", "missing", None),
                     ci=("未確認", {}, {"failed": 1}, {"passed": 1, "stale": 1}, ["成功"], None),
                     checked=(False, None), draft=(True, None), route=("outside", None), in_main=(True, None),
                     hold=({"reason": "x"},))
        rows = [good | {key: value} for key, values in wrong.items() for value in values]
        rows += [{k: v for k, v in good.items() if k != key} for key in wrong if key != "hold"]
        cases = [dict(pulls=[row]) for row in rows]
        cases += [dict(pulls=[good], missing_pulls=[9]), dict(pulls=[good], invalid_rows=[{}])]
        for case in cases:
            with self.subTest(case=case):
                text = render(intake(**case))
                self.assertNotIn("（合流可、", text)
                self.assertNotIn("うち合流可 1件", text)
                self.assertIn("（合流可否は不明）", text)

    def test_listed_checks_and_backslashes_keep_the_table(self):
        row = dict(number=7, ci=["設計CI 成功", "回帰CI|失敗"], next=[dict(who="a\\", resume="b\\|c")])
        text = render(intake(pulls=[row]))
        self.assertIn("| 設計CI 成功、回帰CI\\|失敗 |", text)
        self.assertIn("| a\\\\: b\\\\\\|c |", text)
        for ci in ([], [1], [""]):
            with self.subTest(ci=ci):
                self.assertIn("| 不明 | 不明 | 不明 |", render(intake(pulls=[row | dict(ci=ci)])))

    def test_only_the_hand_written_status_is_replaced(self):
        block = f"{BEGIN}\nnew\n{END}"
        once = place(BODY, block)
        self.assertEqual(once, BODY.replace("- **今の状態**: old\r\n- **待ちの理由と次の担当**: old",
                                            block.replace("\n", "\r\n")))
        self.assertEqual(place(once, block), once)
        self.assertIn("next", place(once, block.replace("new", "next")))
        for body in ("no status here", once.replace(END, ""), f"{END}\n{BEGIN}"):
            with self.subTest(body=body), self.assertRaises(ValueError):
                place(body, block)

    def test_mixed_newlines_lose_no_line(self):
        body = "a\r\n- **今の状態**: old\nkept\r\n- **待ちの理由と次の担当**: old\n\n---\nlast"
        self.assertEqual(place(body, f"{BEGIN}\n{END}"), f"a\r\n{BEGIN}\r\n{END}\r\nkept\r\n\n---\nlast")

    def test_records_of_another_shape_are_unknown(self):
        for broken in (dict(timing="未確認"), dict(integration="未確認")):
            with self.subTest(broken):
                self.assertIn("取得 不明" if "timing" in broken else "待ち状態: 不明", render(intake() | broken))
        text = render(intake(pulls=[None]))
        self.assertIn("読めない記録: 1件", text)

    def test_command_prints_the_planned_edit_only(self):
        with TemporaryDirectory() as folder:
            paths = [Path(folder, name) for name in ("intake.json", "issue.json")]
            paths[0].write_text(json.dumps(intake()), encoding="utf-8")
            paths[1].write_text(json.dumps(dict(body=BODY, updatedAt="T")), encoding="utf-8")
            run = [sys.executable, "-B", current_state.__file__, str(paths[0]), "--issue", str(paths[1])]
            done = subprocess.run(run, capture_output=True, encoding="utf-8", check=True)
            self.assertIn("--- #1 updatedAt=T", done.stdout)
            self.assertIn("-- **今の状態**: old", done.stdout)
            self.assertNotIn("-- **目的**", done.stdout)
            paths[1].write_text("{}", encoding="utf-8")
            self.assertEqual(subprocess.run(run, capture_output=True).returncode, 2)


if __name__ == "__main__":
    unittest.main()
