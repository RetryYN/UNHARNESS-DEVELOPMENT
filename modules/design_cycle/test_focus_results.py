"""The proposals always come from the real cycle and its real plan, never from a handwritten list."""
from copy import deepcopy
import io
from itertools import permutations
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

import cycle
import engine
from engine import HERE, PACKS
import focus_results

TEMPLATE = HERE.parents[1] / "docs/design/cartridge.template.json"
TARGET = "a" * 40
KEY = bytes(range(32))


def command(*args):
    return subprocess.run([sys.executable, "-B", "-X", "utf8", str(HERE / "cycle.py"), *map(str, args)],
                          capture_output=True, text=True, encoding="utf-8")


def key_file(folder):
    path = Path(folder) / "key"
    path.write_text(KEY.hex(), encoding="ascii")
    return path


class FocusResults(unittest.TestCase):
    def setUp(self):
        self.load(inputs=[TEMPLATE])
        self.item, = self.items

    def load(self, **kw):
        self.packs = {}
        self.items = cycle.collect(packs=self.packs, **kw)["items"]
        self.tasks = self.assign()

    def assign(self):
        return focus_results.assignments(self.items, TARGET, self.packs, KEY)

    def row(self, n=0, state="observed", match=None, run="run-1", observed="旧版は保留", **kw):
        expect = next(t["expect"] for t in self.item["focus"] if t["id"] == self.tasks[n]["id"])
        return dict(self.tasks[n], run=run, state=state, observed=observed if state == "observed" else None,
                    match=match, expect=None if match is None else expect) | kw

    def settle(self, *rows, target=TARGET, ignored=None):
        items = deepcopy(self.items)
        self.assertEqual(focus_results.settle(items, list(rows), target, self.packs, KEY), ignored or {})
        return items[0]

    def first(self, *rows, **kw):
        return self.settle(*rows, **kw)["focus"][0]["execution"]

    def test_the_observer_gets_every_decided_test_without_its_expectation(self):
        decided = [t for t in self.item["focus"] if t["expect"]]
        self.assertTrue(0 < len(decided) < len(self.item["focus"]))
        self.assertEqual([t["id"] for t in self.tasks], [t["id"] for t in decided])
        for task, test in zip(self.tasks, decided):
            self.assertEqual(task.keys(), {"id", "target", "definition", "tag", "action", "observe"})
            self.assertNotIn(test["expect"], json.dumps(task, ensure_ascii=False))

    def test_mismatch_evidence_is_for_the_judge_only(self):
        row = self.row(match=False, observed="actual\nsecond line")
        for route in ("implementation", "design", "observe", "unknown"):
            marked = row | {"return_to": route}
            item = self.settle(row, marked, marked)
            self.assertEqual(item, self.settle(marked, row))
            unknown = row | {"return_to": "unknown"}
            self.assertEqual(item, self.settle(unknown, marked))
            self.assertEqual(item, self.settle(marked, unknown))
            entry, = [r for r in item["feedback"] if r["reason"].endswith(" mismatch")]
            self.assertEqual((entry["step"], entry["run"], entry["observed"], entry["expect"]),
                             (route, row["run"], row["observed"], row["expect"]))
            self.assertEqual(focus_results.assignments([item], TARGET, self.packs, KEY), self.tasks)

    def test_return_routes_require_a_current_unambiguous_mismatch(self):
        row = self.row(match=False, return_to="design")
        other = row | {"return_to": "implementation"}
        self.assertEqual(self.first(row, other), "held")
        stale = row | {"expect": "obsolete"}
        self.assertEqual(self.first(stale, other, ignored={"changed-expectation": 1}), "mismatch")
        for invalid in (row | {"return_to": "guess"}, row | {"match": True}, self.row(return_to="observe")):
            with self.assertRaises(ValueError):
                self.settle(invalid)

    def test_states_stay_apart_and_open_tests_reach_the_next_step(self):
        cases = {"pending": [], "running": [self.row(state="running")], "observed": [self.row()],
                 "matched": [self.row(match=True)], "mismatch": [self.row(match=False)]}
        before = len(self.item["feedback"])
        for state, rows in cases.items():
            with self.subTest(state):
                item = self.settle(*rows)
                self.assertEqual(item["focus"][0]["execution"], state)
                self.assertEqual({t["execution"] for t in item["focus"][1:]}, {"pending", "undecided"})
                self.assertTrue(all((t["execution"] == "undecided") == (not t["expect"]) for t in item["focus"]))
                self.assertEqual(item["state"], "difference" if state == "mismatch" else "incomplete")
                self.assertEqual(item["feedback"][:before], self.item["feedback"])  # Nothing matched had a proposal.
                carried = [row["reason"] for row in item["feedback"][before:]]
                self.assertEqual(carried, [f"{t['id']} {t['execution']}" for t in item["focus"]
                                           if t["execution"] not in ("matched", "undecided")])
                for entry in item["feedback"][before:]:
                    self.assertEqual(entry["step"], "unknown" if entry["reason"].endswith(" mismatch") else "observe")

    def test_resent_and_progressing_reports_count_once_in_any_order(self):
        steps = [self.row(state="running"), self.row(), self.row(match=True), self.row(match=True)]
        for rows in permutations(steps):
            self.assertEqual(self.first(*rows), "matched")

    def test_contradictory_reports_are_held(self):
        for rows in ([self.row(state="running"), self.row(state="running", run="run-2")],
                     [self.row(match=True), self.row(match=True, run="run-2")],
                     [self.row(match=True), self.row(match=False)],
                     [self.row(), self.row(observed="別の観測", match=True)]):
            for order in (rows, rows[::-1]):
                item = self.settle(*order)
                self.assertEqual((item["focus"][0]["execution"], item["state"]), ("held", "incomplete"))
                self.assertIn(self.tasks[0]["id"] + " held", [row["reason"] for row in item["feedback"]])

    def test_another_version_proves_nothing(self):
        other = self.row(match=True, target="b" * 40)
        self.assertEqual(self.first(other, ignored={"other-target": 1}), "pending")
        self.assertEqual(self.first(other, self.row(match=False), ignored={"other-target": 1}), "mismatch")
        self.assertEqual(self.first(other, target="b" * 40), "matched")

    def test_all_matched_keeps_undecided_requirements_open(self):
        rows = [self.row(n, match=True) for n in range(len(self.tasks))]
        self.assertEqual(self.settle(*rows)["state"], "incomplete")
        for t in self.items[0]["focus"]:
            t["expect"] = t["expect"] or "決めた期待"
        self.tasks = self.assign()
        rows = [self.row(n, match=True) for n in range(len(self.tasks))]
        self.assertEqual(self.settle(*rows)["state"], "checked")
        for state in ("plan-only", "difference", "incomplete"):  # A result never improves the earlier state.
            self.items[0]["state"] = state
            self.assertEqual(self.settle(*rows)["state"], state)
            self.assertEqual(self.settle()["state"], state)

    def test_malformed_rows_are_refused(self):
        good = self.row(match=True)
        for bad in (self.row(id=""), self.row(id=[]), self.row(target=None), self.row(match=1), self.row(match=0.0), self.row(match="true"), self.row(run=""), self.row(run="a\tb"),
                    self.row(run="a\u3000b"), self.row(run=" a"), self.row(state="done"),
                    self.row(observed=""), self.row(observed=" \n"), self.row(observed=1),
                    self.row(match=True, expect=None), self.row(match=True, expect=""), self.row(expect="x"), self.row(state="running", observed="x") | dict(observed="x"),
                    self.row(state="running", match=True), good | dict(extra="x"),
                    {k: v for k, v in good.items() if k != "run"}, [], None,
                    *(good | dict(target="old", match=json.loads(n)) for n in ("NaN", "Infinity", "1e999")),
                    good | dict(definition="0" * 64, observed=[float("nan")])):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "results: "):
                self.settle(bad)
        for rows, target in (({}, TARGET), ([], None), ([], "")):
            with self.assertRaisesRegex(ValueError, "results: "):
                focus_results.settle(self.items, rows, target, self.packs, KEY)
        self.assertRaises(ValueError, focus_results.assignments, self.items, "", self.packs, KEY)

    def test_a_judgment_counts_only_for_the_expectation_it_used(self):
        question = self.item["focus"][-1]
        question["expect"] = "VERDICT_OLD"
        self.tasks = self.assign()
        judged, seen = self.row(-1, match=True), self.row(-1)
        self.assertEqual(self.settle(judged)["focus"][-1]["execution"], "matched")
        question["expect"] = "VERDICT_NEW"
        self.assertEqual(self.assign(), self.tasks)  # The observer cannot tell that the expectation changed.
        for rows, state in (([judged], "observed"), ([judged, seen], "observed"),
                            ([judged, self.row(-1, match=True)], "matched"),
                            ([judged, self.row(-1, match=False)], "mismatch"),
                            # A wrong rubric cannot hide that another run or another observation exists.
                            ([judged, self.row(-1, match=True, run="run-2")], "held"),
                            ([judged, self.row(-1, match=True, observed="別の観測")], "held")):
            for order in (rows, rows[::-1]):
                item = self.settle(*order, ignored={"changed-expectation": 1})
                self.assertEqual(item["focus"][-1]["execution"], state)
                self.assertEqual(question["id"] + " " + state in [f["reason"] for f in item["feedback"]], state != "matched")
        question["tag"] = "another"  # The same wording for another phenomenon is another test.
        self.assertEqual(self.settle(self.row(-1, match=True), ignored={"other-test": 1})["focus"][-1]["execution"], "pending")

    def test_wording_is_left_to_the_author(self):
        question = self.item["focus"][-1]
        for expect, action in (("1", "1名で承認を取り消す"), ("CAFÉ", "CAFÉTERIA の入力を1件送る"), ("hold", "threshold を変える")):
            question.update(expect=expect, action=action)
            self.tasks = self.assign()
            with self.subTest(expect):
                self.assertEqual((self.tasks[-1]["action"], "expect" in self.tasks[-1]), (action, False))
                self.assertEqual(self.settle(self.row(-1, match=True))["focus"][-1]["execution"], "matched")

    def test_any_change_of_the_definition_but_the_expectation_wording_makes_another_test(self):
        pack = json.loads(TEMPLATE.read_text(encoding="utf-8"))
        question = pack["review"]["questions"][0]
        question.update(action="平常時の流量目標を達成したかを調べる", observe="平常時の全量転送", expect="目標達成")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "pack.json"

            def load(value):
                path.write_text(json.dumps(value), encoding="utf-8")
                self.load(inputs=[path])
                self.item, = self.items

            load(pack)
            judged = self.row(-1, match=True)
            self.assertEqual(self.settle(judged)["focus"][-1]["execution"], "matched")
            amount, route, order, note = (deepcopy(pack) for _ in range(4))
            amount["model"]["sources"]["sender"][0] = 1
            amount["review"]["goal"]["totalMB"] = 3
            route["entries"]["予備"] = ["primary", "standby"]
            order["entries"] = dict(reversed(order["entries"].items()))  # The first route has priority.
            note["plan"]["design"]["boundary"] += "追記"
            for changed in (amount, route, order, note):
                load(changed)
                item = self.settle(judged, ignored={"other-test": 1})
                self.assertEqual((item["focus"][-1]["execution"], item["state"]), ("pending", "incomplete"))
            question["expect"] = "別の期待"
            load(pack)
            self.assertEqual(self.tasks[-1]["definition"], judged["definition"])
            self.assertEqual(self.settle(judged, ignored={"changed-expectation": 1})["focus"][-1]["execution"], "observed")

    def test_the_identifier_cannot_confirm_a_guessed_expectation(self):
        """The observer may know everything but the key, even when other fields repeat the expectation."""
        def pack(expect):
            value = json.loads(TEMPLATE.read_text(encoding="utf-8"))
            value["review"]["questions"][0]["expect"] = expect
            value["plan"]["design"]["acceptance"] = value["note"] = "期待は " + expect
            return value

        test = self.item["focus"][-1]
        given = focus_results.seal(pack("hold"), test, KEY)
        self.assertRegex(given, "^[0-9a-f]{64}$")
        for guess in ("ready", "hold"):
            for known in (pack(guess), pack(guess) | {"review": pack("")["review"]}):
                for value in (known, [known, *(test[k] for k in ("id", "tag", "action", "observe"))]):
                    for raw in (json.dumps(value), json.dumps(value, ensure_ascii=False), json.dumps(value, sort_keys=True)):
                        self.assertNotEqual(hashlib.sha256(raw.encode()).hexdigest(), given)
            self.assertNotEqual(focus_results.seal(pack(guess), test, bytes(32)), given)

    def test_a_damaged_key_file_is_refused(self):
        with TemporaryDirectory() as tmp:
            self.assertRaises(OSError, focus_results.read_key, Path(tmp) / "missing")
            path = key_file(tmp)
            for ending in ("", "\n"):
                path.write_text(KEY.hex() + ending, encoding="ascii")
                self.assertEqual(focus_results.read_key(path), KEY)
            for bad in ("", "00", "{}", "g" * 64, KEY.hex() * 2):
                path.write_text(bad, encoding="utf-8")
                self.assertRaisesRegex(ValueError, "results: ", focus_results.read_key, path)

    def test_the_order_of_the_rows_does_not_order_the_reasons(self):
        rows = [self.row(target="b" * 40), self.row(definition="0" * 64), self.row(match=True, expect="以前の期待")]
        for order in permutations(rows):
            ignored = focus_results.settle(deepcopy(self.items), list(order), TARGET, self.packs, KEY)
            self.assertEqual(list(ignored.items()), [("changed-expectation", 1), ("other-target", 1), ("other-test", 1)])

    def test_every_registered_definition_can_still_be_assigned(self):
        self.load()
        before = [t["definition"] for t in self.tasks]
        for precedents in (False, True):
            self.load(precedents=precedents)
            self.assertEqual(len(self.items), len(list(PACKS.glob("*.json"))))
            expect = {t["id"]: t["expect"] for i in self.items for t in i["focus"]}
            self.assertEqual([t["id"] for t in self.tasks], [key for key, value in expect.items() if value])
            rows = [dict(t, run="r", state="observed", observed="ok", match=True, expect=expect[t["id"]])
                    for t in self.tasks]
            self.assertEqual(len({t["definition"] for t in self.tasks}), len(self.tasks))
            # Published leads shift the numbers of the questions. A ticket from the other numbering is another test.
            self.assertEqual([t["definition"] for t in self.tasks] == before, not precedents)
            self.assertEqual(focus_results.settle(self.items, rows, TARGET, self.packs, KEY), {})
            self.assertEqual({t["execution"] for i in self.items for t in i["focus"] if t["expect"]}, {"matched"})

    def old_tickets(self):
        """Genuine assignments that are not current: each comes from a wording, a case or an expectation that is gone."""
        question, tickets = self.item["focus"][0], {}
        for name, change in dict(tag={"tag": "別の現象"}, action={"action": "別の操作"}, observe={"observe": "別の観測先"},
                                 number={"id": "daily-report/v1/focus-99"}).items():
            with mock.patch.dict(question, change):
                tickets[name] = self.assign()[0]
        with mock.patch.dict(self.item["focus"][-1], expect="前に決めた期待"):
            tickets["undecided"] = self.assign()[-1]
        with mock.patch.dict(self.packs, {self.item["id"]: self.packs[self.item["id"]] | {"revision": 0}}):
            tickets["definition"] = self.assign()[0]
        return tickets

    def test_unrelated_rows_are_counted_without_hiding_the_others(self):
        good = [self.row(n, match=True) for n in range(len(self.tasks))]
        old = self.old_tickets()
        result = dict(run="run-2", state="observed", observed="legacy", match=True)
        unrelated = {"other-target": [self.row(target="b" * 40), self.row(target="b" * 40, id="cms/v1/focus-01"),
                                      dict(target="b" * 40, definition="0" * 64)],
                     # The ticket shows that these are not current, so the rest of the row is of no interest.
                     "other-test": [dict(t, **result, expect=None) for t in old.values()]
                     + [old["action"], dict(target=TARGET, definition="0" * 64)]}
        every = [row for rows in unrelated.values() for row in rows]
        resent = [dict(reversed(row.items())) for row in every]  # The order of fields is not content.
        for rows in (good + every, every + good, every + good + resent, resent + every + good + every):
            item = self.settle(*rows, ignored={k: len(v) for k, v in unrelated.items()})
            self.assertEqual([t["execution"] for t in item["focus"]], ["matched"] * len(good) + ["undecided"])

    def test_no_damage_to_a_row_hides_a_mismatch(self):
        """Damage every field and every pair of fields of current, old and unrelated rows among matched ones."""
        self.load(names=["cms"])
        self.item, = self.items
        good = [self.row(n, match=True) for n in range(len(self.tasks))]
        self.assertEqual(self.settle(*good)["state"], "checked")
        absent = object()
        values = [absent, None, True, 0, 1.5, [], ["x"], {}, "", " ", "\n", "a\tb"]

        def damaged(row):
            fields = list(row)
            yield row | {"extra": None}
            for n, a in enumerate(fields):
                for x in values:
                    one = {k: v for k, v in (row | {a: x}).items() if v is not absent}
                    yield one
                    yield one | {"extra": "x"}
                    for b in fields[n + 1:]:
                        for y in values:
                            yield {k: v for k, v in (one | {b: y}).items() if v is not absent}

        with mock.patch.dict(self.item["focus"][0], action="別の操作"):
            old = self.assign()[0]
        small = [{k: item[k] for k in ("id", "focus", "feedback", "state")} for item in self.items]
        self.enterContext(mock.patch.object(focus_results, "assignments", return_value=self.tasks))  # Sealed once.
        for name, base in dict(current={}, old=old, target={"target": "b" * 40},
                               case={"definition": "0" * 64, "id": "media/v1/focus-01"}).items():
            refused, ignored, held = 0, 0, []
            wrong = self.row(match=False, run="run-2") | base
            for row in damaged(wrong):
                items = deepcopy(small)
                try:
                    reasons = focus_results.settle(items, [*good, row], TARGET, self.packs, KEY)
                except ValueError as exc:
                    self.assertRegex(str(exc), f"malformed row {len(good) + 1}$")
                    refused += 1
                    continue
                if name == "current":
                    self.assertEqual((items[0]["focus"][0]["execution"], items[0]["state"]), ("held", "incomplete"), row)
                    held.append({k: v for k, v in row.items() if v != wrong[k]})
                else:  # Only the target and the definition have to be readable before a row may be set apart.
                    self.assertEqual([row.get(k) for k in ("target", "definition")], [wrong["target"], wrong["definition"]])
                    self.assertEqual(sum(reasons.values()), 1)
                    ignored += 1
            self.assertGreater(refused, 0)
            self.assertEqual(ignored > 0, name != "current")
            # Four changes are no damage: they report another run completely.
            self.assertEqual(held, [] if name != "current" else [
                {"observed": "a\tb"}, {"observed": "a\tb", "match": True}, {"match": None, "expect": None}, {"match": True}])

    def test_a_row_that_contradicts_its_own_ticket_is_refused(self):
        """The ticket identifies the wording, so another wording under the same ticket is damage, not an old test."""
        good = [self.row(n, match=True) for n in range(len(self.tasks))]
        for change in [{k: "別の内容"} for k in ("id", "tag", "action", "observe")] + [
                {k: self.tasks[1][k]} for k in ("id", "tag", "action", "observe", "definition")] + [
                {"definition": value} for value in ("0" * 63, "0" * 65, "G" * 64, self.tasks[0]["definition"] + "\n")]:
            with self.subTest(change), self.assertRaisesRegex(ValueError, "results: malformed row"):
                self.settle(*good, self.row(match=False, run="run-2", **change))

    def test_a_resent_void_judgment_counts_once_but_different_ones_apart(self):
        rows = [self.row(match=True, expect="old"), self.row(match=False, expect="old"), self.row(match=True, expect="older")]
        for resent in (rows, rows + rows, [row for row in rows for _ in range(3)]):
            self.assertEqual(self.settle(*resent, ignored={"changed-expectation": 3})["focus"][0]["execution"], "observed")
        numbers = [dict(definition="0" * 64, target="old", match=value) for value in (1, True, 1.0, "1")]
        self.settle(*numbers, *numbers, ignored={"other-target": 4})

    def test_an_observation_is_kept_as_written(self):
        for observed in ("first\nsecond", " x\t", "日本語"):
            self.assertEqual(self.first(self.row(observed=observed, match=True, run="run 1 日本語")), "matched")

    def test_command_roundtrip(self):
        with TemporaryDirectory() as tmp:
            path, view, new = (Path(tmp) / name for name in ("results.json", "view.html", "new.html"))
            bound = ["--input", TEMPLATE, "--target", TARGET, "--key", key_file(tmp)]
            self.assertEqual(command(*bound, "--observations", path).returncode, 2)
            tasks = command(*bound, "--assign")
            self.assertEqual(tasks.returncode, 0, tasks.stderr)
            expect = {t["id"]: t["expect"] for t in self.item["focus"]}
            rows = [dict(task, run="r", state="observed", observed="ok", match=True, expect=expect[task["id"]])
                    for task in json.loads(tasks.stdout)]
            path.write_text(json.dumps(rows), encoding="utf-8")
            done = command(*bound, "--observations", path, "--json", "--html", view)
            report = json.loads(done.stdout)
            self.assertEqual(report["ignored"], {})
            item, = report["items"]
            self.assertEqual({t["execution"] for t in item["focus"]}, {"matched", "undecided"})
            self.assertEqual(done.returncode, 2)  # The undecided question is still open.
            self.assertEqual([t["id"] for t in item["focus"]], list(expect))
            self.assertIn('"execution": "matched"', view.read_text(encoding="utf-8"))
            self.assertIn(f"matched {len(rows)}件", command(*bound, "--observations", path).stdout)
            path.write_text("{", encoding="utf-8")
            self.assertEqual(command(*bound, "--observations", path).returncode, 2)
            path.write_text(json.dumps([rows[0] | dict(match=False), rows[1] | dict(target="old")]), encoding="utf-8")
            done = command(*bound, "--observations", path)
            self.assertEqual(done.returncode, 1)
            self.assertIn("使わなかった結果 other-target 1件", done.stdout)
            for args in ([*bound, "--assign", "--json"],
                         [*bound, "--assign", "--html", new], bound, bound[:4], bound[:2] + bound[4:],
                         [*bound[:4], "--assign"], [*bound[:2], *bound[4:], "--observations", path]):
                done = command(*args)
                self.assertEqual((done.returncode, done.stdout), (2, ""), args)
            self.assertFalse(new.exists())

    def test_command_keeps_other_cases_when_a_definition_is_broken(self):
        with TemporaryDirectory() as tmp:
            path, broken = Path(tmp) / "results.json", Path(tmp) / "media.json"
            pack = json.loads(TEMPLATE.read_text(encoding="utf-8"))
            pack["review"] = {"questions": [None]}
            broken.write_text(json.dumps(pack), encoding="utf-8")
            planned = Path(tmp) / "planned.json"  # No focused test is derived, so its review is never read.
            pack["id"] = "planned"
            pack["plan"].update(profile="Light", add=[], reason="計画だけを確かめます。")
            planned.write_text(json.dumps(pack), encoding="utf-8")
            args = ["--pack", "cms", "--input", broken, "--input", planned, "--target", TARGET, "--key", key_file(tmp)]
            done = command(*args, "--assign")
            self.assertEqual(done.returncode, 2)
            self.assertEqual([line.split("  ")[0] for line in done.stderr.splitlines()], [str(broken)])
            tasks = json.loads(done.stdout)
            self.assertEqual({t["id"].split("/")[0] for t in tasks}, {"cms"})
            row = dict(tasks[0], run="r", state="observed", observed="ok", match=None, expect=None)
            path.write_text(json.dumps([row, row | dict(id="media/v1/focus-01", definition="0" * 64)]), encoding="utf-8")
            done = command(*args, "--observations", path, "--json")
            report = json.loads(done.stdout)
            self.assertEqual((done.returncode, report["ignored"], list(report["errors"])),
                             (2, {"other-test": 1}, [str(broken)]))
            self.assertEqual(report["items"][0]["focus"][0]["execution"], "observed")

    def test_every_abbreviation_from_before_still_works(self):
        before = {"--help": [], "--pack": ["cms"], "--input": ["x.json"], "--risk": ["permissions"], "--precedents": [],
                  "--probes": [], "--json": [], "--html": ["x.html"]}

        def parsed(*args):
            real, seen = cycle.argparse.ArgumentParser.parse_args, []
            with (mock.patch.object(sys, "argv", ["cycle.py", *args]), mock.patch("sys.stdout"), mock.patch("sys.stderr"),
                  mock.patch.object(cycle.argparse.ArgumentParser, "parse_args", lambda parser: seen.append(real(parser)))):
                try:
                    cycle.main()
                except AttributeError:  # main() has no arguments to go on with.
                    return vars(seen[0])
                except SystemExit as exc:
                    return exc.code

        for option, value in before.items():
            full = parsed(option, *value)
            self.assertEqual(full == 0, option == "--help")
            for end in range(3, len(option) + 1):
                short = option[:end]
                unique = sum(name.startswith(short) for name in before) == 1
                with self.subTest(short):
                    self.assertEqual(parsed(short, *value), full if unique else 2)
                    if value:
                        self.assertEqual(parsed(short + "=" + value[0]), full if unique else 2)

    def test_the_page_shows_the_state_that_the_results_gave(self):
        """Run the script of the page on a minimal document and read the heading and the fields of each test."""
        script = """
const fs=require('fs'),vm=require('vm')
const node=tag=>({tag,textContent:'',children:[],setAttribute(){},append(...c){this.children.push(...c)},
  replaceChildren(...c){this.children=c},querySelector(t){return this.children.find(c=>c.tag===t)}})
const ids={},document={getElementById:id=>ids[id]??=node(id),createElement:node}
vm.runInNewContext(fs.readFileSync(0,'utf8').match(/<script>([^]*)<[/]script>/)[1],{document})
const text=n=>[n.textContent,...n.children.flatMap(text)].filter(Boolean)
const all=n=>[n,...n.children.flatMap(all)]
const box=all(ids.lab).find(n=>n.id==='feedback')
console.log(JSON.stringify(all(box).filter(n=>n.tag==='details').map(text)))
"""
        def page(rows):
            html = (HERE / "cycle.template.html").read_text(encoding="utf-8").replace("/*CYCLE_DATA*/", json.dumps(rows))
            done = subprocess.run(["node", "-e", script], input=html, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(done.returncode, 0, done.stderr)
            return json.loads(done.stdout)

        plain = page({"items": self.items, "errors": {}})
        self.assertEqual([row[0].split("\u3000")[1] for row in plain], ["類似候補", "未照合", "予測外", "予測外", "未解決"])
        self.assertTrue(all("導出時の分類" not in row for row in plain))
        question = self.item["focus"][-1]
        question["expect"] = "決めた期待"
        self.tasks = self.assign()
        words = {"pending": "未実施", "running": "実行中", "observed": "結果受領・未判定", "matched": "一致",
                 "mismatch": "不一致", "held": "保留", "undecided": "期待未定"}
        for state, rows in {"pending": [], "running": [self.row(-1, state="running")], "observed": [self.row(-1)],
                            "matched": [self.row(-1, match=True)], "mismatch": [self.row(-1, match=False)],
                            "held": [self.row(-1), self.row(-1, run="run-2")], "undecided": []}.items():
            question["expect"] = "" if state == "undecided" else "決めた期待"
            shown = page({"items": [self.settle(*rows)], "errors": {}, "ignored": {}})[-1]
            self.assertEqual(shown[:3], [question["id"] + "\u3000" + words[state], "導出時の分類", "未解決"])
        # Held feedback in HTML also renders hold_reasons and conflicts via textContent.
        fact_script = script.replace(
            "all(box).filter(n=>n.tag==='details').map(text)",
            "all(box).filter(n=>n.className==='fact').map(text)",
        )
        held_item = self.settle(self.row(0, observed="<b>A</b>"), self.row(0, observed="B"))
        html = (HERE / "cycle.template.html").read_text(encoding="utf-8").replace(
            "/*CYCLE_DATA*/", json.dumps({"items": [held_item], "errors": {}, "ignored": {}})
        )
        done = subprocess.run(["node", "-e", fact_script], input=html, capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, 0, done.stderr)
        held_fact = next(f for f in json.loads(done.stdout) if any("held" in line for line in f))
        self.assertTrue(any("保留理由" in line and "conflicting-observations" in line for line in held_fact))
        self.assertTrue(any("矛盾した値" in line and "<b>A</b>" in line and "B" in line for line in held_fact))

    def test_without_the_options_the_output_stays_as_it_was(self):
        """Rebuild each report from the steps that existed before this feature, then compare all of it."""
        from derived_tests import derive
        from incident_lookup import lookup

        def before(path):
            pack = cycle.read(path)
            plan, cfg = engine.planning(pack, ()), pack["review"]
            trial, trace = cycle.with_requirements(pack, plan)
            item = {k: pack[k] for k in ("id", "revision", "title", "limit")}
            item.update(plan=plan, executed=["simulate", "incident", "derive"], simulation=cycle.simulate(trial, cfg))
            item["incident"] = lookup(list(item["simulation"]["signals"]), cfg["scope"])
            item.update(derived=derive(trial), focus=cycle.focus_tests(item, cfg), feedback=[],
                        examples=engine.check_examples(trial),
                        guards=[{"key": key, "match": True} for key in cfg["mandatory"]], trace=trace,
                        changes=cfg["changes"], requestedProbe=False,
                        probe={"status": "unverified", "limits": "隔離試験は未実施です。", "observed": {}})
            for t in item["focus"]:
                self.assertEqual(list(t), ["id", "tag", "status", "action", "expect", "observe", "back", "execution"])
                self.assertEqual(t["execution"], "pending" if t["expect"] else "undecided")
                if t["back"] != "observe":
                    reason = "事例からの追加観点" if t["expect"] else "期待未決"
                    item["feedback"].append(dict(step=t["back"], reason=t["id"] + " " + reason, action=t["action"]))
            return item | {"state": "checked"}

        keys = ["id", "revision", "title", "limit", "plan", "executed", "simulation", "incident", "derived", "focus",
                "feedback", "examples", "guards", "trace", "changes", "probe", "requestedProbe", "state"]
        with TemporaryDirectory() as tmp:
            for n, (args, paths) in enumerate(((["--input", TEMPLATE], [TEMPLATE]), ([], sorted(PACKS.glob("*.json"))))):
                view = Path(tmp) / f"{n}.html"
                done = command(*args, "--json", "--html", view)
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                items = [{k: item[k] for k in keys} for item in map(before, paths)]
                # Compare the text, so that the order of fields and the number format count too.
                self.assertEqual(done.stdout, json.dumps({"items": items, "errors": {}}, ensure_ascii=False) + "\n")
                self.assertIn(done.stdout.strip().replace("<", "\\u003c"), view.read_text(encoding="utf-8"))
        done = command("--input", TEMPLATE)
        self.assertEqual((done.returncode, done.stderr, len(done.stdout.splitlines())), (0, "", 7))
        self.assertEqual(done.stdout.splitlines()[-1],
                         "この判定は選択したモデルの範囲です。重点試験案、製品の受入、配備は未実施です。")

    def test_proposal_only_distinguishes_undecided_from_pending(self):
        self.assertTrue(any(t["execution"] == "undecided" and not t["expect"] for t in self.item["focus"]))
        self.assertTrue(any(t["execution"] == "pending" and t["expect"] for t in self.item["focus"]))
        self.assertTrue(all(t["execution"] == ("pending" if t["expect"] else "undecided")
                            for t in self.item["focus"]))

    def test_held_feedback_carries_sorted_reasons_conflicts_and_expect(self):
        cases = [
            ("runs", [self.row(state="running", run="run-2"), self.row(state="running", run="run-1")],
             ["conflicting-runs"], {"runs": ["run-1", "run-2"]}),
            ("observations", [self.row(observed="B"), self.row(observed="A")],
             ["conflicting-observations"], {"observed": ["A", "B"]}),
            ("verdicts", [self.row(match=True), self.row(match=False)],
             ["conflicting-verdicts"], {"verdicts": [False, True]}),
            ("return-to", [self.row(match=False, return_to="implementation"),
                           self.row(match=False, return_to="design")],
             ["conflicting-return-to"], {"return_to": ["design", "implementation"]}),
            ("combined", [self.row(run="run-2", observed="B", match=False, return_to="observe"),
                          self.row(run="run-1", observed="A", match=True),
                          self.row(run="run-2", observed="B", match=False, return_to="design")],
             ["conflicting-observations", "conflicting-return-to", "conflicting-runs", "conflicting-verdicts"],
             {"runs": ["run-1", "run-2"], "observed": ["A", "B"], "verdicts": [False, True],
              "return_to": ["design", "observe"]}),
        ]
        expected_expect = self.item["focus"][0]["expect"]
        for name, rows, expected_reasons, expected_conflicts in cases:
            with self.subTest(name):
                for order in (rows, rows[::-1]):
                    item = self.settle(*order)
                    self.assertEqual((item["focus"][0]["execution"], item["state"]), ("held", "incomplete"))
                    entry, = [r for r in item["feedback"] if r["reason"] == self.tasks[0]["id"] + " held"]
                    self.assertEqual(entry["step"], "observe")
                    self.assertEqual(entry["hold_reasons"], expected_reasons)
                    self.assertEqual(entry["conflicts"], expected_conflicts)
                    self.assertEqual(entry["expect"], expected_expect)
        # summary() prints hold_reasons and conflicts on the held feedback line.
        item = self.settle(self.row(match=False, return_to="design"),
                           self.row(match=False, return_to="implementation"))
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            cycle.summary({"items": [item], "errors": {}, "ignored": {}})
        held_line = next(line for line in buf.getvalue().splitlines() if self.tasks[0]["id"] + " held" in line)
        self.assertIn("conflicting-return-to", held_line)
        self.assertIn('"return_to": ["design", "implementation"]', held_line)

    def test_assignments_with_rows_reissues_only_pending_without_leaking_answers(self):
        # Cover running, observed, matched, mismatch, held, changed-expectation, other-target, other-test.
        self.assertGreaterEqual(len(self.tasks), 4)
        rows = [
            self.row(0, state="running"),
            self.row(1, state="observed"),
            self.row(2, match=True),
            self.row(3, match=False, return_to="design"),
        ]
        remaining = focus_results.assignments(self.items, TARGET, self.packs, KEY, rows=rows)
        self.assertEqual(remaining, [])
        # Keep index 3 pending; index 0 running, index 1 held, index 2 changed-expectation (still observed).
        rows_partial = [
            self.row(0, state="running"),
            self.row(1, match=False, return_to="design"),
            self.row(1, match=False, return_to="implementation"),
            self.row(2, match=True, expect="以前の期待"),
            self.row(3, match=True, target="b" * 40),  # other-target: ignored -> index 3 remains pending
            dict(target=TARGET, definition="0" * 64),  # other-test: ignored
        ]
        remaining = focus_results.assignments(self.items, TARGET, self.packs, KEY, rows=rows_partial)
        self.assertEqual([t["id"] for t in remaining], [self.tasks[3]["id"]])
        self.assertEqual(remaining[0].keys(), {"id", "target", "definition", "tag", "action", "observe"})
        for forbidden in ("expect", "return_to", "back", "observed", "match"):
            self.assertNotIn(forbidden, remaining[0])
        # Malformed row is refused with row number.
        with self.assertRaisesRegex(ValueError, "results: malformed row 2$"):
            focus_results.assignments(self.items, TARGET, self.packs, KEY,
                                      rows=[self.row(0, state="running"), self.row(1, run="")])
        for bad_rows in (None, {}, 123, "x"):
            with self.subTest(bad_rows=bad_rows), self.assertRaisesRegex(ValueError, "results: expected rows"):
                focus_results.assignments(self.items, TARGET, self.packs, KEY, rows=bad_rows)


class Command(unittest.TestCase):
    """The findings of the reviews, reproduced with the real command and a registered case."""
    def run_case(self, tmp, edit=lambda rows: rows):
        bound = ["--pack", "cms", "--target", "current", "--key", key_file(tmp)]
        tasks = json.loads(command(*bound, "--assign").stdout)
        expect = {t["id"]: t["expect"] for t in json.loads(command("--pack", "cms", "--json").stdout)["items"][0]["focus"]}
        rows = [dict(t, run="run-1", state="observed", observed="actual A", match=True, expect=expect[t["id"]])
                for t in tasks]
        path = Path(tmp) / "rows.json"
        path.write_text(json.dumps(edit(rows)), encoding="utf-8")
        return command(*bound, "--observations", path, "--json")

    def test_invalid_observation_is_rejected_before_output(self):
        with TemporaryDirectory() as tmp:
            result = self.run_case(tmp, lambda rows: [rows[0] | dict(match=False, observed="bad\ud800")])
            self.assertIn("malformed row", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertEqual(result.stdout, "")

    def test_legacy_stdout_preserves_observation(self):
        with TemporaryDirectory() as tmp:
            evidence = "a \u2014 b \U0001f680"
            result = self.run_case(tmp, lambda rows: [rows[0] | dict(match=False, observed=evidence)])
            legacy = subprocess.run(result.args, capture_output=True, env=dict(os.environ, PYTHONIOENCODING="cp932"))
            self.assertEqual(legacy.returncode, result.returncode, legacy.stderr)
            self.assertEqual(json.loads(legacy.stdout.decode("cp932")), json.loads(result.stdout))
            self.assertIn(evidence, result.stdout)

    def test_a_damaged_mismatch_from_another_run_is_refused(self):
        def add(change=(), drop=()):
            return lambda rows: rows + [{k: v for k, v in (rows[0] | dict(run="run-2", match=False) | dict(change)).items()
                                         if k not in drop}]
        with TemporaryDirectory() as tmp:
            done = self.run_case(tmp, edit=add())
            self.assertEqual((done.returncode, json.loads(done.stdout)["items"][0]["focus"][0]["execution"]), (2, "held"))
            for edit in (add(drop=["observe"]), add(drop=["tag"]), add(drop=["action"]), add({"action": None})):
                done = self.run_case(tmp, edit=edit)
                self.assertEqual((done.returncode, done.stdout), (2, ""))
                self.assertIn("results: malformed row 6", done.stderr)

    def test_a_matched_test_leaves_no_instruction(self):
        with TemporaryDirectory() as tmp:
            plain = json.loads(command("--pack", "cms", "--json").stdout)["items"][0]
            proposed = [row["reason"].split()[0] for row in plain["feedback"] if row["reason"].startswith("cms/")]
            self.assertEqual(proposed, ["cms/v2/focus-03", "cms/v2/focus-04"])
            done = self.run_case(tmp)
            item, = json.loads(done.stdout)["items"]
            self.assertEqual((done.returncode, item["state"]), (0, "checked"))
            self.assertEqual(item["feedback"], [row for row in plain["feedback"] if not row["reason"].startswith("cms/")])
            done = self.run_case(tmp, edit=lambda rows: rows[:2] + [rows[2] | dict(match=False)] + rows[3:])
            item, = json.loads(done.stdout)["items"]
            self.assertEqual([(row["step"], row["reason"]) for row in item["feedback"] if row["reason"].startswith("cms/")],
                             [("design", "cms/v2/focus-03 事例からの追加観点"), ("unknown", "cms/v2/focus-03 mismatch")])

    def test_an_assignment_only_reads_the_key_of_the_caller(self):
        with TemporaryDirectory() as tmp:
            key, broken, missing = key_file(tmp), Path(tmp) / "broken.json", Path(tmp) / "missing"
            broken.write_text("{}", encoding="utf-8")
            files = sorted(Path(tmp).iterdir())
            for target in ("", " ", "\u00a0", "a\nb", " a"):
                done = command("--pack", "cms", "--assign", "--target", target, "--key", key)
                self.assertEqual((done.returncode, done.stdout), (2, ""), repr(target))
            done = command("--pack", "cms", "--assign", "--target", "a b", "--key", missing)
            self.assertEqual((done.returncode, done.stdout), (2, ""))
            done = command("--input", broken, "--assign", "--target", "a b", "--key", key)
            self.assertEqual((done.returncode, done.stdout), (2, "[]\n"))
            first = command("--pack", "cms", "--risk", "release", "--assign", "--target", "a b", "--key", key)
            again = command("--pack", "cms", "--assign", "--target", "a b", "--key", key)
            self.assertEqual((first.returncode, again.returncode, first.stdout), (0, 0, again.stdout))
            self.assertEqual(len(json.loads(first.stdout)), 5)
            self.assertEqual((sorted(Path(tmp).iterdir()), key.read_text(encoding="ascii")), (files, KEY.hex()))
            key.write_text("0" * 64, encoding="ascii")
            other = command("--pack", "cms", "--assign", "--target", "a b", "--key", key)
            self.assertNotEqual(json.loads(other.stdout), json.loads(again.stdout))

    def test_a_case_with_only_undecided_tests_reaches_the_requirement(self):
        with TemporaryDirectory() as tmp:
            pack = json.loads(TEMPLATE.read_text(encoding="utf-8"))
            pack["plan"]["add"] = []
            question, = pack["review"]["questions"][:1]
            pack["review"]["questions"] = [question | {"expect": ""}]
            source, rows = Path(tmp) / "case.json", Path(tmp) / "rows.json"
            source.write_text(json.dumps(pack), encoding="utf-8")
            rows.write_text("[]", encoding="utf-8")
            bound = ["--input", source, "--target", "current", "--key", key_file(tmp)]
            done = command(*bound, "--assign")
            self.assertEqual((done.returncode, done.stdout), (0, "[]\n"), done.stderr)
            done = command(*bound, "--observations", rows, "--json")
            item, = json.loads(done.stdout)["items"]
            self.assertEqual((done.returncode, item["state"]), (2, "incomplete"))
            self.assertEqual({t["execution"] for t in item["focus"]}, {"undecided"})
            self.assertIn("spec", [row["step"] for row in item["feedback"]])

    def test_lifecycle_restart_reissue_conflict_and_version_change(self):
        with TemporaryDirectory() as tmp:
            key = key_file(tmp)
            obs = Path(tmp) / "observations.json"
            view = Path(tmp) / "report.html"
            # 1. Proposal-only distinguishes undecided from pending (--json and --html).
            proposal = command("--input", TEMPLATE, "--json", "--html", view)
            self.assertEqual(proposal.returncode, 0, proposal.stderr)
            proposed_item, = json.loads(proposal.stdout)["items"]
            self.assertTrue(all(t["execution"] == ("pending" if t["expect"] else "undecided")
                                for t in proposed_item["focus"]))
            self.assertIn('"execution": "undecided"', view.read_text(encoding="utf-8"))
            expect = {t["id"]: t["expect"] for t in proposed_item["focus"] if t["expect"]}

            # 2. Initial --assign issues all decided tasks without leaking answers.
            v1 = ["--input", TEMPLATE, "--target", "v1-commit", "--key", key]
            first_assign = command(*v1, "--assign")
            self.assertEqual((first_assign.returncode, first_assign.stderr), (0, ""))
            tasks = json.loads(first_assign.stdout)
            self.assertEqual([t["id"] for t in tasks], list(expect))
            for task in tasks:
                self.assertEqual(task.keys(), {"id", "target", "definition", "tag", "action", "observe"})
                self.assertNotIn(expect[task["id"]], json.dumps(task, ensure_ascii=False))

            # 3. Restart during running: --assign --observations does not reissue running tasks.
            running0 = dict(tasks[0], run="r1", state="running", observed=None, match=None, expect=None)
            obs.write_text(json.dumps([running0]), encoding="utf-8")
            reissued = command(*v1, "--assign", "--observations", obs)
            self.assertEqual((reissued.returncode, reissued.stderr), (0, ""))
            self.assertEqual([t["id"] for t in json.loads(reissued.stdout)], [t["id"] for t in tasks[1:]])

            # 4. Resent matched row counts once and stays excluded from reissue.
            matched0 = dict(tasks[0], run="r1", state="observed", observed="ok", match=True, expect=expect[tasks[0]["id"]])
            obs.write_text(json.dumps([running0, matched0, matched0]), encoding="utf-8")
            reissued = command(*v1, "--assign", "--observations", obs)
            self.assertEqual((reissued.returncode, reissued.stderr), (0, ""))
            self.assertEqual([t["id"] for t in json.loads(reissued.stdout)], [t["id"] for t in tasks[1:]])

            # 5. Partial failure (malformed row) refuses both --assign --observations and --observations.
            obs.write_text(json.dumps([matched0, dict(tasks[1], run="", state="running", observed=None, match=None, expect=None)]),
                           encoding="utf-8")
            for extra in (["--assign", "--observations", obs], ["--observations", obs, "--json"]):
                failed = command(*v1, *extra)
                self.assertEqual((failed.returncode, failed.stdout), (2, ""))
                self.assertIn("results: malformed row 2", failed.stderr)

            # 6. Conflicting return_to becomes held with hold_reasons & conflicts and is not reissued.
            mm1_a = dict(tasks[1], run="r2", state="observed", observed="ng", match=False,
                         expect=expect[tasks[1]["id"]], return_to="design")
            mm1_b = mm1_a | {"return_to": "implementation"}
            obs.write_text(json.dumps([matched0, mm1_a, mm1_b]), encoding="utf-8")
            held_report = command(*v1, "--observations", obs, "--json")
            self.assertEqual((held_report.returncode, held_report.stderr), (2, ""))
            held_item, = json.loads(held_report.stdout)["items"]
            held_entry, = [f for f in held_item["feedback"] if f["reason"] == tasks[1]["id"] + " held"]
            self.assertEqual(held_entry["hold_reasons"], ["conflicting-return-to"])
            self.assertEqual(held_entry["conflicts"], {"return_to": ["design", "implementation"]})
            self.assertEqual(held_entry["expect"], expect[tasks[1]["id"]])
            reissued = command(*v1, "--assign", "--observations", obs)
            self.assertEqual((reissued.returncode, reissued.stderr), (0, ""))
            self.assertEqual([t["id"] for t in json.loads(reissued.stdout)], [t["id"] for t in tasks[2:]])

            # 7. Target version change: old rows are other-target, all tasks are issued for v2.
            v2 = ["--input", TEMPLATE, "--target", "v2-commit", "--key", key]
            v2_assign = command(*v2, "--assign", "--observations", obs)
            self.assertEqual((v2_assign.returncode, v2_assign.stderr), (0, ""))
            v2_tasks = json.loads(v2_assign.stdout)
            self.assertEqual([t["id"] for t in v2_tasks], list(expect))
            v2_settle = command(*v2, "--observations", obs, "--json")
            self.assertEqual((v2_settle.returncode, v2_settle.stderr), (2, ""))
            v2_report = json.loads(v2_settle.stdout)
            self.assertEqual(v2_report["ignored"], {"other-target": 3})
            self.assertEqual({t["execution"] for t in v2_report["items"][0]["focus"]}, {"pending", "undecided"})

            # 8. All decided matched -> empty reissue []; pending never counts as pass.
            cms_v1 = ["--pack", "cms", "--target", "v1-commit", "--key", key]
            cms_tasks = json.loads(command(*cms_v1, "--assign").stdout)
            cms_expect = {t["id"]: t["expect"] for t in json.loads(command("--pack", "cms", "--json").stdout)["items"][0]["focus"]}
            cms_rows = [dict(t, run="r", state="observed", observed="ok", match=True, expect=cms_expect[t["id"]])
                        for t in cms_tasks]
            obs.write_text(json.dumps(cms_rows[:-1]), encoding="utf-8")
            partial = command(*cms_v1, "--observations", obs, "--json")
            self.assertEqual((partial.returncode, json.loads(partial.stdout)["items"][0]["state"]), (2, "incomplete"))
            obs.write_text(json.dumps(cms_rows), encoding="utf-8")
            complete = command(*cms_v1, "--observations", obs, "--json")
            self.assertEqual((complete.returncode, json.loads(complete.stdout)["items"][0]["state"]), (0, "checked"))
            empty_reissue = command(*cms_v1, "--assign", "--observations", obs)
            self.assertEqual((empty_reissue.returncode, empty_reissue.stderr, json.loads(empty_reissue.stdout)),
                             (0, "", []))

    def test_observation_file_matrix_across_output_modes(self):
        """Cover all 8 observation file contents x 6 output mode combinations."""
        with TemporaryDirectory() as tmp:
            bound = ["--input", TEMPLATE, "--target", TARGET, "--key", key_file(tmp)]
            expected_tasks = json.loads(command(*bound, "--assign").stdout)
            contents = {
                "null": "null",
                "empty": "",
                "object": "{}",
                "number": "123",
                "string": '"x"',
                "empty_array": "[]",
                "broken_json": "{",
                "missing": None,
            }
            for idx, (label, body) in enumerate(contents.items()):
                obs = Path(tmp) / f"obs_{idx}_{label}.json"
                if body is not None:
                    obs.write_text(body, encoding="utf-8")
                modes = [
                    ("assign_obs", ["--assign", "--observations", obs]),
                    ("obs_only", ["--observations", obs]),
                    ("obs_json", ["--observations", obs, "--json"]),
                    ("obs_html", ["--observations", obs, "--html", Path(tmp) / f"out_{idx}.html"]),
                    ("assign_obs_json", ["--assign", "--observations", obs, "--json"]),
                    ("assign_obs_html", ["--assign", "--observations", obs, "--html", Path(tmp) / f"bad_{idx}.html"]),
                ]
                for mode_name, extra in modes:
                    with self.subTest(content=label, mode=mode_name):
                        res = command(*bound, *extra)
                        html_path = extra[-1] if isinstance(extra[-1], Path) and extra[-1].suffix == ".html" else None
                        if mode_name in ("assign_obs_json", "assign_obs_html"):
                            self.assertEqual((res.returncode, res.stdout), (2, ""))
                            self.assertNotEqual(res.stderr, "")
                            if html_path:
                                self.assertFalse(html_path.exists())
                        elif label == "empty_array":
                            self.assertEqual(res.stderr, "")
                            if mode_name == "assign_obs":
                                self.assertEqual(res.returncode, 0)
                                self.assertEqual(json.loads(res.stdout), expected_tasks)
                            else:
                                self.assertEqual(res.returncode, 2)
                                self.assertNotEqual(res.stdout, "")
                                if html_path:
                                    self.assertTrue(html_path.exists())
                        else:
                            self.assertEqual((res.returncode, res.stdout), (2, ""))
                            self.assertNotEqual(res.stderr, "")
                            if label in ("null", "object", "number", "string"):
                                self.assertIn("results: expected rows", res.stderr)
                            if html_path:
                                self.assertFalse(html_path.exists())

    def test_pre_launch_running_record_prevents_double_launch_contrast(self):
        """Contrast following the pre-launch running-record procedure vs stopping before recording."""
        with TemporaryDirectory() as tmp:
            bound = ["--input", TEMPLATE, "--target", TARGET, "--key", key_file(tmp)]
            first = command(*bound, "--assign")
            self.assertEqual((first.returncode, first.stderr), (0, ""))
            tasks = json.loads(first.stdout)
            self.assertGreaterEqual(len(tasks), 2)

            # Without recording running before launch (stopped with empty observations []):
            # the same tasks are reissued.
            obs_unrecorded = Path(tmp) / "unrecorded.json"
            obs_unrecorded.write_text("[]", encoding="utf-8")
            without_record = command(*bound, "--assign", "--observations", obs_unrecorded)
            self.assertEqual((without_record.returncode, without_record.stderr), (0, ""))
            self.assertEqual(json.loads(without_record.stdout), tasks)

            # With recording running atomically before launching the observer:
            # the started task is excluded from reissue on restart.
            obs_recorded = Path(tmp) / "recorded.json"
            obs_tmp = Path(tmp) / "recorded.json.tmp"
            running_row = dict(tasks[0], run="run-1", state="running", observed=None, match=None, expect=None)
            obs_tmp.write_text(json.dumps([running_row], ensure_ascii=False), encoding="utf-8")
            os.replace(obs_tmp, obs_recorded)
            with_record = command(*bound, "--assign", "--observations", obs_recorded)
            self.assertEqual((with_record.returncode, with_record.stderr), (0, ""))
            reissued = json.loads(with_record.stdout)
            self.assertEqual([t["id"] for t in reissued], [t["id"] for t in tasks[1:]])
            self.assertNotIn(tasks[0]["id"], [t["id"] for t in reissued])

    def test_assign_ascii_stdout_uses_ensure_ascii(self):
        with TemporaryDirectory() as tmp:
            bound = ["--input", str(TEMPLATE), "--target", TARGET, "--key", str(key_file(tmp))]
            utf8_res = command(*bound, "--assign")
            self.assertEqual((utf8_res.returncode, utf8_res.stderr), (0, ""))
            env = dict(os.environ, PYTHONIOENCODING="ascii")
            ascii_cmd = [sys.executable, "-B", str(HERE / "cycle.py"), *bound, "--assign"]
            ascii_res = subprocess.run(ascii_cmd, capture_output=True, env=env)
            self.assertEqual((ascii_res.returncode, ascii_res.stderr), (0, b""))
            self.assertEqual(json.loads(ascii_res.stdout.decode("ascii")), json.loads(utf8_res.stdout))
            obs = Path(tmp) / "obs.json"
            obs.write_text("[]", encoding="utf-8")
            ascii_obs = subprocess.run([*ascii_cmd, "--observations", str(obs)], capture_output=True, env=env)
            self.assertEqual((ascii_obs.returncode, ascii_obs.stderr), (0, b""))
            self.assertEqual(json.loads(ascii_obs.stdout.decode("ascii")), json.loads(utf8_res.stdout))

    def test_multi_ticket_append_procedure_survives_restart_at_every_stage(self):
        """Extract and run all CYCLE.md commands across stop/restart and arrival-order combinations."""
        doc = (HERE / "CYCLE.md").read_text(encoding="utf-8")
        py_snippets = []
        assign_lines = []
        for line in doc.splitlines():
            if line.startswith('python3 -B -c "') and '" "$WORK"' in line:
                py_snippets.append(line.split('python3 -B -c "', 1)[1].rsplit('" "$WORK"', 1)[0])
            elif line.startswith("python3 -B modules/design_cycle/cycle.py") and "--assign" in line:
                assign_lines.append(line)
        self.assertEqual(len(py_snippets), 3, "Expected init, running-append, and observed-append commands in CYCLE.md")
        self.assertEqual(len(assign_lines), 1, "Expected unified --assign --observations command in CYCLE.md")
        init_code, running_code, observed_code = py_snippets
        assign_line = assign_lines[0]
        self.assertIn('--observations "$WORK/observations.json"', assign_line)
        self.assertIn('> "$WORK/tasks.json"', assign_line)
        assign_tokens = assign_line.split(">", 1)[0].strip().split()[3:]

        def run_py(code, *args):
            return subprocess.run([sys.executable, "-B", "-c", code, *args], capture_output=True, text=True)

        def run_assign(work):
            expanded = [
                tok.strip('"').replace("$WORK", str(work))
                for tok in assign_tokens
            ]
            res = subprocess.run([sys.executable, "-B", str(HERE / "cycle.py"), *expanded],
                                 cwd=HERE.parents[1], capture_output=True, text=True, encoding="utf-8")
            self.assertEqual((res.returncode, res.stderr), (0, ""))
            (work / "tasks.json").write_text(res.stdout, encoding="utf-8")
            return json.loads(res.stdout)

        # (A)-(B) Stop mid-init and before os.replace; resuming from Step 0/1 never overwrites key or loses tasks.
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            self.assertEqual(run_py(init_code, str(work)).returncode, 0)
            key_before = (work / "focus.key").read_text(encoding="ascii")
            (work / "observations.json").unlink()  # Simulated stop mid-Step 0.
            self.assertEqual(run_py(init_code, str(work)).returncode, 0)
            self.assertEqual((work / "focus.key").read_text(encoding="ascii"), key_before)
            self.assertEqual(json.loads((work / "observations.json").read_text(encoding="utf-8")), [])

            # Stop after Step 1 / before Step 2 os.replace: re-running Step 1 reissues all 4 tasks.
            tasks_first = run_assign(work)
            self.assertEqual(len(tasks_first), 4)
            tasks_retry = run_assign(work)
            self.assertEqual(tasks_retry, tasks_first)
            all_ids = [t["id"] for t in tasks_first]

            # (C) Medium 1 exact scenario: start ticket 0 (run-1), stop & run Step 1 (overwrites tasks.json to [1,2,3]),
            # then late observation for run-1 arrives -> must attach to ticket 0, leaving ticket 1 pending!
            self.assertEqual(run_py(running_code, str(work), "run-1").returncode, 0)
            after_start_0 = run_assign(work)
            self.assertEqual([t["id"] for t in after_start_0], all_ids[1:])
            self.assertEqual(run_py(observed_code, str(work), "run-1", "obs-0-after-reissue").returncode, 0)
            after_obs_0 = run_assign(work)
            self.assertEqual([t["id"] for t in after_obs_0], all_ids[1:])

            # Verify ticket 0 has obs-0-after-reissue and ticket 1 is still pending (never falsely observed).
            mid_report = json.loads(command("--input", TEMPLATE, "--target", "v1", "--key", work / "focus.key",
                                            "--observations", work / "observations.json", "--json").stdout)
            mid_by_id = {f["id"]: f for f in mid_report["items"][0]["focus"]}
            mid_rows = json.loads((work / "observations.json").read_text(encoding="utf-8"))
            mid_obs_by_id = {r["id"]: r["observed"] for r in mid_rows if r["state"] == "observed"}
            self.assertEqual((mid_by_id[all_ids[0]]["execution"], mid_obs_by_id.get(all_ids[0])),
                             ("observed", "obs-0-after-reissue"))
            self.assertEqual((mid_by_id[all_ids[1]]["execution"], all_ids[1] in mid_obs_by_id), ("pending", False))

            # (D) Out-of-order completion: start ticket 1 (run-2), reissue, start ticket 2 (run-3),
            # finish ticket 2 BEFORE ticket 1, then late arrival of ticket 1, then ticket 3.
            self.assertEqual(run_py(running_code, str(work), "run-2").returncode, 0)
            self.assertEqual([t["id"] for t in run_assign(work)], all_ids[2:])
            self.assertEqual(run_py(running_code, str(work), "run-3").returncode, 0)
            self.assertEqual([t["id"] for t in run_assign(work)], all_ids[3:])
            self.assertEqual(run_py(observed_code, str(work), "run-3", "obs-2-early").returncode, 0)
            self.assertEqual(run_py(observed_code, str(work), "run-2", "obs-1-late").returncode, 0)
            self.assertEqual([t["id"] for t in run_assign(work)], all_ids[3:])
            self.assertEqual(run_py(running_code, str(work), "run-4").returncode, 0)
            self.assertEqual(run_assign(work), [])
            self.assertEqual(run_py(observed_code, str(work), "run-4", "obs-3-final").returncode, 0)
            self.assertEqual(run_assign(work), [])

            # (E) Duplicate delivery of the exact same result counts once and keeps ignored empty.
            self.assertEqual(run_py(observed_code, str(work), "run-1", "obs-0-after-reissue").returncode, 0)
            # (G) Duplicate run on Step 2 is refused without modifying observations.json.
            before_dup = (work / "observations.json").read_bytes()
            self.assertNotEqual(run_py(running_code, str(work), "run-1").returncode, 0)
            self.assertEqual((work / "observations.json").read_bytes(), before_dup)

            final = command("--input", TEMPLATE, "--target", "v1", "--key", work / "focus.key",
                            "--observations", work / "observations.json", "--json")
            self.assertEqual((final.returncode, final.stderr), (2, ""))
            report = json.loads(final.stdout)
            self.assertEqual(report["ignored"], {})
            by_id = {f["id"]: f for f in report["items"][0]["focus"]}
            expected_obs = {
                all_ids[0]: "obs-0-after-reissue",
                all_ids[1]: "obs-1-late",
                all_ids[2]: "obs-2-early",
                all_ids[3]: "obs-3-final",
            }
            final_rows = json.loads((work / "observations.json").read_text(encoding="utf-8"))
            obs_sets = {}
            for r in final_rows:
                if r["state"] == "observed":
                    obs_sets.setdefault(r["id"], set()).add(r["observed"])
            for tid, text in expected_obs.items():
                self.assertEqual((by_id[tid]["execution"], obs_sets.get(tid)), ("observed", {text}))

            # (F) Another run reporting for an already-started ticket becomes held (conflicting-runs) and is not reissued.
            rows = json.loads((work / "observations.json").read_text(encoding="utf-8"))
            rows.append(dict(tasks_first[0], run="run-other", state="observed", observed="other-result",
                             match=None, expect=None))
            (work / "observations.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
            held_res = command("--input", TEMPLATE, "--target", "v1", "--key", work / "focus.key",
                               "--observations", work / "observations.json", "--json")
            self.assertEqual((held_res.returncode, held_res.stderr), (2, ""))
            held_item = json.loads(held_res.stdout)["items"][0]
            held_focus = {f["id"]: f["execution"] for f in held_item["focus"]}
            self.assertEqual(held_focus[all_ids[0]], "held")
            self.assertEqual(run_assign(work), [])

    def test_held_summary_with_non_cp932_chars_succeeds_across_encodings(self):
        """Summary output for held conflicts keeps readable CP932 Japanese, backslashreplaces unencodable chars, and exits 2."""
        samples = [
            ("accent", "見た caf\u00e9", "\\xe9"),
            ("check", "見た ok \u2713", "\\u2713"),
            ("emdash", "見た a \u2014 b", "\\u2014"),
            ("emoji", "見た rocket \U0001f680", "\\U0001f680"),
            ("all", "見た caf\u00e9 \u2713 \u2014 \U0001f680", "\\u2713"),
        ]
        with TemporaryDirectory() as tmp:
            bound = ["--input", str(TEMPLATE), "--target", TARGET, "--key", str(key_file(tmp))]
            tasks = json.loads(command(*bound, "--assign").stdout)
            obs = Path(tmp) / "held_non_cp932.json"
            for label, text, escaped in samples:
                row_a = dict(tasks[0], run="r-enc", state="observed", observed="見た", match=None, expect=None)
                row_b = dict(tasks[0], run="r-enc", state="observed", observed=text, match=None, expect=None)
                obs.write_text(json.dumps([row_a, row_b], ensure_ascii=False), encoding="utf-8")
                for enc in ("cp932", "ascii", "utf-8"):
                    with self.subTest(sample=label, encoding=enc):
                        env = dict(os.environ, PYTHONIOENCODING=enc)
                        res = subprocess.run(
                            [sys.executable, "-B", str(HERE / "cycle.py"), *bound, "--observations", str(obs)],
                            capture_output=True, env=env,
                        )
                        self.assertEqual((res.returncode, res.stderr), (2, b""))
                        out = res.stdout.decode(enc)
                        self.assertIn("conflicting-observations", out)
                        self.assertIn("held", out)
                        if enc == "utf-8":
                            self.assertIn(text, out)
                            self.assertIn("重点試験", out)
                            self.assertIn("製品の受入と配備は未実施です。", out)
                        elif enc == "cp932":
                            self.assertIn("見た", out)
                            self.assertNotIn("\\u898b", out)
                            self.assertIn(escaped, out)
                            self.assertIn("重点試験", out)
                            self.assertIn("製品の受入と配備は未実施です。", out)
                        else:
                            self.assertIn(escaped, out)
                            self.assertGreaterEqual(len(out.splitlines()), 4)


if __name__ == "__main__":
    unittest.main()
