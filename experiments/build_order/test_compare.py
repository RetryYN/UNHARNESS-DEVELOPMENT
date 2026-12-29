"""比較の入力と計算の条件を確かめる。値は仮定。"""
import hashlib
import unittest

from compare import ASSUMED, DATA, HERE, ORDERS, OVERHEAD, REMOVALS, guard, plan, simulate

BASE = {name: value[0] for name, value in ASSUMED.items()}


class CompareTest(unittest.TestCase):
    def test_tasks_point_at_plan_rows(self):
        # 入力は合成の計画から作った。計画だけが変わって行がずれないよう、内容の版（git blob の SHA-1）を固定する
        raw = (HERE / DATA["source"]).read_bytes().replace(b"\r\n", b"\n")
        self.assertEqual(hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest(), DATA["base"])
        lines = raw.decode("utf-8").splitlines()
        self.assertTrue(DATA["tasks"], "入力の作業が0件")
        for task in DATA["tasks"]:
            self.assertIn(task["marker"], lines[task["line"] - 1], task["id"])

    def test_every_plan_counts_each_cost_once(self):
        for order in ORDERS:
            for removal in REMOVALS:
                tasks = plan(order, removal, BASE)
                self.assertEqual(len({t[0] for t in tasks}), len(tasks))
                for kind, minutes in OVERHEAD.items():
                    total = sum(t[1][1] for t in tasks if t[0].split("-")[0] == kind)
                    unused = "maintain" if removal != "維持" else "remove"
                    self.assertEqual(total, 0 if kind == unused else minutes, (order, removal, kind))

    def test_parallel_time_is_not_added(self):
        finish, count, _, _ = simulate("現行順", "維持", BASE | {"quota": 10**6}, 0)
        self.assertLess(max(finish.values()), count["effort"])

    def test_quota_of_a_later_week_is_not_used_early(self):
        values = BASE | {"quota": 1500}
        for trial in range(20):
            log = simulate("現行順", "段階撤去", values, trial)[3]
            self.assertGreater(max(week for _, _, week, _ in log), 0)
            for week in {w for _, _, w, _ in log}:
                self.assertLessEqual(sum(c for _, _, w, c in log if w == week), values["quota"])
                self.assertGreaterEqual(min(s for _, s, w, _ in log if w == week), week * values["reset_min"])

    def test_a_task_carried_to_the_next_week_is_charged_at_its_new_start(self):
        values = BASE | {"quota": 1500, "switch_min": BASE["reset_min"], "multiplier": 0.5}
        for trial in range(20):
            finish, _, _, log = simulate("現行順", "段階撤去", values, trial)
            for name, start, week, cost in log:
                if week:  # 切替は回復と同じ時刻なので、繰り越した作業は半分で計上する
                    self.assertAlmostEqual(cost, int(finish[name] - start) * 0.5, delta=0.5, msg=name)

    def test_removal_before_replacement_is_rejected(self):
        early = [("switch", "old-check", "手作業の検査実績の照合"), ("remove", "old-check"), ("add", "new-gov-read")]
        result = guard(early)
        self.assertEqual(result["verdict"], "不成立")
        self.assertIn("保証の喪失", result["first"])
        self.assertIn("new-gov-read", result["assumed"])


if __name__ == "__main__":
    unittest.main()
