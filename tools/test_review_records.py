# All pull request identifiers and revisions in this exercise are synthetic.
"""Real version pairs, synthetic provenance, clocks and event IDs. No live approvals."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import review_records
from review_records import append, evidence, export_all

BASE = "2d13b2aeb201cda0f2b2555ad638bbd25935d3ce"
V67 = BASE, "88b599e688f366d5acf8f3fbce1b97ab0d7b443c", "3c738246c8a724d340c7f886be4923374fc7e837"
B83 = "a6444f852ce273efe943ce2d01406b76c490e293"
OLD83 = B83, "aca8e96aa3d845b76990af207b71c46383d2e313", "4362c5c874795e7fd232cb90d95522dd0dd9cf42"
V83 = B83, "15e9ea374842aa96951ebaf7f7e723006f8cc490", "4970a9b9b1c5f59b95b28e79ff4adba14e4dd0f4"
OLD86 = BASE, "54a430bfc20062be71043e5f87385403f29d3512", "bc08d37f535c55f7f03dc16665670bed933af878"
V86 = BASE, "81d67850c98c25d288a4cb9b3c3dbb0aaa722d6d", "faa76c5fd27882bf103fecab675cbff58521ccdd"


def decision(n=1, pr=86, version=V86, **changes):
    base, head, tree = version
    return dict(pr=pr, base=base, head=head, tree=tree, family="Claude", id=str(n),
                at=f"2020-01-01T00:00:{n:02}Z", result="pass", kind="external",
                independent=True, verified=True, source=f"fixture/{n}") | changes


class Records(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def add(self, *rows):
        for row in rows:
            append(self.root, row["pr"], row)

    def check(self, expected, pr=86, version=V86, writers=("Codex",)):
        data = evidence(self.root, pr, *version, writers)
        self.assertEqual(any(r.get("verified") and r["result"] == "pass" for r in data["verdicts"]), expected)
        return data["verdicts"]

    def test_86_new_tree_needs_fresh_approval(self):
        self.add(decision(version=OLD86))
        self.check(True, version=OLD86)
        self.check(False)
        self.add(decision(2))
        self.check(True)

    def test_83_both_returns_survive(self):
        for n, version in enumerate((OLD83, V83), 1):
            self.add(decision(n, 83, version, family="Codex", result="reject"))
        rows = self.check(False, 83, V83, ("Claude",))
        self.assertEqual([r["head"] for r in rows], [OLD83[1], V83[1]])

    def test_resolution_is_bound_to_active_writer_and_exact_revision(self):
        original = decision(version=OLD86, result="reject")
        note = decision(2, family="Claude Code", result="resolved", independent=False, resolves=["1"])
        self.add(note, original, note)  # Arrival order and redelivery do not change the result.
        authors = ["Codex", "Claude"]
        rows = self.check(False, writers=authors)
        self.assertEqual([(r["result"], r["verified"]) for r in rows], [("resolved", True), ("reject", True)])
        for writers in ([], ["Codex"], ["Claude", "unknown"]):
            self.assertFalse(self.check(False, writers=writers)[0]["verified"])
        for i in range(3):
            other = V86[:i] + ("a" * 40,) + V86[i + 1:]
            self.assertFalse(self.check(False, version=other, writers=authors)[0]["verified"])
        self.add(decision(3, result="withdrawn", withdraws="2"))
        self.assertFalse(self.check(False, writers=authors)[0]["verified"])

    def test_resolution_cannot_approve_removals_or_name_invalid_objections(self):
        for pr, changes in enumerate((dict(resolves=[]), dict(resolves=["2"]), dict(resolves=["1", "missing"]),
                                      dict(resolves="1"), dict(resolves=["1", "1"]), dict(independent=True),
                                      dict(kind="check"), dict(removals=["test_a"]), dict(result="pass")), 1):
            with self.subTest(changes=changes):
                self.add(decision(1, pr, version=OLD86, result="reject"),
                         decision(2, pr, result="resolved", independent=False, resolves=["1"]) | changes)
                self.assertEqual(self.check(False, pr, writers=["Claude"]), [{"pr": pr}])

    def test_67_green_ci_then_return_arrives_before_approval(self):
        self.add(decision(3, 67, V67, family="AG", result="reject"),
                 decision(1, 67, V67, family="AG"), decision(2, 67, V67, kind="check"))
        self.assertEqual(len(self.check(False, 67, V67)), 2)

    def test_each_version_component(self):
        self.add(decision(kind="github"))
        self.check(True)
        for i in range(3):
            self.check(False, version=V86[:i] + ("a" * 40,) + V86[i+1:])

    def test_writers(self):
        self.add(decision())
        self.check(False, writers=(" CLAUDE ",))
        self.check(False, writers=())

    def test_family_aliases(self):
        self.add(decision())
        for name in ("Claude Code", "Anthropic Claude", "unlisted"):
            with self.subTest(name=name):
                self.check(False, writers=("Codex", name))

    def test_ag_alias(self):
        self.add(decision(family="AG"))
        self.check(False, writers=("Antigravity",))
        self.check(True)

    def test_alias_across_decisions(self):
        self.add(decision(result="reject"), decision(2, family="Claude Code"))
        rows = self.check(True)
        self.assertEqual(rows[0]["family"], rows[1]["family"])

    def test_unknown_reviewer(self):
        self.add(decision(family="unlisted"))
        self.check(False)
        self.add(decision(2, family="unlisted", result="reject"))
        self.assertEqual(self.check(False)[1]["result"], "reject")

    def test_independence(self):
        self.add(decision(independent=False))
        self.check(False)

    def test_timezone_required(self):
        self.add(decision(at="2020-01-01T00:00:01"))
        self.assertEqual(self.check(False), [{"pr": 86}])

    def test_reject_verification_preserved(self):
        self.add(decision(result="reject"), decision(2, result="reject", verified=False))
        self.assertEqual([r["verified"] for r in self.check(False)], [True, False])

    def test_checks_and_untrusted_sources(self):
        self.add(decision(kind="check"))
        self.check(False)
        self.add(decision(3, verified=False))
        self.check(False)
        self.add(decision(4, source=" "))
        self.assertEqual(self.check(False), [{"pr": 86}])

    def test_reverse_withdrawal_and_replay(self):
        self.add(decision(2, result="withdrawn", withdraws="1"))
        self.check(False)
        self.add(decision(), decision())
        self.assertEqual(len(self.check(False)), 2)
        self.add(decision(3))
        self.check(True)

    def test_invalid_withdrawal_holds_pr(self):
        for pr, change in enumerate(({"tree": "a" * 40}, {"family": "AG"}, {"kind": "github"},
                                     {"at": decision()["at"]}, {"verified": False}), 1):
            with self.subTest(change=change):
                self.add(decision(pr=pr), decision(2, pr, result="withdrawn", withdraws="1", **change))
                self.assertEqual(self.check(False, pr), [{"pr": pr}])

    def test_old_withdrawal_does_not_cancel_new_approval(self):
        self.add(decision(version=OLD86), decision(2),
                 decision(3, version=OLD86, result="withdrawn", withdraws="1"))
        self.check(True)

    def test_conflict(self):
        self.add(decision(result="reject"), decision())
        self.assertEqual(self.check(False), [{"pr": 86}])

    def test_concurrent_append(self):
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda n: append(self.root, 86, decision(n)), [1, 2, 1, 3]))
        self.assertEqual(sum(results), 3)
        self.assertEqual(len(self.check(True)), 3)

    def test_torn_line_is_local(self):
        self.add(decision(), decision(1, 67, V67))
        with (self.root / "86.jsonl").open("ab") as f:
            f.write(b'{"pr":')
        self.assertEqual(self.check(False), [{"pr": 86}])
        with self.assertRaises(ValueError):
            self.add(decision(2))
        self.check(True, 67, V67)

    def report(self, *rows):
        return {"pulls": [dict(pr=pr, base=v[0], head=v[1], tree=v[2]) for pr, v in rows]}

    def test_all_pull_requests_from_one_report(self):
        self.add(decision(), decision(pr=67, version=V67), decision(pr=83, version=V83))
        data = export_all(self.root, self.report((86, V86), (67, V67), (83, V83)),
                          {"86": ["Codex"], "67": ["Claude"], "83": "Codex"})
        self.assertEqual({r["pr"]: r["verified"] for r in data["verdicts"]}, {86: True, 67: False, 83: False})
        self.assertEqual({n: w["complete"] for n, w in data["writers"].items()},
                         {"86": True, "67": True, "83": False})
        self.assertFalse(export_all(self.root, self.report((86, V86)), {})["writers"]["86"]["complete"])

    def test_conflicted_and_broken_pull_requests_stay_local(self):
        self.add(decision(), decision(2, result="reject"), decision(pr=67, version=V67))
        (self.root / "83.jsonl").write_bytes(b"broken")
        data = export_all(self.root, self.report((86, V86[:2] + (None,)), (67, V67), (83, V83)),
                          dict.fromkeys(("86", "67", "83"), ["Codex"]))
        self.assertEqual([(r["pr"], r.get("result"), r.get("verified")) for r in data["verdicts"]],
                         [(86, "pass", False), (86, "reject", True), (67, "pass", True), (83, None, None)])

    def test_export_report_command(self):
        self.add(decision())
        report, writers = self.root / "report.json", self.root / "writers.json"
        report.write_text(json.dumps(self.report((86, V86))), "utf-8-sig")
        writers.write_text('{"86": ["Codex"]}', "utf8")
        run = [sys.executable, "-B", review_records.__file__, str(self.root)]
        command = ["export-report", str(report), "--writers", str(writers)]
        done = subprocess.run([*run, "all", *command], capture_output=True, check=True)
        self.assertEqual(json.loads(done.stdout), evidence(self.root, 86, *V86, ["Codex"]))
        for wrong in (["86", *command], ["all", "export", *V86]):
            self.assertEqual(subprocess.run([*run, *wrong], capture_output=True).returncode, 2)
        writers.write_text('{"86": ["Codex"], "86": []}', "utf8")
        self.assertNotEqual(subprocess.run([*run, "all", *command], capture_output=True).returncode, 0)

    def declare(self, n=50, families=("Codex",), head=V86[1], **changes):
        row = dict(pr=86, id=f"w{n}", kind="writers", head=head, families=families, complete=True,
                   verified=True, at=f"2020-01-01T00:00:{n:02}Z", source=f"fixture/w{n}") | changes
        self.add(row)

    def authors(self, expected, writers=None):
        named = () if writers is None else (writers,)
        data = evidence(self.root, 86, *V86, *named)
        self.assertEqual(data["writers"]["86"]["complete"], expected)
        if named:
            self.check(expected, writers=writers)
        else:
            self.assertEqual(any(r.get("verified") for r in data["verdicts"]), expected)
        return data["writers"]["86"]["families"]

    def test_recorded_writers_replace_the_hand_written_list(self):
        self.add(decision())
        self.declare()
        self.declare(51, ["OpenAI Codex"])
        self.assertEqual(self.authors(True), ["codex"])
        self.authors(True, ["codex"])
        data = export_all(self.root, self.report((86, V86)), {})
        self.assertTrue(data["writers"]["86"]["complete"])

    def test_unsettled_writers_hold(self):
        cases = {"old head": [dict(head=OLD86[1])], "unverified": [dict(verified=False)],
                 "incomplete": [dict(complete=False)], "unknown": [dict(families=["unlisted"])],
                 "empty": [dict(families=[])], "disagree": [{}, dict(families=["AG"])]}
        for name, rows in cases.items():
            with self.subTest(name), TemporaryDirectory() as folder:
                self.root = Path(folder)
                self.add(decision())
                for n, row in enumerate(rows, 50):
                    self.declare(n, **row)
                self.authors(False)
                self.authors(False, ["Codex"])  # The command line cannot override the journal.

    def test_command_line_disagreement_holds(self):
        self.add(decision())
        self.declare()
        self.assertEqual(self.authors(False, ["Antigravity"]), ["antigravity", "codex"])

    def test_withdrawn_writers_hold_until_declared_again(self):
        self.add(decision())
        self.declare(52)
        self.declare(50)
        self.declare(53, withdraws="w52")
        self.authors(False)  # The earlier duplicate does not stand in.
        self.declare(54, ["Codex", "AG"])
        self.assertEqual(self.authors(True), ["antigravity", "codex"])

    def test_another_pull_requests_writers_stay_its_own(self):
        self.add(decision(), decision(2, pr=83, version=V83))
        self.declare()
        data = export_all(self.root, self.report((86, V86), (83, V83)), {})
        self.assertEqual(data["writers"], {"86": {"families": ["codex"], "complete": True},
                                           "83": {"families": [], "complete": False}})

    def test_invalid_writers_rows_hold_the_pull_request(self):
        for changes in (dict(withdraws="missing"), dict(head="abc"), dict(complete="yes"),
                        dict(families="Codex"), dict(id="1")):
            with self.subTest(changes), TemporaryDirectory() as folder:
                self.root = Path(folder)
                self.add(decision())
                self.declare(**changes)
                self.assertEqual(self.check(False), [{"pr": 86}])

    def test_an_unusable_list_holds_only_its_pull_request(self):
        self.add(decision(), decision(2, pr=83, version=V83))
        self.declare()
        report = self.report((86, V86), (83, V83))
        for bad in ("Claude", {"families": ["Codex", "Claude"], "complete": True}, None, 123, True, [],
                    [123], [None], [""], ["   "], [True], [{"a": 1}], ["Codex", ""]):
            with self.subTest(bad=bad):
                data = export_all(self.root, report, {"86": bad, "83": ["Codex"]})
                self.assertEqual({n: row["complete"] for n, row in data["writers"].items()},
                                 {"86": False, "83": True})
                self.assertEqual({r["pr"]: r["verified"] for r in data["verdicts"]}, {86: False, 83: True})
        for empty in ([""], ["  "], []):
            with self.subTest(command_line=empty):
                self.authors(False, empty)

    def test_unusable_tables_and_reports_are_refused_with_a_reason(self):
        good = self.report((86, V86))
        row, = good["pulls"]
        for writers in (["Codex"], None, "Codex", {"#86": ["Claude"]}, {"086": ["Claude"]}, {86: ["Claude"]}):
            with self.subTest(writers=writers), self.assertRaisesRegex(ValueError, "writers"):
                export_all(self.root, good, writers)
        for report in ([], {}, dict(pulls=None), dict(pulls={"86": row}), dict(pulls=["x"]),
                       dict(pulls=[row, row]), *(dict(pulls=[row | {"pr": n}]) for n in (None, "86", True, 0))):
            with self.subTest(report=report), self.assertRaisesRegex(ValueError, "report"):
                export_all(self.root, report, {})

    def test_a_broken_version_in_the_report_holds_only_its_pull_request(self):
        self.add(decision(), decision(2, pr=83, version=V83))
        self.declare()
        row, other = self.report((86, V86), (83, V83))["pulls"]
        missing = [{k: v for k, v in row.items() if k != key} for key in ("base", "head", "tree")]
        wrong = [row | {key: value} for key in ("base", "head", "tree") for value in ("abc", 1, "")]
        for bad in missing + wrong + [row | {"base": None}, row | {"head": None}]:
            with self.subTest(bad=bad):
                data = export_all(self.root, dict(pulls=[bad, other]), {"83": ["Codex"]})
                self.assertFalse(data["writers"]["86"]["complete"])
                self.assertEqual(data["verdicts"][0], {"pr": 86})
                self.assertTrue(data["verdicts"][1]["verified"])

    def test_no_record_passes_a_pull_request_without_a_tree(self):
        zeros = V86[:2] + ("0" * 40,)
        self.add(decision(version=zeros), decision(2, version=zeros, result="reject"))
        self.declare()
        data = export_all(self.root, self.report((86, V86[:2] + (None,))), {})
        self.assertEqual({r["result"]: r["verified"] for r in data["verdicts"]}, {"pass": False, "reject": True})

    def test_a_withdrawal_needs_no_families(self):
        self.add(decision())
        self.declare(50)
        self.add(dict(pr=86, id="w9", kind="writers", head=V86[1], verified=True, withdraws="w50",
                      at="2020-01-01T00:00:51Z", source="fixture/w9"))
        self.authors(False)


if __name__ == "__main__":
    unittest.main()
