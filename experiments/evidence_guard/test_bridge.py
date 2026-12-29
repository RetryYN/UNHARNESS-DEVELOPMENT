"""Independent expected outcomes. Run directly with python -B."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import bridge
import trial
from bridge import EvidenceGuard, inspect_pair, machine_check, read_pair
from guard import git, transaction
from trial import prepare


# Location, field, replacement, and the single condition to remove in the mutation run.
BAD = [
    ("pull", "pr", 999, "target"),
    ("run", "at", "2020-01-01T00:00:00", "timestamps"),
    ("pull", "head", "old", "target"),
    ("pull", "base", "old", "target"),
    ("pull", "tree", "old", "target"),
    ("pull", "state", "interrupted", "completion"),
    ("pull", "suites", [], "coverage"),
    ("item", "state", "failed", "verdict"),
    ("item", "ci", "failed", "CI failure"),
    ("item", "local", "missing", "verdict"),
    ("item", "action", "not-run", "verdict"),
    ("run", "source", "other", "attempt"),
    ("run", "tree", "old", "run key"),
    ("run", "suite", "different.py", "run key"),
    ("run", "env", {}, "environment"),
    ("run", "clean", False, "exit"),
    ("run", "exit", 1, "exit"),
    ("run", "selected", [], "selection"),
    ("run", "events", [], "events"),
    ("run", "events", [["Projection.both_parents", "skip"]], "events"),
    ("run", "events", [["Projection.both_parents", "fail"]], "events"),
    ("run", "ended", "2000-01-01T00:00:00+00:00", "timestamps"),
    ("item", "saved", -1, "saved"),
]


class Trial(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.source = Path(tmp.name)
        cls.contract, cls.issued = prepare(cls.source)

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repo"
        shutil.copytree(self.source, self.root)
        self.requests = deepcopy(self.contract)
        self.site = EvidenceGuard(self.root, self.requests, self.issued)
        self.folder = self.root / "main"
        self.record = self.folder / "evidence.json"
        self.request = self.requests["main"]

    def invalid(self, case):
        layer, key, value, _ = case
        summary, runs = map(json.loads, read_pair(self.folder))
        pull = summary["pulls"][0]
        {"pull": pull, "item": pull["suites"][0], "run": runs["runs"][0]}[layer][key] = value
        with self.assertRaises((ValueError, KeyError, TypeError)):
            machine_check(self.request, (json.dumps(summary).encode(), json.dumps(runs).encode()))

    def test_before_issue(self):
        for case in BAD:
            with self.subTest(case=case):
                self.invalid(case)
        summary, runs = read_pair(self.folder)
        for bad in [b"{}", b"not json", b'{"runs":[],"runs":[]}', b'{"runs":[null]}',
                    json.dumps({"runs": json.loads(runs)["runs"] * 2}).encode()]:
            with self.assertRaises((ValueError, KeyError, TypeError)):
                machine_check(self.request, (summary, bad))

    def test_mixed_and_untimed(self):
        summary, evidence = map(json.loads, read_pair(self.folder))
        row, = evidence["runs"]
        item, = summary["pulls"][0]["suites"]
        pair = lambda: (json.dumps(summary).encode(), json.dumps(evidence).encode())
        evidence["runs"].append(dict(row, attempt="second", exit=1))
        with self.assertRaises(ValueError):
            inspect_pair(self.request, pair())
        evidence["runs"].pop()
        del row["seconds"]
        item["saved"] = None
        self.assertEqual(inspect_pair(self.request, pair()), (1, 0))

    def test_fresh_and_second_suite(self):
        summary, evidence = map(json.loads, read_pair(self.folder))
        pull, = summary["pulls"]
        item, = pull["suites"]
        row, = evidence["runs"]
        env, cases = self.request["suites"][row["suite"]]
        self.request["suites"]["next.py"] = [env, cases]
        pair = lambda: (json.dumps(summary).encode(), json.dumps(evidence).encode())
        with self.assertRaises(ValueError):
            inspect_pair(self.request, pair())
        pull["suites"].append(dict(item, suite="next.py", attempt="second", action="ran", saved=0))
        evidence["runs"].append(dict(row, suite="next.py", attempt="second"))
        self.assertEqual(inspect_pair(self.request, pair()), (1, row["seconds"]))

    def test_mutations(self):
        original = bridge.require
        for case in BAD:
            with self.subTest(case=case):
                def omit(ok, reason):
                    if reason != case[-1]:
                        original(ok, reason)
                with patch.object(bridge, "require", omit), self.assertRaises(AssertionError):
                    self.invalid(case)
        print("detected input mutations:", len(BAD))

    def test_reuse(self):
        count, seconds = 0, 0
        for op, req in self.requests.items():
            with patch("trial.collect", side_effect=AssertionError("unexpected rerun")):
                self.assertTrue(self.site.ready(op, req["actor"]))
                self.assertEqual(self.site.execute(op, req["actor"]), "received")
                self.assertEqual(self.site.execute(op, req["actor"]), "query")
            self.assertEqual(self.site.query(op), "received")
            receipt = git(self.root, "rev-parse", "refs/receipts/" + op)
            self.assertEqual(receipt, git(self.root, "rev-parse", "refs/heads/" + op))
            self.assertEqual(git(self.root, "rev-parse", receipt + "^{tree}"), req["tree"])
            used, saved = inspect_pair(req, read_pair(self.root / op))
            count += used
            seconds += saved
        self.assertEqual(count, 2)
        print(f"reused={count} saved={seconds:.4f}s reruns=0")

    def blocked(self):
        refs = lambda: git(self.root, "for-each-ref", "--format=%(refname) %(objectname)")
        before = refs()
        self.assertEqual(self.site.execute("main", "integrator"), "held")
        self.assertEqual(refs(), before)
        self.assertEqual(self.site.query("main"), "unsubmitted")

    def test_incomplete_is_local(self):
        self.assertTrue(self.site.ready("main", "integrator"))
        self.record.unlink()
        self.blocked()
        self.assertEqual(self.site.execute("other", "backup"), "received")

    def recovery(self, missing, expired):
        self.assertTrue(self.site.ready("main", "integrator"))
        expires = json.loads(self.issued["main"])["grant"]["expires"]
        observed = expires + 100 if expired else expires - 2
        original = self.record.read_bytes()
        with patch.object(self.site.host.ledger, "clock", return_value=observed) as clock:
            if missing == "late":
                clock.side_effect = [expires - 3, observed]
                self.late(self.record.unlink)
            else:
                if missing == "record":
                    self.record.unlink()
                else:
                    del self.requests["main"]
                self.blocked()
        self.record.write_bytes(original)
        self.requests["main"] = self.request
        with patch.object(self.site.host.ledger, "clock", return_value=expires - 1):
            if expired:
                self.blocked()
            else:
                self.assertEqual(self.site.execute("main", "integrator"), "received")
        with transaction(self.site.host.path) as db:
            self.assertEqual(db.execute("SELECT tick FROM observed").fetchone()[0],
                             max(observed, expires - 1))

    def test_record_expired(self):
        self.recovery("record", True)

    def test_request_expired(self):
        self.recovery("request", True)

    def test_late_expired(self):
        self.recovery("late", True)

    def test_record_restored(self):
        self.recovery("record", False)

    def test_request_restored(self):
        self.recovery("request", False)

    def test_late_restored(self):
        self.recovery("late", False)

    def test_non_object_documents_are_rejected(self):
        summary, evidence = read_pair(self.folder)
        for invalid in (b"[]", b"null", b"true", b"0", b'"text"'):
            for docs in ((invalid, evidence), (summary, invalid)):
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    inspect_pair(self.request, docs)

    def test_extremes_do_not_block_other_issue(self):
        summary, raw = read_pair(self.folder)
        evidence = json.loads(raw)
        evidence["runs"][0]["seconds"] = 10 ** 400
        for bad in [json.dumps(evidence).encode(), b"[" * 10000 + b"]" * 10000]:
            with self.subTest(length=len(bad)), self.assertRaises(ValueError):
                machine_check(self.request, (summary, bad))
        other = machine_check(self.requests["other"], read_pair(self.root / "other"))
        self.assertEqual(other["result"], "pass")

    def test_bad_issue_is_local(self):
        original = trial.collect

        def damaged(root, order, *args):
            request = original(root, order, *args)
            if order.operation == "main":
                (root / "main" / "evidence.json").write_bytes(b"[" * 10000 + b"]" * 10000)
            return request

        with TemporaryDirectory() as tmp, patch.object(trial, "collect", damaged):
            root = Path(tmp)
            requests, issued = prepare(root)
            guard = EvidenceGuard(root, requests, issued)
            self.assertEqual(guard.execute("main", "integrator"), "held")
            self.assertEqual(guard.query("main"), "unsubmitted")
            self.assertEqual(guard.execute("other", "backup"), "received")

    def test_attemptless(self):
        summary, raw = read_pair(self.folder)
        evidence = json.loads(raw)
        extra = dict(evidence["runs"][0])
        del extra["attempt"]
        evidence["runs"].append(extra)
        pair = lambda: (summary, json.dumps(evidence).encode())
        with self.assertRaises((ValueError, KeyError)):
            inspect_pair(self.request, pair())
        extra["suite"] = ""
        with self.assertRaises((ValueError, KeyError)):
            inspect_pair(self.request, pair())
        extra["suite"] = "unrelated.py"
        self.assertEqual(inspect_pair(self.request, pair()), inspect_pair(self.request, (summary, raw)))

    def test_case_list_and_seconds(self):
        summary, raw = read_pair(self.folder)
        evidence = json.loads(raw)
        row = evidence["runs"][0]
        for seconds in (-1, float("nan"), float("inf"), -float("inf")):
            row["seconds"] = seconds
            data = json.loads(summary)
            data["pulls"][0]["suites"][0]["saved"] = seconds
            with self.subTest(seconds=seconds), self.assertRaises(ValueError):
                inspect_pair(self.request, (json.dumps(data).encode(), json.dumps(evidence).encode()))
        row.pop("seconds")
        data["pulls"][0]["suites"][0]["saved"] = None
        row["selected"], row["events"] = [], []
        self.request["suites"][row["suite"]][1].clear()
        with self.assertRaises(ValueError):
            inspect_pair(self.request, (json.dumps(data).encode(), json.dumps(evidence).encode()))

    def test_issued_binding(self):
        with patch.dict(self.issued, {"main": self.issued["other"]}):
            self.blocked()

    def test_after_ready(self):
        self.assertTrue(self.site.ready("main", "integrator"))
        for path in [self.record, self.folder / "summary.json"]:
            raw = path.read_bytes()
            for data in [raw + b" ", b"unreadable"]:
                path.write_bytes(data)
                self.blocked()
            path.write_bytes(raw)
        with patch.object(Path, "read_bytes", side_effect=PermissionError):
            self.blocked()
        for key in ("tree", "head", "base", "actor", "generation", "suites"):
            with patch.dict(self.request, {key: "changed"}):
                self.blocked()
        with transaction(self.site.host.path) as db:
            db.execute("""UPDATE authority SET body=json_set(body,'$.grant.actor','other')
                          WHERE id='main'""")
        self.blocked()

    def test_refs(self):
        self.assertTrue(self.site.ready("main", "integrator"))
        for ref, old, new in [("heads", "base", "head"), ("topics", "head", "base")]:
            name = "refs/" + ref + "/main"
            git(self.root, "update-ref", name, self.request[new])
            self.blocked()
            git(self.root, "update-ref", name, self.request[old])

    def late(self, change):
        original = self.site.host.node

        def intervene(*args, **kwargs):
            self.assertTrue(original(*args, **kwargs))
            change()
            return True

        with patch.object(self.site.host, "node", side_effect=intervene) as check:
            self.blocked()
            check.assert_called_once()

    def edit(self):
        self.record.write_bytes(self.record.read_bytes() + b" ")

    def test_late_bytes(self):
        self.late(self.edit)

    def test_late_env(self):
        self.late(lambda: self.request["suites"]["projection.py"][0].update(os="changed"))

    def test_late_suite(self):
        self.late(lambda: self.request["suites"].clear())

    def test_late_generation(self):
        def replace():
            desk = self.site.host.desk
            self.assertEqual(desk.stop("main", 1), 1)
            expires = json.loads(self.issued["main"])["grant"]["expires"]
            self.assertEqual(desk.reserve("next", "main", "successor", self.request["head"],
                                          expires, 1), ("reserved_once", 2))
        self.late(replace)

    def revoke(self, field):
        def change():
            with transaction(self.site.host.path) as db:
                db.execute("UPDATE authority SET body=json_set(body,?,json('true')) WHERE id='main'",
                           ("$." + field + ".revoked",))
        self.late(change)

    def test_late_grant(self):
        self.revoke("grant")

    def test_late_review(self):
        self.revoke("review")

    def test_mutant_without_binding(self):
        self.edit()
        original = bridge.require
        with patch.object(bridge, "require", lambda ok, reason: original(ok or reason == "digest", reason)):
            with self.assertRaises(AssertionError):
                self.blocked()
        self.assertEqual(self.site.query("main"), "received")

    def test_mutant_without_final_read(self):
        original = self.site._snapshot
        first = None

        def frozen(db, plan):
            nonlocal first
            if first is None:
                first = original(db, plan)
            return first

        with patch.object(self.site, "_snapshot", frozen), self.assertRaises(AssertionError):
            self.late(self.edit)
        self.assertEqual(self.site.query("main"), "received")


if __name__ == "__main__":
    unittest.main()
