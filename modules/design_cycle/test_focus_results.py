"""The proposals always come from the real cycle and its real plan, never from a handwritten list."""
from copy import deepcopy
from itertools import permutations
import hashlib
import json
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


class FocusResults(unittest.TestCase):
    def setUp(self):
        self.load(inputs=[TEMPLATE])
        self.item, = self.items

    def load(self, **kw):
        packs = {}
        self.items = cycle.collect(packs=packs, **kw)["items"]
        self.seals = {name: focus_results.seal(pack, KEY) for name, pack in packs.items()}
        self.tasks = self.assign()

    def assign(self):
        return focus_results.assignments(self.items, TARGET, self.seals)

    def row(self, n=0, state="observed", match=None, run="run-1", observed="旧版は保留", **kw):
        expect = next(t["expect"] for t in self.item["focus"] if t["id"] == self.tasks[n]["id"])
        return dict(self.tasks[n], run=run, state=state, observed=observed if state == "observed" else None,
                    match=match, expect=None if match is None else expect) | kw

    def settle(self, *rows, target=TARGET, ignored=None):
        items = deepcopy(self.items)
        self.assertEqual(focus_results.settle(items, list(rows), target, self.seals), ignored or {})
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
                carried = [row["reason"] for row in item["feedback"][before:]]
                self.assertEqual(carried, [f"{t['id']} {t['execution']}" for t in item["focus"]
                                           if t["execution"] not in ("matched", "undecided")])
                self.assertTrue(all(row["step"] == "observe" for row in item["feedback"][before:]))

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
                    {k: v for k, v in good.items() if k != "run"}, [], None):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "results: "):
                self.settle(bad)
        for rows, target in (({}, TARGET), ([], None), ([], "")):
            with self.assertRaisesRegex(ValueError, "results: "):
                focus_results.settle(self.items, rows, target, self.seals)
        self.assertRaises(ValueError, focus_results.assignments, self.items, "", self.seals)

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
        self.assertEqual(self.settle(self.row(-1, match=True), ignored={"changed-test": 1})["focus"][-1]["execution"], "pending")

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
                item = self.settle(judged, ignored={"changed-test": 1})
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

        given = focus_results.seal(pack("hold"), KEY)
        self.assertRegex(given, "^[0-9a-f]{64}$")
        for guess in ("ready", "hold"):
            for known in (pack(guess), pack(guess) | {"review": pack("")["review"]}):
                for raw in (json.dumps(known), json.dumps(known, ensure_ascii=False), json.dumps(known, sort_keys=True)):
                    self.assertNotEqual(hashlib.sha256(raw.encode()).hexdigest(), given)
            self.assertNotEqual(focus_results.seal(pack(guess), bytes(32)), given)

    def test_the_key_is_created_once_and_only_for_assignments(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "key"
            self.assertRaises(OSError, focus_results.read_key, path)
            key = focus_results.read_key(path, create=True)
            self.assertEqual((len(key), focus_results.read_key(path, create=True), focus_results.read_key(path)), (32, key, key))
            self.assertNotEqual(focus_results.read_key(Path(tmp) / "other", create=True), key)
            for bad in ("", "00", "{}", "g" * 64):
                path.write_text(bad, encoding="utf-8")
                self.assertRaisesRegex(ValueError, "results: ", focus_results.read_key, path, create=True)

    def test_every_registered_definition_can_still_be_assigned(self):
        self.load()
        seals = self.seals
        for precedents in (False, True):
            self.load(precedents=precedents)
            self.assertEqual(len(self.items), len(list(PACKS.glob("*.json"))))
            expect = {t["id"]: t["expect"] for i in self.items for t in i["focus"]}
            self.assertEqual([t["id"] for t in self.tasks], [key for key, value in expect.items() if value])
            rows = [dict(t, run="r", state="observed", observed="ok", match=True, expect=expect[t["id"]])
                    for t in self.tasks]
            self.assertEqual(self.seals, seals)  # Published leads add questions, not another definition.
            self.assertEqual(focus_results.settle(self.items, rows, TARGET, self.seals), {})
            self.assertEqual({t["execution"] for i in self.items for t in i["focus"] if t["expect"]}, {"matched"})

    def test_unrelated_rows_are_counted_without_hiding_the_others(self):
        undecided = self.item["focus"][-1]
        good = [self.row(n, match=True) for n in range(len(self.tasks))]
        unrelated = {"other-target": [self.row(target="b" * 40), self.row(target="b" * 40, id="cms/v1/focus-01"),
                                      dict(id="old", target="b" * 40)],
                     "unknown-test": [self.row(id="media/v1/focus-01"), self.row(id="daily-report/v0/focus-01")],
                     "changed-test": [self.row(**{k: "別の内容"}) for k in ("definition", "tag", "action", "observe")]
                     + [self.row(action="obsolete", match=True, expect=None), dict(id=self.tasks[0]["id"], target=TARGET)],
                     "undecided-test": [self.row(**{k: undecided[k] for k in ("id", "tag", "action", "observe")})]}
        every = [row for rows in unrelated.values() for row in rows]
        resent = [dict(reversed(row.items())) for row in every]  # The order of fields is not content.
        for rows in (good + every, every + good, every + good + resent, resent + every + good + every):
            item = self.settle(*rows, ignored={k: len(v) for k, v in unrelated.items()})
            self.assertEqual([t["execution"] for t in item["focus"]], ["matched"] * len(good) + ["undecided"])

    def test_a_resent_void_judgment_counts_once_but_different_ones_apart(self):
        rows = [self.row(match=True, expect="old"), self.row(match=False, expect="old"), self.row(match=True, expect="older")]
        for resent in (rows, rows + rows, [row for row in rows for _ in range(3)]):
            self.assertEqual(self.settle(*resent, ignored={"changed-expectation": 3})["focus"][0]["execution"], "observed")
        numbers = [dict(id="old", target="old", match=value) for value in (1, True, 1.0, "1")]
        self.settle(*numbers, *numbers, ignored={"other-target": 4})

    def test_an_observation_is_kept_as_written(self):
        for observed in ("first\nsecond", " x\t", "日本語"):
            self.assertEqual(self.first(self.row(observed=observed, match=True, run="run 1 日本語")), "matched")

    def test_command_roundtrip(self):
        with TemporaryDirectory() as tmp:
            path, view, new, key = (Path(tmp) / name for name in ("results.json", "view.html", "new.html", "key"))
            bound = ["--input", TEMPLATE, "--target", TARGET, "--key", key]
            self.assertEqual(command(*bound, "--observations", path).returncode, 2)
            self.assertFalse(key.exists())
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
            for args in ([*bound, "--assign", "--observations", path], [*bound, "--assign", "--json"],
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
            args = ["--pack", "cms", "--input", broken, "--input", planned, "--target", TARGET, "--key", Path(tmp) / "key"]
            done = command(*args, "--assign")
            self.assertEqual(done.returncode, 2)
            self.assertEqual([line.split("  ")[0] for line in done.stderr.splitlines()], [str(broken)])
            tasks = json.loads(done.stdout)
            self.assertEqual({t["id"].split("/")[0] for t in tasks}, {"cms"})
            row = dict(tasks[0], run="r", state="observed", observed="ok", match=None, expect=None)
            path.write_text(json.dumps([row, row | dict(id="media/v1/focus-01")]), encoding="utf-8")
            done = command(*args, "--observations", path, "--json")
            report = json.loads(done.stdout)
            self.assertEqual((done.returncode, report["ignored"], list(report["errors"])),
                             (2, {"unknown-test": 1}, [str(broken)]))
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
                self.assertEqual(t["execution"], "pending")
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


if __name__ == "__main__":
    unittest.main()
