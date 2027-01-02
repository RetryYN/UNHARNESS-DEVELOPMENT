import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import current_state
from current_state import BEGIN, END, GENERATED, GENERATED_END, PlacementError, generated, place, render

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
        self.assertIn("| #7 | 個別候補 | 不明 | 不明 | 独立査読者: a\\|b &lt;!-- x --> &#64;y<br>独立査読者: a\\|b &lt;!-- x --> &#64;y |", text)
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

    def test_only_the_generated_span_is_replaced_each_time(self):
        before = f"## 現在地\r\n{BEGIN}\r\n差戻し理由\r\n\r\n---\r\n"
        after = f"\r\n## 追加の記録\n復旧課題\r\n{END}\r\n\r\n---\n{BODY}"
        inner = lambda text: "\r\n".join(generated([text]).split("\n")[1:-1])
        body = before + inner("old automatic") + after
        for text in ("first update", "second update", "second update"):
            body = place(body, generated([text]))
            self.assertEqual(body, before + inner(text) + after)
            self.assertEqual(body.count(GENERATED), 1)

    def test_empty_slot_keeps_mixed_newlines_and_trailing_lines(self):
        body = BODY.replace("\r\n---", f"\r\n{BEGIN}\r\n\n{END}\n---")
        block = generated(["new"])
        once = place(body, block)
        opening = block.removesuffix(f"\n{END}").replace("\n", "\r\n") + "\r\n"
        self.assertEqual(once, body.replace(f"{BEGIN}\r\n", opening))
        self.assertEqual(place(once, block), once)
        self.assertEqual(place(f"{BEGIN}\n{END}", block), block)
        self.assertEqual(place(f"{BEGIN}\n{END}\n", block), block + "\n")

    def test_code_examples_and_headings_do_not_define_the_slot(self):
        example = generated(["example"])
        before = f"## Markdown の例\n````markdown\n```\n---\n{example}\n````\n    {BEGIN}\n    {END}\n\n"
        inside = f"手順\n---\n\n   ~~~markdown\n{example}\n   ~~~~\n"
        after = f"\n{END}\n\n---\n{example}\n"
        opening = before + f"{BEGIN}\n" + inside
        body = opening + "\n".join(generated(["old automatic"]).split("\n")[1:-1]) + after
        block = generated(["新しい進捗"])
        self.assertEqual(place(body, block), opening + "\n".join(block.split("\n")[1:-1]) + after)
        with self.assertRaisesRegex(PlacementError, "no current state slot"):
            place(before + "---\n" + example, block)

    def test_legacy_and_damaged_slots_are_held(self):
        block = generated(["new"])
        legacy = f"{BEGIN}\n基準 abcdef0 / Open PR 1 件\n差戻し理由と復旧課題\n{END}"
        for body, reason in ((BODY, "no current state slot"), (legacy, "manual migration"),
                             (block.replace("new\n", "new\n復旧課題\n"), "was edited"),
                             (block.replace(END, ""), "markers are broken"),
                             (block.replace(GENERATED_END, ""), "markers are broken"),
                             (f"{END}\n{BEGIN}", "markers are broken"),
                             (f"{block}\n{block}", "markers are broken")):
            with self.subTest(reason=reason), self.assertRaisesRegex(PlacementError, reason):
                place(body, block)

    def test_replacement_uses_the_slot_ending_and_rejects_invalid_generated_input(self):
        slot = f"{BEGIN}\n{END}"
        block = generated(["report"])
        body = "keep\r\n" + slot
        self.assertEqual(place(body, block), "keep\r\n" + block)
        for broken in (block.replace("report", "edited"), block.replace(END, ""), slot):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                place(body, broken)

    def test_workflow_drift_warns_and_blocks_ready_display(self):
        base_drift = [dict(scope="base", path=".github/workflows/design.yml", reason="blob mismatch")]
        text = render(intake(workflow_drift=base_drift))
        self.assertIn("- 警告: ワークフロー定義が照合済みの版と不一致（.github/workflows/design.yml）", text)
        self.assertIn("うち合流可 0件", text)
        self.assertNotIn("（合流可、", text)

        pr_drift = [dict(scope="head", pr=7, path=".github/ci.py", reason="blob mismatch")]
        text = render(intake(workflow_drift=pr_drift))
        self.assertIn("- 警告: ワークフロー定義が照合済みの版と不一致（#7 .github/ci.py）", text)
        self.assertIn("うち合流可 1件", text)

        for absent in (None, []):
            with self.subTest(absent=absent):
                text = render(intake(workflow_drift=absent))
                self.assertNotIn("ワークフロー定義が照合済みの版と不一致", text)
                self.assertIn("うち合流可 1件", text)

        for malformed_val in ("bad", "", 123, True, ["bad"], [dict(scope="head", pr=None, path="")],
                              [dict(scope="base", path=None)],
                              [dict(scope="unknown", pr=7, path=".github/ci.py")]):
            with self.subTest(malformed=malformed_val):
                malformed = render(intake(workflow_drift=malformed_val))
                self.assertIn("- 警告: ワークフロー定義が照合済みの版と不一致（", malformed)
                self.assertIn("うち合流可 0件", malformed)
                self.assertNotIn("（合流可、", malformed)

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
            body = generated(["old automatic"]) + "\r\n" + BODY
            paths[1].write_text(json.dumps(dict(body=body, updatedAt="T")), encoding="utf-8")
            run = [sys.executable, "-B", current_state.__file__, str(paths[0]), "--issue", str(paths[1])]
            done = subprocess.run(run, capture_output=True, encoding="utf-8", check=True)
            self.assertIn("--- #1 updatedAt=T", done.stdout)
            self.assertIn("-old automatic", done.stdout)
            self.assertNotIn("-- **今の状態**", done.stdout)
            self.assertNotIn("-- **目的**", done.stdout)
            paths[1].write_text(json.dumps(dict(body=BODY, updatedAt="T")), encoding="utf-8")
            held = subprocess.run(run, capture_output=True, encoding="utf-8")
            self.assertEqual(held.returncode, 2)
            self.assertEqual(held.stdout, "")
            self.assertIn("no current state slot", held.stderr)
            paths[1].write_text("{}", encoding="utf-8")
            self.assertEqual(subprocess.run(run, capture_output=True).returncode, 2)

    def test_wait_rendering_preserves_do_and_deduplicates_in_intake(self):
        import issue_intake
        row = dict(number=7, kind="candidate", ready=False, review="missing", ci={"passed": 2},
                   next=[
                       dict(who="claude", resume="対象SHA付きの合格と未解決0件"),
                       dict(who="claude", do="independent_review", resume="対象SHA付きの合格と未解決0件"),
                       dict(who="進行役", do="確認する", resume="確認する"),
                       dict(who="検査担当", do="a|b <x> @y", resume="再確認"),
                   ])
        text = render(intake(pulls=[row]))
        self.assertIn(
            "| #7 | 個別候補 | 合格なし | passed 2 | claude: 対象SHA付きの合格と未解決0件"
            "<br>claude: independent\\_review / 対象SHA付きの合格と未解決0件"
            "<br>進行役: 確認する<br>検査担当: a\\|b &lt;x> &#64;y / 再確認 |",
            text,
        )

        b_sha, h_sha, t_sha = "a" * 40, "b" * 40, "c" * 40
        repo = "RetryYN/UNHARNESS-DEVELOPMENT"
        snap = dict(repo=repo, base=b_sha, pulls=[dict(
            number=262, head=h_sha, draft=False, branch="feat/x", target="main",
            owner=repo, updated="2027-01-02T04:00:00Z")])
        pol = dict(repo=repo, rules=[dict(number=262, kind="candidate", head=h_sha)])
        rep = dict(taken_at="2027-01-02T04:01:00Z", base=b_sha, pulls=[dict(
            pr=262, state="OPEN", base=b_sha, head=h_sha, draft=False, tree=t_sha, ready=False,
            review=dict(state="missing", records=[], writers_complete=True, unresolved=[]),
            checks=[dict(name="design", state="passed", ci=dict(state="passed")),
                    dict(name="regression", state="passed", ci=dict(state="passed"))],
            next=[
                dict(who="claude", do="independent_review", resume="対象SHA付きの合格と未解決0件", kind="review"),
                dict(who="検査担当", do="Linux で検査を再実行", resume="検査に成功"),
                dict(who="検査担当", do="Linux\nで検査を再実行", resume="検査に成功\n"),
            ],
        )])
        ordered = issue_intake.order(snap, pol, rep, contains=lambda a, b: False)
        self.assertEqual(len(ordered["pulls"][0]["next"]), 2)
        combined = render(dict(status="ok", integration=ordered, timing=dict(report_ms=1798862460000)))
        self.assertIn(
            "| #262 | 個別候補 | 合格なし | passed 2 | claude: independent\\_review / 対象SHA付きの合格と未解決0件"
            "<br>検査担当: Linux で検査を再実行 / 検査に成功 |",
            combined,
        )
        self.assertNotIn("独立査読者", combined)
        self.assertNotIn("指摘を解消", combined)

    def test_distinct_actions_kept_and_markdown_escaped_except_urls(self):
        row = dict(
            number=9,
            kind="candidate",
            ready=False,
            review="missing",
            ci={"passed": 2},
            next=[
                dict(who="検査担当", do="Linux で検査を再実行", resume="検査に\n成功"),
                dict(who="検査担当", do="Windows で検査を再実行", resume="検査に 成功"),
                dict(
                    who="統合担当",
                    do="基準との競合を解消 app/__core__.py *em* `code` ~tilde~ | a\nb [link](https://example.com/a_b)",
                    resume="https://example.com/app/__core__.py",
                ),
            ],
        )
        text = render(intake(pulls=[row]))
        self.assertIn(
            "検査担当: Linux で検査を再実行 / 検査に 成功<br>検査担当: Windows で検査を再実行 / 検査に 成功",
            text,
        )
        self.assertIn(
            "統合担当: 基準との競合を解消 app/\\_\\_core\\_\\_.py \\*em\\* \\`code\\` \\~tilde\\~ \\| a b "
            "\\[link\\](https://example.com/a_b) / https://example.com/app/__core__.py",
            text,
        )
        table_line = next(line for line in text.splitlines() if line.startswith("| #9 |"))
        self.assertEqual(len(table_line.split(" | ")), 5)

    def test_url_schemes_pipe_in_url_and_invalid_wait_fields(self):
        row = dict(
            number=10,
            kind="candidate",
            ready=False,
            review="missing",
            ci={"passed": 2},
            next=[
                "bad",
                dict(who="A", do="   ", resume="http://example.com/a_b"),
                dict(who="B", do=123, resume="https://example.com/a~b*c"),
                dict(who="C", do="確認", resume="https://example.com/a|b"),
            ],
        )
        text = render(intake(pulls=[row]))
        self.assertIn(
            "A: http://example.com/a_b<br>B: https://example.com/a~b*c<br>C: 確認 / https://example.com/a\\|b",
            text,
        )
        table_line = next(line for line in text.splitlines() if line.startswith("| #10 |"))
        self.assertEqual(len(table_line.split(" | ")), 5)

    def test_no_render_dedup_and_extended_url_preservation(self):
        row = dict(
            number=11,
            kind="candidate",
            ready=False,
            review="missing",
            ci={"passed": 2},
            next=[
                dict(who="進行役", do="確認", resume="未確認"),
                dict(who="進行役", do="確認", resume="不明"),
                dict(who="担当", do="https://example.com/artifact", resume="確認完了"),
                dict(who="担当", resume="https://example.com/f_(x)__r__.py"),
                dict(who="担当", resume="HTTPS://example.com/app/__core__.py"),
                dict(who="担当", resume="https://example.com/a[0]_b.py"),
                dict(who="担当", resume="www.example.com/a_b"),
                dict(who="担当", resume="my_www.foo_bar"),
            ],
        )
        text = render(intake(pulls=[row]))
        self.assertIn("進行役: 確認 / 不明<br>進行役: 確認 / 不明", text)
        self.assertIn("担当: https://example.com/artifact / 確認完了", text)
        self.assertIn("担当: https://example.com/f_(x)__r__.py", text)
        self.assertIn("担当: HTTPS://example.com/app/__core__.py", text)
        self.assertIn("担当: https://example.com/a[0]_b.py", text)
        self.assertIn("担当: www.example.com/a_b", text)
        self.assertIn("担当: my\\_www.foo\\_bar", text)
        self.assertNotIn("（", next(line for line in text.splitlines() if line.startswith("| #11 |")).split(" | ")[4])
        table_line = next(line for line in text.splitlines() if line.startswith("| #11 |"))
        self.assertEqual(len(table_line.split(" | ")), 5)


if __name__ == "__main__":
    unittest.main()
