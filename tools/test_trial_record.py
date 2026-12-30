"""Synthetic source records. All identifiers are invented."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import supervisor_metrics as metrics
import trial_record as record

BASE = 1_800_000_000


def iso(second):
    return datetime.fromtimestamp(BASE + second, timezone.utc).isoformat().replace("+00:00", "Z")


def job(key, name, head, start, end, conclusion="success", tree=None):
    return dict(name=name, head=head, tree=tree or head, started=iso(start), completed=iso(end),
                conclusion=conclusion, job=f"{key}-{name}-{head[:2]}-{start}")


def author(key, worker, start, end, purpose="start"):
    return dict(role="author", purpose=purpose, worker=worker, thread=f"private-thread-{key}",
                run=f"{key}-run-{start}", requested=iso(start - 1), started=iso(start),
                completed=iso(end), status="completed", observed=iso(start + 1))


def example(mode="live"):
    plan = dict(mode=mode, fixed_ms=BASE * 1000, config="host-1", changes=[])
    sources = dict(config="host-1", mode=mode, through=iso(100), changes={})
    for key, offset, letter in (("A", 0, "a"), ("B", 8, "b"), ("C", 60, "c")):
        item = dict(id=key, request=key + "-v1", target="base-" + key, recipient="owner")
        plan["changes"].append(item)
        head, at = letter * 40, lambda second: offset + second
        sources["changes"][key] = dict(
            request=item["request"], target=item["target"], sources_complete=True,
            booking=dict(at=iso(at(1)), ref=key + "-book", worker="private-worker-" + key),
            runs=[author(key, "private-worker-" + key, at(2), at(10))],
            inputs=[dict(at=iso(at(2)), ref=key + "-input", origin="assignment", body="secret text")],
            checks=[job(key, "design", head, at(10), at(12)), job(key, "regression", head, at(10), at(13))],
            reviews=[dict(ref=key + "-review", at=iso(at(15)), requested=iso(at(13)), head=head, tree=head,
                          result="pass", family="other", independent=True, expires=iso(at(40)))],
            merge=dict(at=iso(at(17)), head=head, tree=head, ref=key + "-merge"),
            main_checks=[job(key + "-main", n, "d" * 39 + letter, at(18), at(20), tree=head)
                         for n in ("design", "regression")],
            receipt=dict(at=iso(at(24)), ref=key + "-receipt", head=head, tree=head, recipient="owner"))
    return plan, sources


def repaired():
    """A fails CI, is repaired, checked again and independently reviewed again."""
    plan, sources = example()
    a = sources["changes"]["A"]
    old, new = "a" * 40, "e" * 40
    a["runs"] = [author("A", "private-worker-A", 2, 4), author("A", "private-worker-A", 7, 10, "repair")]
    a["checks"] = [job("A", "design", old, 4, 5, "failure"), job("A", "regression", old, 4, 6)]
    a["checks"] += [job("A", n, new, 10, 12) for n in ("design", "regression")]
    for row in (a["reviews"][0], a["merge"], a["receipt"]):
        row.update(head=new, tree=new)
    for row in a["main_checks"]:
        row["tree"] = new
    return plan, sources


class TrialRecord(unittest.TestCase):
    def score(self, plan, sources):
        observed = record.build(plan, sources)
        return observed, metrics.measure(plan, observed)

    def held(self, code, edit, keys="A", factory=example):
        plan, sources = factory()
        edit(sources["changes"])
        observed, report = self.score(plan, sources)
        for key, row in observed["changes"].items():
            with self.subTest(code=code, change=key):
                self.assertEqual(code in row["reasons"], key in keys, row["reasons"])
                self.assertEqual(row["complete"], key not in keys)
                if key in keys:
                    self.assertNotIn(report["changes"][key]["state"], ("autonomous", "assisted"))
                else:
                    self.assertEqual(report["changes"][key]["state"], "autonomous")
        return observed, report

    def test_three_normal_changes_are_confirmed(self):
        plan, sources = example()
        before = deepcopy(sources)
        observed, report = self.score(plan, sources)
        self.assertTrue(report["live_confirmed"], report)
        self.assertEqual(sources, before)
        self.assertEqual(report["capacity"]["unknown_ms"], 0)
        self.assertEqual(report["changes"]["A"]["receipt_ms"], 4000)
        done = observed["changes"]["A"]["events"][-2]
        self.assertEqual((done["at"], done["merged_ms"]), ((BASE + 20) * 1000, (BASE + 17) * 1000))
        for private in ("private-", "secret", "A-run", "A-input"):
            self.assertNotIn(private, json.dumps(observed))

    def test_late_observation_and_offsets_do_not_hold(self):
        plan, sources = example()
        row = sources["changes"]["A"]["runs"][0]
        row.update(observed=iso(62), started="2027-01-15T17:00:02.000+09:00")
        observed, report = self.score(plan, sources)
        self.assertTrue(report["live_confirmed"], report)
        start = next(e for e in observed["changes"]["A"]["events"] if e["kind"] == "started")
        self.assertEqual((start["at"], start["observed_ms"]), ((BASE + 2) * 1000, (BASE + 62) * 1000))

    def test_start_records_and_clock(self):
        def run(**values):
            return lambda rows: rows["A"]["runs"][0].update(values)

        self.held("missing-start-record", lambda rows: rows["A"].update(runs=[]))
        self.held("missing-start-record", run(started=None))
        # A failed launch stays visible even when a later launch succeeds.
        self.held("missing-start-record", lambda rows: rows["A"]["runs"].append(
            author("A", "private-worker-A", 3, 4) | dict(started=None, status="failed")))
        for values in (dict(completed=iso(1.5)), dict(requested=iso(3)), dict(observed=iso(1))):
            self.held("reversed-time", run(**values))
        self.held("invalid-time", run(started="2027-01-15T08:00:02"))
        self.held("invalid-time", run(started="soon"))
        self.held("invalid-clock", run(completed=iso(101)))
        self.held("reversed-time", lambda rows: rows["A"]["checks"][0].update(started=iso(14)))
        self.held("reversed-time", lambda rows: rows["A"]["reviews"][0].update(requested=iso(16)))

    def test_identity_mismatch_and_mixed_records(self):
        self.held("request-mismatch", lambda rows: rows["A"].update(request="B-v1"))
        self.held("target-mismatch", lambda rows: rows["A"].update(target="base-B"))
        self.held("request-mismatch", lambda rows: rows["A"]["reviews"][0].update(request="B-v1"))
        self.held("worker-mismatch", lambda rows: rows["A"]["runs"][0].update(worker="private-worker-B"))
        self.held("worker-mismatch", lambda rows: rows["A"]["runs"].append(
            author("A", "private-worker-A", 11, 12) | dict(role="reviewer")))
        self.held("recipient-mismatch", lambda rows: rows["A"]["receipt"].update(recipient="other"))
        self.held("duplicate-run", lambda rows: rows["B"]["runs"][0].update(run="A-run-2"), "AB")
        plan, sources = example()
        sources["config"] = "host-2"
        self.assertTrue(all("config-mismatch" in row["reasons"]
                            for row in record.build(plan, sources)["changes"].values()))

    def test_reused_references(self):
        for kind, edit in (
            ("input", lambda rows: rows["B"]["inputs"][0].update(ref="A-input")),
            ("review", lambda rows: rows["B"]["reviews"][0].update(ref="A-review")),
            ("job", lambda rows: rows["B"]["checks"][0].update(job=rows["A"]["checks"][0]["job"])),
        ):
            self.held("duplicate-" + kind, edit, "AB")
        self.held("duplicate-input", lambda rows: rows["A"]["inputs"].append(rows["A"]["inputs"][0]))

    def test_human_and_unknown_inputs(self):
        def add(origin):
            return lambda rows: rows["A"]["inputs"].append(dict(at=iso(5), ref="extra", origin=origin))

        plan, sources = example()
        add("human")(sources["changes"])
        observed, report = self.score(plan, sources)
        self.assertEqual(report["changes"]["A"]["state"], "assisted")
        self.assertEqual(report["autonomous"], 2)
        for origin in ("unknown", "webhook", None):
            self.held("unknown-input", add(origin))
        self.held("invalid-record", lambda rows: rows["A"].pop("inputs"))

    def test_failure_repair_and_fresh_review(self):
        plan, sources = repaired()
        observed, report = self.score(plan, sources)
        self.assertTrue(report["live_confirmed"], report)
        self.assertEqual(report["changes"]["A"]["repair_ms"], [2000])
        # A second repair run without a new failure continues the same repair.
        sources["changes"]["A"]["runs"].append(author("A", "private-worker-A", 11, 12, "repair"))
        self.assertTrue(self.score(plan, sources)[1]["live_confirmed"])

        stale = dict(head="a" * 40, tree="a" * 40)
        for requested, at, state in ((13, 15, "premature-completion"), (5, 15, "premature-completion")):
            plan, sources = repaired()
            sources["changes"]["A"]["reviews"][0].update(stale, requested=iso(requested), at=iso(at))
            self.assertEqual(self.score(plan, sources)[1]["changes"]["A"]["state"], state)
        # A late verdict on the earlier attempt does not replace the current approval.
        plan, sources = repaired()
        reviews = sources["changes"]["A"]["reviews"]
        reviews.append(reviews[0] | stale | dict(ref="late", requested=iso(5), at=iso(16)))
        self.assertTrue(self.score(plan, sources)[1]["live_confirmed"])

    def test_review_rejection_withdrawal_and_dependence(self):
        for result, state in (("reject", "repair"), ("withdrawn", "premature-completion")):
            plan, sources = example()
            reviews = sources["changes"]["A"]["reviews"]
            reviews.append(reviews[0] | dict(ref="second", result=result, at=iso(16)))
            report = self.score(plan, sources)[1]
            self.assertNotIn(report["changes"]["A"]["state"], ("autonomous", "assisted"), state)
        plan, sources = example()
        sources["changes"]["A"]["reviews"][0]["independent"] = "yes"
        self.assertEqual(self.score(plan, sources)[1]["changes"]["A"]["state"], "self-review")

    def test_checks_need_both_jobs_on_one_version(self):
        plan, sources = example()
        del sources["changes"]["A"]["checks"][1]
        observed, report = self.score(plan, sources)
        self.assertNotIn("checked", [e["kind"] for e in observed["changes"]["A"]["events"]])
        self.assertEqual(report["autonomous"], 2)
        self.held("version-mismatch", lambda rows: rows["A"]["checks"][1].update(tree="f" * 40))
        self.held("unknown-check", lambda rows: rows["A"]["checks"].append(
            job("A", "lint", "a" * 40, 10, 11)))

    def test_one_missing_record_keeps_the_other_two(self):
        observed, report = self.held("sources-incomplete",
                                     lambda rows: rows["B"].update(sources_complete=False), "B")
        self.assertEqual((report["autonomous"], report["consecutive"]), (2, False))
        self.held("missing-record", lambda rows: rows.pop("B"), "B")
        self.held("invalid-record", lambda rows: rows["B"].pop("booking"), "B")

    def test_main_checks_are_required_for_completion(self):
        for edit in (lambda rows: rows["A"].update(main_checks=[]),
                     lambda rows: rows["A"]["main_checks"].pop()):
            observed, _ = self.held("missing-main-checks", edit)
            self.assertNotIn("completed", [e["kind"] for e in observed["changes"]["A"]["events"]])
        self.held("main-check-mismatch", lambda rows: rows["A"]["main_checks"][0].update(tree="f" * 40))
        self.held("main-check-mismatch", lambda rows: rows["A"]["main_checks"][0].update(started=iso(16)))
        plan, sources = example()
        sources["changes"]["A"]["main_checks"][0]["conclusion"] = "failure"
        del sources["changes"]["A"]["receipt"]
        self.assertEqual(self.score(plan, sources)[1]["changes"]["A"]["state"], "repair")

    def test_windows_split_overlaps_without_filling(self):
        plan, sources = example()
        sources["changes"]["A"]["runs"][0]["completed"] = iso(14)  # Overlaps B from 10.
        observed, _ = self.score(plan, sources)
        rows = observed["windows"]
        self.assertEqual([r["end"] for r in rows[:-1]], [r["begin"] for r in rows[1:]])
        self.assertIn(["A", "B"], [r["running"] for r in rows])
        sources["changes"]["A"]["sources_complete"] = False
        for row in record.build(plan, sources)["windows"]:
            self.assertEqual("A" in row["eligible"], "A" in row["running"])
        # One worker takes one change at a time in the matching.
        plan, sources = example()
        for key in "AB":
            sources["changes"][key]["booking"]["worker"] = "shared"
            sources["changes"][key]["runs"][0]["worker"] = "shared"
        observed, report = self.score(plan, sources)
        for row in observed["windows"]:
            self.assertEqual(len(row["eligible"]), len(set(row["eligible"].values())))

    def test_events_are_ordered_and_output_is_deterministic(self):
        plan, sources = repaired()
        first = record.build(plan, sources)
        for row in sources["changes"].values():
            for name in ("runs", "inputs", "checks", "reviews", "main_checks"):
                row[name].reverse()
        self.assertEqual(first, record.build(plan, sources))
        for row in first["changes"].values():
            keys = [(e["at"], record.ORDER.index(e["kind"])) for e in row["events"]]
            self.assertEqual(keys, sorted(keys))
        plan, sources = example()
        a = sources["changes"]["A"]
        a["booking"]["at"] = iso(2)
        a["inputs"].append(dict(at=iso(2), ref="same-time", origin="human"))
        a["reviews"][0].update(requested=iso(13), at=iso(13))
        kinds = [e["kind"] for e in record.build(plan, sources)["changes"]["A"]["events"]]
        self.assertEqual(kinds[:5], ["reserved", "started", "intervention", "checked", "reviewed"])

    def test_command_line(self):
        plan, sources = example()
        tool = Path(__file__).with_name("trial_record.py")
        with TemporaryDirectory() as folder:
            paths = [Path(folder, "plan.json"), Path(folder, "sources.json")]
            for path, value in zip(paths, (plan, sources)):
                path.write_text(json.dumps(value), encoding="utf-8")
            command = [sys.executable, "-B", str(tool), *map(str, paths)]
            out = subprocess.run(command, capture_output=True, check=True, text=True).stdout
            self.assertTrue(metrics.measure(plan, json.loads(out))["live_confirmed"])
            for broken in ('{"changes": []}', "not json", json.dumps(sources | dict(through="now"))):
                paths[1].write_text(broken, encoding="utf-8")
                self.assertEqual(subprocess.run(command, capture_output=True).returncode, 2)


if __name__ == "__main__":
    unittest.main()
