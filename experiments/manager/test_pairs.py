"""合成の値だけを使う。発注・送信・通信はしない。"""
import unittest

from pairs import CREWS, JOBS, NOTE, known_cases, missed, run, summary


class Pairs(unittest.TestCase):
    def test_eight_runs_share_the_work_and_keep_holds_apart(self):
        for crew in CREWS:
            for proposals in (True, False):
                accepted, log, counts = run(crew, proposals)
                self.assertEqual(set(accepted), set(JOBS) - {"重複候補"}, (crew, proposals))
                self.assertGreaterEqual(accepted["公開判断後"], 40)  # 正当な保留は着手させない
                self.assertEqual((counts["hold"], counts["info"], counts["child"], counts["duplicate"]), (40, 60, 1, 1))
                taken = [r["minute"] for r in log if r["job"] == "条件不明" and r["event"] == "assigned"]
                self.assertGreaterEqual(min(taken), 60)

    def test_missed_counts_only_startable_work_with_a_free_worker(self):
        # 手計算: ①は10分ごとに見る。S1 だけの仕事を1分に始められるようにすると、次の確認まで9分が未割当。
        jobs = {"S1": dict(minutes=15, hold=("人の判断", 1))}
        _, log, _ = run("①基準構成", False, takes_side=False, jobs=jobs)
        self.assertEqual(missed("①基準構成", log, False, jobs), 9)
        line = {"M1": dict(main=True, minutes=15, hold=("人の判断", 1))}  # 本線の分は独立の側に混ぜない
        log = run("①基準構成", False, jobs=line)[1]
        self.assertEqual((missed("①基準構成", log, True, line), missed("①基準構成", log, False, line)), (9, 0))
        held = {"S1": dict(minutes=15, hold=("人の判断", 240))}
        self.assertEqual(missed("①基準構成", run("①基準構成", False, jobs=held)[1], False, held), 0)

    def test_waiting_for_a_duplicate_judgement_is_not_a_miss(self):
        for crew in CREWS:
            for proposals in (True, False):
                _, log, counts = run(crew, proposals)
                without = [r for r in log if not JOBS[r["job"]].get("partial")]
                self.assertEqual(missed(crew, log, False), missed(crew, without, False), (crew, proposals))
                self.assertEqual(counts["child"], 1)
        # 手計算: 1分に出た候補は、④の次の確認の10分で判定する。待ちは9分。
        jobs = {"重複候補": dict(minutes=10, partial=True, hold=("人の判断", 1))}
        _, log, counts = run("④マギ式", False, jobs=jobs | {"M2": dict(main=True, minutes=5)})
        self.assertEqual(counts["judging"], 9)

    def test_notes_say_what_the_differences_come_from(self):
        for words in ("合議3分", "担当数・所要時間・確認の間隔が同じ"):
            self.assertIn(words, NOTE)

    def test_work_waits_when_reviews_pile_up(self):
        jobs = {f"S{n}": dict(minutes=5) for n in range(9)}
        log = run("③指揮専任型", True, jobs=jobs)[1]
        self.assertIn("査読の余力", {r.get("reason") for r in log})

    def test_extra_work_can_delay_the_main_line(self):
        # 手計算: M1 は CI を含め60分で検収。30分の確認で本線の担当が40分の S2 を取ると、70分まで M2 に戻れない。
        jobs = {name: JOBS[name] for name in ("M1", "M2")} | {"S1": dict(minutes=40), "S2": dict(minutes=40)}
        busy, _, counts = run("①基準構成", False, jobs=jobs)
        idle = run("①基準構成", False, takes_side=False, jobs=jobs)[0]
        self.assertEqual((idle["M2"], busy["M2"], counts["back"]), (90, 100, 10))

    def test_known_cases_use_the_existing_judge(self):
        got = known_cases()
        self.assertEqual(got["公開範囲の確認中"], [("検出", "未割当", "準備")])
        self.assertEqual(got["CI待ち"], [])
        # 別経路の停止が記録にないと、止めるべき合流を未割当として出す。規則だけでは防げない。
        self.assertEqual(got["公開中の合流停止"], [("検出", "未割当", "合流B")])
        self.assertEqual(got["CI失敗の波及"], [("検出", "未割当", "独立分")])


if __name__ == "__main__":
    unittest.main()
