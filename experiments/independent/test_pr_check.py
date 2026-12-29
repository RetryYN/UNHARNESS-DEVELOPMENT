"""Missing checks, stale decisions and conflicts, on synthetic pull requests."""
from functools import lru_cache
from itertools import permutations, product
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest import mock

import ci_coverage as ci
import pr_check as check
import pr_record as recorder

sys.path.append(str(Path(__file__).parents[2] / "tools"))
import review_records  # noqa: E402

CORE = """import unittest
import core


class Core(unittest.TestCase):
    def test_one(self):
        self.assertEqual(core.value(), 1)

    def test_two(self):
        self.assertTrue(core.value())
"""
FILES = {
    "tools/check_vmodel_docs.py": "print('ok')\n",
    "tools/a.py": "A = 1\n",
    "tools/test_a.py": "import unittest\nimport a\n\n\nclass A(unittest.TestCase):\n    def test_a(self):\n"
                       "        self.assertEqual(a.A, 1)\n",
    "app/core.py": "def value():\n    return 1\n",
    "app/test_core.py": CORE,
    "app/other.py": "OTHER = 1\n",
    "app/README.md": "# App\n\n## Notes\n\nbase\n",
    "data/unknown.bin": "x\n",
}
WORKFLOW = Path(__file__).parent / "fixtures" / "design_workflow.yml"
SUITE = "app/test_core.py"
IDS = ["Core.test_one", "Core.test_two"]


def named(ids, suite=SUITE):
    """How a decision names the tests whose removal it accepts."""
    return [f"{suite}::{i}" for i in ids]


class Scratch:
    """A throwaway repository that holds the synthetic workflow. It needs no history of this repository."""

    def start(self, root):
        self.root = root
        self.git("init", "-q", "-b", "main")
        for key, value in {"user.name": "t", "user.email": "", "core.autocrlf": "false",
                           "commit.gpgsign": "false"}.items():
            self.git("config", key, value)
        target = self.root / check.WORKFLOW
        target.parent.mkdir(parents=True)
        target.write_bytes(WORKFLOW.read_bytes().replace(b"\r\n", b"\n"))

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True, stderr=subprocess.DEVNULL).strip()

    def commit(self, files):
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode())
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x")
        return self.git("rev-parse", "HEAD")

    def branch(self, start, files):
        self.git("checkout", "-q", "--detach", start)
        return self.commit(files)


class Synthetic(Scratch, unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.start(Path(folder.name))
        self.base = self.commit(FILES)
        self.one = self.branch(self.base, {"app/core.py": "def value():\n    return 2 - 1\n"})
        self.repo = check.Repo(self.root)
        self.addCleanup(self.repo.__exit__)

    def pull(self, number=1, head=None, **extra):
        return {"number": number, "state": "OPEN", "draft": False, "head": head or self.one, "body": "",
                "checks": [], "reviews": {"reviews": [], "open_threads": 0}} | extra

    def run_row(self, head=None, suite=SUITE, ids=IDS, **extra):
        head = head or self.one
        return {"suite": suite, "commit": head, "tree": self.git("rev-parse", head + "^{tree}"), "attempt": "1",
                "env": {"os": "Windows", "runtime": "Python 3"}, "clean": True, "exit": 0,
                "selected": list(ids), "events": [[i, "pass"] for i in ids]} | extra

    def verdict(self, head=None, **extra):
        return {"pr": 1, "family": "gemini", "head": head or self.one, "base": self.base, "result": "pass",
                "source": "T3", "verified": True} | extra

    def snapshot(self, **extra):
        return {"base": self.base, "pulls": [self.pull()], "runs": [self.run_row()], "verdicts": [self.verdict()],
                "writers": {"1": {"families": ["openai"], "complete": True}},
                "families": ["openai", "anthropic", "gemini"]} | extra

    def hosted(self, head, base=None):
        return {"run": 1, "attempt": 1, "head": head, "merged_into": base or self.base, "env": {"os": "Linux"},
                "steps": {"tools": {"conclusion": "success", "tests": 1}}}

    def timed(self, rows):
        """State that the records were made in this order, each run ending before the next one began."""
        times = [f"2026-12-28T00:00:{second:02}+00:00" for second in range(len(rows))]
        return [row | {"at": at} | ({"ended": at} if "suite" in row else {}) for at, row in zip(times, rows)]

    def judge(self, number=1, **extra):
        report = check.inspect(self.repo, self.snapshot(**extra))
        return next(row for row in report["pulls"] if row["pr"] == number)

    def suite(self, row, name=SUITE):
        return next(c for c in row["checks"] if c["suite"] == name)

    def paired_inputs(self):
        tools = self.branch(self.base, {"tools/a.py": "A = 2 - 1\n"})
        return self.snapshot(pulls=[self.pull(), self.pull(2, tools, checks=[self.hosted(tools)])],
                             verdicts=[self.verdict(), self.verdict(tools, pr=2)],
                             writers=dict.fromkeys("12", {"families": ["openai"], "complete": True}))

    def exports(self, results):
        """One review_records export per pull request, as the recorder writes them."""
        inputs = self.paired_inputs()
        with TemporaryDirectory() as folder:
            out = []
            for pull, result in zip(inputs["pulls"], results):
                number, head = pull["number"], pull["head"]
                version = self.base, head, self.git("rev-parse", head + "^{tree}")
                review_records.append(folder, number, dict(
                    pr=number, id="1", base=version[0], head=head, tree=version[2], family="Claude",
                    at="2026-12-28T00:00:00+00:00", result=result, kind="external", independent=True,
                    verified=True, source="T3"))
                out.append(review_records.evidence(folder, number, *version, ["Codex"]))
        del inputs["verdicts"], inputs["writers"]
        return inputs, out

    def test_one_export_per_pull_request_is_combined(self):
        inputs, files = self.exports(["pass", "pass"])
        for evidence in files + files[:1]:  # An export given twice agrees with itself.
            check.add_evidence(inputs, evidence)
        self.assertEqual(sorted(inputs["writers"]), ["1", "2"])
        self.check_scope(inputs, [True, True])

    def test_review_handoff_keeps_resolution_separate_from_approval(self):
        version = self.base, self.one, self.git("rev-parse", self.one + "^{tree}")
        target = dict(tree=version[2], family="Claude", independent=True, kind="external")
        rejection = self.verdict(self.base, id="old", result="reject", **target)
        resolved = self.verdict(id="fixed", result="resolved", resolves=["old"],
                                **target | dict(independent=False))
        own = self.verdict(id="own", **target)
        outside = self.verdict(id="third", **target | dict(family="AG"))

        def assess(*rows, export_version=version):
            with TemporaryDirectory() as folder:
                for row in self.timed(rows):
                    review_records.append(folder, 1, row)
                evidence = review_records.evidence(folder, 1, *export_version, ["Codex", "Claude Code"])
            return self.judge(**evidence)

        self.assertEqual(assess(rejection, own, outside)["review"]["state"], "rejected")
        self.assertEqual(assess(rejection, resolved, own)["review"]["state"], "missing")
        accepted = assess(rejection, resolved, outside)
        self.assertTrue(accepted["ready"], accepted["next"])
        self.assertEqual(accepted["review"]["records"][1]["state"], "resolved")
        for case, rows in [
                ("not all objections", [rejection, rejection | {"id": "other"}, resolved]),
                ("new objection", [rejection, resolved, rejection | {"id": "later"}]),
                ("reversed issue times", [resolved, rejection]),
                ("unverified objection", [rejection | {"verified": False}, resolved]),
                ("other family", [rejection, resolved | {"family": "Codex"}]),
                ("other channel", [rejection, resolved | {"kind": "github"}]),
                ("unverified", [rejection, resolved | {"verified": False}]),
                ("stale tree", [rejection, resolved | {"tree": "a" * 40}]),
                ("withdrawn", [rejection, resolved, self.verdict(
                    id="undo", result="withdrawn", withdraws="fixed", **target)])]:
            with self.subTest(case=case):
                self.assertFalse(assess(*rows, outside)["ready"])
        # Even a once-current export cannot settle findings on a different merge tree.
        self.assertFalse(assess(rejection, resolved | {"tree": "a" * 40}, outside | {"tree": "a" * 40},
                                export_version=version[:2] + ("a" * 40,))["ready"])

    def test_another_pull_requests_records_stay_its_own(self):
        for results, ready in ((["pass", "reject"], [True, False]), (["reject", "pass"], [False, True])):
            with self.subTest(results=results):
                inputs, files = self.exports(results)
                for evidence in files:
                    check.add_evidence(inputs, evidence)
                self.check_scope(inputs, ready)

    def test_evidence_exported_from_a_report(self):
        inputs, files = self.exports(["pass", "pass"])
        with TemporaryDirectory() as folder:
            for one in files:
                row, = one["verdicts"]
                review_records.append(folder, row["pr"], row | {"family": "Claude"})
            report = check.inspect(self.repo, inputs)
            check.add_evidence(inputs, review_records.export_all(folder, report, dict.fromkeys("12", ["Codex"])))
        self.check_scope(inputs, [True, True])

    def test_disagreeing_authors_hold_only_that_pull_request(self):
        for other in ({"families": ["claude"], "complete": True}, {"families": ["codex"], "complete": False}, None,
                      {"families": ["codex"], "complete": 1}, {"families": ["codex"], "complete": 1.0}):
            for reverse in (False, True):
                with self.subTest(other=other, reverse=reverse):
                    inputs, files = self.exports(["pass", "pass"])
                    extra = [{"writers": {"1": other}}, files[0]]  # A later agreement does not settle it.
                    for evidence in (extra + files)[::-1 if reverse else 1]:
                        check.add_evidence(inputs, evidence)
                    rows = self.check_scope(inputs, [False, True])
                    self.assertFalse(rows[0]["review"]["writers_complete"])

    def test_other_evidence_cannot_be_repeated(self):
        for key in ("families", "environments", "order", "unknown"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                check.add_evidence({key: []}, {key: []})
        with self.assertRaises(ValueError):
            check.add_evidence({"writers": None}, {"writers": {}})

    def test_writers_that_are_not_a_table_hold_without_crashing(self):
        inputs = self.paired_inputs()
        inputs["writers"] = ["codex"]
        self.check_scope(inputs, [False, False])

    def check_scope(self, inputs, expected):
        report = check.inspect(self.repo, inputs)
        self.assertTrue(list(check.lines(report)))
        self.assertEqual([p["ready"] for p in report["pulls"]], expected)
        return report["pulls"]

    def test_ancestry_follows_moving_names_on_either_side(self):
        # Before resolving any commit, even a hex name need not be an object ID.
        for name in ("HEAD", "z" * len(self.one), "a" * (64 if len(self.one) == 40 else 40)):
            with self.subTest(name=name):
                if name != "HEAD":
                    self.repo.commit(self.one)
                    self.repo.commit(self.base)
                ref = name if name == "HEAD" else "refs/heads/" + name
                self.git("update-ref", ref, self.one)
                self.assertTrue(self.repo.contains(name, self.one))
                self.assertFalse(self.repo.contains(self.base, name))
                self.git("update-ref", ref, self.base)
                self.assertFalse(self.repo.contains(name, self.one))
                self.assertTrue(self.repo.contains(self.base, name))

    def test_ancestry_reuse_needs_two_resolved_commits(self):
        repo = self.repo
        with mock.patch.object(subprocess, "run", wraps=subprocess.run) as run:
            for _ in range(2):
                self.assertTrue(repo.contains(self.one, self.base))
            self.assertEqual(run.call_count, 2)
            repo.commit(self.one)
            self.assertTrue(repo.contains(self.one, self.base))
            self.assertEqual(repo.merge_base(self.one, self.base), self.base)
            run.reset_mock()
            for _ in range(2):
                self.assertTrue(repo.contains(self.one, self.base))
            self.assertEqual(run.call_count, 1)

    def test_ancestry_after_deepening_history(self):
        # Both endpoints are present, but the tip initially has no visible parent.
        self.git("branch", "tip", self.one)
        with TemporaryDirectory() as folder:
            self.git("clone", "-q", "--depth=1", "--no-single-branch", self.root.as_uri(), folder)
            with check.Repo(folder) as repo:
                tip, base = repo.commit(self.one), repo.commit(self.base)
                self.assertFalse(repo.contains(tip, base))
                self.git("-C", folder, "fetch", "-q", "--unshallow")
                self.assertTrue(repo.contains(tip, base))

    def test_only_verified_objects_are_reused(self):
        repo = self.repo
        self.assertEqual(repo.commit("HEAD"), self.one)
        with mock.patch.object(repo, "git", wraps=repo.git) as git:
            for _ in range(2):
                self.assertEqual(repo.tree(repo.commit(self.one)), self.git("rev-parse", "HEAD^{tree}"))
            self.assertEqual(git.call_count, 1)
        self.assertEqual(repo.tree("HEAD"), repo.tree(self.one))
        self.git("checkout", "-q", "--detach", self.base)
        self.assertEqual(repo.commit("HEAD"), self.base)
        self.assertNotEqual(repo.tree("HEAD"), repo.tree(self.one))
        with mock.patch.object(subprocess, "run", side_effect=[mock.Mock(returncode=i) for i in (128, 0)]) as run:
            self.assertFalse(repo.contains(self.one, self.base))
            self.assertTrue(repo.contains(self.one, self.base))
            self.assertTrue(repo.contains(self.one, self.base))
            self.assertEqual(run.call_count, 2)
        with check.Repo(self.root) as fresh, mock.patch.object(fresh, "git", wraps=fresh.git) as git:
            self.assertEqual(fresh.commit(self.one), self.one)
            git.assert_called_once()

    def test_reusing_objects_never_reuses_a_decision(self):
        data = self.paired_inputs()
        self.check_scope(data, [True, True])
        one, two = data["pulls"]
        moved = self.branch(self.one, {"app/core.py": FILES["app/core.py"] + "# moved\n"})
        self.check_scope(data | {"pulls": [one | {"head": moved}, two]}, [False, True])
        first, second = data["verdicts"]
        self.check_scope(data | {"verdicts": [first | {"result": "withdrawn"}, second]}, [False, True])
        failed = self.hosted(two["head"])
        failed["steps"]["tools"]["conclusion"] = "failure"
        for checks in ([failed], {"error": "unavailable"}):
            self.check_scope(data | {"pulls": [one, two | {"checks": checks}]}, [True, False])

    def test_moving_head_reloads_checks_and_final_reviews(self):
        page = {"pageInfo": {"hasNextPage": False}, "nodes": []}

        def listing(head, objection=False):
            row = {"headRefOid": head, "baseRefName": "main", "reviews": page, "state": "OPEN",
                   "reviewThreads": page | {"nodes": [{"isResolved": False}] if objection else []},
                   "isDraft": False, "body": "", "parent": None}
            return self.base, {1: row}, []

        reads = [listing(self.base), listing(self.one), listing(self.one), listing(self.one, True)]
        with mock.patch.object(check, "gh", return_value="test/repo"), mock.patch.object(subprocess, "run"), \
                mock.patch.object(check, "_pulls", side_effect=reads), \
                mock.patch.object(check, "_checks", side_effect=[[], {"error": "unavailable"}]) as checks:
            data = check.collect("main")
        self.assertEqual(checks.call_args_list, [mock.call("test/repo", h) for h in (self.base, self.one)])
        row, = data["pulls"]
        self.assertEqual(row["head"], self.one)
        self.assertEqual(row["checks"], {"error": "unavailable"})
        self.assertEqual(row["reviews"]["open_threads"], 1)
        self.check_scope(self.snapshot(**data), [False])

    def test_collection_keeps_an_invalid_parent_for_the_report(self):
        page = {"pageInfo": {"hasNextPage": False}, "nodes": []}
        row = {"headRefOid": self.one, "baseRefName": "main", "state": "OPEN", "reviews": page,
               "reviewThreads": page, "isDraft": False, "body": "", "parent": []}
        with mock.patch.object(check, "gh", return_value="test/repo"), mock.patch.object(subprocess, "run"), \
                mock.patch.object(check, "_pulls", return_value=(self.base, {1: row}, [])), \
                mock.patch.object(check, "_checks", return_value=[]):
            data = check.collect("main")
        self.assertEqual(data["pulls"][0]["parent"], [])
        held, = self.check_scope(self.snapshot(**data), [False])
        self.assertTrue(any("親PR番号" in step["do"] for step in held["next"]))

    def test_broken_environments(self):
        data = self.paired_inputs()
        for bad in (None, "Windows", 1, [None], [["Linux"]], [""]):
            with self.subTest(value=bad):
                rows = self.check_scope(data | {"environments": {SUITE: bad}}, [False, True])
                self.assertIn("environments", str(rows[0]["next"]))
        self.check_scope(data | {"environments": "Linux"}, [False, False])
        self.check_scope(data | {"environments": {"unused.py": None}}, [True, True])

    def test_broken_github_reviews(self):
        data = self.paired_inputs()
        good = data["pulls"][0]["reviews"]
        for bad in ({}, good | {"open_threads": False}, good | {"reviews": None},
                    *[good | {"reviews": [r]} for r in (None, {}, {"state": "APPROVED"},
                      {"author": [], "state": "COMMENTED", "commit": self.one})]):
            with self.subTest(value=bad):
                data["pulls"][0]["reviews"] = bad
                self.check_scope(data, [False, True])
        data["pulls"][0]["reviews"] = good
        self.check_scope(data | {"verdicts": [*data["verdicts"], None]}, [False, False])

    def test_nullable_github_commit(self):
        def judge(*reviews):
            record = {"open_threads": 0, "reviews": self.timed(reviews)}
            return self.judge(pulls=[self.pull(reviews=record)])

        comment = {"author": "a", "state": "COMMENTED", "commit": None}
        request = comment | {"state": "CHANGES_REQUESTED"}
        approval = comment | {"state": "APPROVED"}
        for review in (comment, approval):
            with self.subTest(review=review):
                self.assertTrue(judge(review)["ready"])
        current = approval | {"commit": self.one}
        self.assertTrue(judge(request, current)["ready"])
        for reviews in ([request], [request, approval], [request | {"commit": self.one}, approval],
                        [request, approval | {"commit": self.base}], [current, request],
                        [request, current | {"author": "b"}]):
            with self.subTest(reviews=reviews):
                row = judge(*reviews)
                self.assertFalse(row["ready"])
                self.assertEqual(row["review"]["unresolved"][0]["text"], "GitHubの変更要求が残る")
        for bad in ({"author": "a", "state": "COMMENTED"}, comment | {"commit": 1}, comment | {"commit": "bad"}):
            with self.subTest(bad=bad):
                self.assertFalse(judge(bad)["ready"])

    def test_all_hosted_tests_skipped(self):
        data = self.paired_inputs()
        data["environments"] = {"tools/test_a.py": ["Linux"]}
        data["pulls"][1]["checks"][0]["steps"]["tools"].update(tests=0, skipped=2)
        row = self.check_scope(data, [True, False])[1]
        self.assertEqual(self.suite(row, "tools/test_a.py")["ci"]["state"], "skipped")
        self.assertIn("skipなしのCI成功", [step["resume"] for step in row["next"]])

    def test_broken_hosted_records(self):
        data = self.paired_inputs()
        pull = data["pulls"][1]
        run, = pull["checks"]
        for bad in ("broken", [None], [run, {}], [run | {"steps": "bad"}],
                    [run | {"steps": {"tools": True}}], [run | {"merged_into": []}],
                    [run | {"merged_into": [self.base]}], [run | {"env": "Linux"}]):
            with self.subTest(value=bad):
                pull["checks"] = bad
                self.check_scope(data, [True, False])

    def test_invalid_hosted_counts(self):
        data = self.paired_inputs()
        step = data["pulls"][1]["checks"][0]["steps"]["tools"]
        for value in ("1", True, -1, 1.5, 0):
            with self.subTest(value=value):
                step["tests"] = value
                self.check_scope(data, [True, False])

    def test_latest_attempt_compares_types_in_the_entire_record(self):
        data = self.paired_inputs()
        pull = data["pulls"][1]
        original, = pull["checks"]
        step = original["steps"]["tools"] | {"skipped": 0}
        good = original | {"steps": {"tools": step, "other": {"value": 1}}}
        for field, value in (("tests", True), ("tests", 1.0), ("skipped", False), ("skipped", 0.0),
                             ("other", True)):
            steps = ({"other": {"value": value}} if field == "other" else {"tools": step | {field: value}})
            changed = good | {"steps": good["steps"] | steps}
            for records in ([good, changed], [changed, good]):
                with self.subTest(field=field, value=value, good_first=records[0] is good):
                    pull["checks"] = records
                    row = self.check_scope(data, [True, False])[1]
                    self.assertIn("食い違う", self.suite(row, "tools/test_a.py")["ci"]["why"])
        # Reordering keys does not change the record. Neither does a conflicting older attempt.
        pull["checks"] = [good, dict(reversed(good.items())), changed | {"attempt": 0}]
        self.check_scope(data, [True, True])

    def test_only_a_verified_other_head_can_be_set_aside(self):
        data = self.paired_inputs()
        pull = data["pulls"][1]
        good, = pull["checks"]
        for bad in ({"env": {"os": " "}}, {"env": {"os": [None]}},
                    {"steps": {"tools": {"conclusion": True}}}):
            other = good | bad | {"head": self.base, "run": 2}
            for rows, ready in (([other, good], True), ([good, other], True), ([other], False),
                                ([good, other | {"head": None}], False), ([good, other | {"head": pull["head"]}], False)):
                with self.subTest(records=rows):
                    pull["checks"] = rows
                    self.check_scope(data, [True, ready])

    def test_invalid_parent_holds_only_its_own_pull(self):
        data = self.paired_inputs()
        pull = data["pulls"][0]
        for bad in ([None], [], {"number": 2}, {}, True, False, 2.0, 0, -1, "2", "", 1):
            with self.subTest(parent=bad):
                pull["parent"] = bad
                row = self.check_scope(data, [False, True])[0]
                self.assertTrue(any("親PR番号" in step["do"] for step in row["next"]))
        pull["parent"] = None
        self.check_scope(data, [True, True])

    def test_invalid_parent_is_not_followed_in_a_stack(self):
        child = self.branch(self.one, {"app/other.py": "OTHER = 2\n"})
        data = self.snapshot(pulls=[self.pull(), self.pull(2, child, parent=[None])])
        lead, held = check.inspect(self.repo, data)["pulls"]
        self.assertTrue(lead["ready"])
        self.assertEqual([d["pr"] for d in held["depends"]], [1])
        self.assertFalse(held["ready"])
        self.assertTrue(any("親PR番号" in step["do"] for step in held["next"]))

    def test_bad_counts_cannot_use_a_windows_pass(self):
        data = self.paired_inputs()
        run = data["pulls"][1]["checks"][0]
        suite = "tools/test_a.py"
        data["environments"] = {suite: ["Windows"]}
        data["runs"].append(self.run_row(run["head"], suite, ["A.test_a"]))
        for counts in ({"tests": True, "skipped": 1}, {"tests": 1, "skipped": -1},
                       {"tests": 1, "skipped": False}):
            with self.subTest(counts=counts):
                run["steps"]["tools"] = {"conclusion": "success", **counts}
                self.check_scope(data, [True, False])

    def test_missing_decision_list_still_reports(self):
        self.check_scope(self.paired_inputs() | {"verdicts": None}, [False, False])

    def test_invalid_hosted_system(self):
        data = self.paired_inputs()
        run = data["pulls"][1]["checks"][0]
        data["environments"] = {"tools/test_a.py": ["Linux"]}
        for env in (None, {}, {"os": "Windows"}, {"os": ["Linux"]}):
            with self.subTest(env=env):
                run["env"] = env
                self.check_scope(data, [True, False])
        del run["env"]
        self.check_scope(data, [True, False])

    def test_complete_evidence_has_no_gap(self):
        row = self.judge()
        self.assertTrue(row["ready"], row["next"])
        self.assertEqual([c["suite"] for c in row["checks"]], [SUITE])
        self.assertEqual((row["stop"], self.suite(row)["ci"]["state"]), ([], "not_in_workflow"))

    def test_same_snapshot_gives_the_same_report_and_leaves_the_repository_alone(self):
        look = lambda: [self.git(*a) for a in (("count-objects", "-v"), ("status", "--porcelain"), ("for-each-ref",))]
        before = look()
        first, second = (check.inspect(self.repo, self.snapshot()) for _ in range(2))
        self.assertEqual(first, second)
        self.assertEqual(before, look())

    def test_each_kind_of_missing_result_is_kept_apart(self):
        first = [IDS[0], "pass"]
        for name, run, state in [
                ("no run", None, "no_record"),
                ("failed", {"events": [first, [IDS[1], "fail"]], "exit": 1}, "failed"),
                ("skipped", {"events": [first, [IDS[1], "skip"]]}, "skipped"),
                ("lost result", {"events": [first]}, "incomplete"),
                ("not selected", {"selected": IDS[:1], "events": [first]}, "incomplete"),
                ("same count, other ID", {"selected": [IDS[0], "Core.test_x"],
                                          "events": [first, ["Core.test_x", "pass"]]}, "incomplete"),
                ("exit disagrees", {"exit": 1}, "failed"),
                ("dirty tree", {"clean": False}, "unavailable")]:
            with self.subTest(name=name):
                row = self.judge(runs=[] if run is None else [self.run_row(**run)])
                self.assertEqual(self.suite(row)["local"]["state"], state)
                self.assertFalse(row["ready"])
                self.assertEqual(row["stop"], ["#1 の合流"])
        row = self.judge(environments={SUITE: ["Linux"]})
        self.assertEqual(self.suite(row)["local"]["state"], "wrong_environment")

    def test_results_and_decisions_do_not_move_to_a_new_head(self):
        new = self.branch(self.one, {"app/core.py": "def value():\n    return 3 - 2\n"})
        row = self.judge(pulls=[self.pull(head=new, body=f"対象 {self.one[:7]} 2件成功")])
        self.assertEqual(self.suite(row)["local"]["state"], "old_version")
        self.assertEqual(row["review"]["records"][0]["state"], "old_version")
        self.assertEqual((row["claims"]["versions"], row["claims"]["current"]), ([self.one], False))
        self.assertFalse(row["ready"])

    def test_base_change_expires_only_what_it_touches(self):
        moved = self.branch(self.base, {"app/README.md": "# App\n\nnew\n"})
        self.assertTrue(self.judge(base=moved)["ready"])
        moved = self.branch(self.base, {SUITE: CORE + "\n# changed\n"})
        row = self.judge(base=moved)
        self.assertFalse(row["ready"])
        self.assertEqual(self.suite(row)["local"]["state"], "stale")
        self.assertEqual(row["review"]["records"][0]["state"], "stale")
        planned = self.run_row(tree=self.repo.merge(moved, self.one)[0])
        self.assertEqual(self.suite(self.judge(base=moved, runs=[planned]))["local"]["state"], "passed")

    def test_merged_parent_keeps_evidence_only_while_the_planned_tree_is_the_same(self):
        parent = self.branch(self.base, {SUITE: CORE + "\n# parent\n"})
        child = self.branch(parent, {"app/core.py": "def value():\n    return 2 - 1\n"})
        given = {"pulls": [self.pull(head=child)], "runs": [self.run_row(child)], "verdicts": [self.verdict(child)]}
        self.assertTrue(self.judge(base=parent, **given)["ready"])
        other = self.branch(parent, {SUITE: CORE + "\n# parent\n# other\n"})
        row = self.judge(base=other, **given)
        self.assertFalse(row["ready"])
        self.assertEqual(self.suite(row)["local"]["state"], "stale")
        self.assertEqual(row["review"]["records"][0]["state"], "stale")

    def test_removed_test_stays_visible_until_a_reviewer_accepts_it(self):
        head = self.branch(self.base, {SUITE: CORE.partition("    def test_two")[0].rstrip() + "\n"})
        given = {"pulls": [self.pull(head=head)], "runs": [self.run_row(head, ids=IDS[:1])]}
        row = self.judge(**given, verdicts=[self.verdict(head)])
        self.assertEqual(self.suite(row)["local"]["detail"]["missing_selection"], IDS[1:])
        accepted = self.verdict(head, removals=named(IDS[1:]))
        self.assertTrue(self.judge(**given, verdicts=[accepted])["ready"])
        self.assertFalse(self.judge(**given, verdicts=[accepted | {"family": "openai"}])["ready"])

    def test_accepted_removal_covers_only_the_named_file(self):
        # Contributed by an external review: another file can have a test of the same name.
        twin = "app/test_twin.py"
        base = self.branch(self.base, {twin: CORE})
        fewer = CORE.partition("    def test_two")[0].rstrip() + "\n"
        head = self.branch(base, {SUITE: fewer, "app/core.py": "def value():\n    return 2 - 1\n"})
        given = {"base": base, "pulls": [self.pull(head=head)]}
        for state, code in (("pass", 0), ("skip", 0), ("fail", 1), (None, 0)):
            events = [[IDS[0], "pass"], *([[IDS[1], state]] if state else [])]
            for removals, accepted in [(named(IDS[1:]), True), (IDS[1:], False), (named(IDS[1:], twin), False)]:
                with self.subTest(state=state, removals=removals):
                    row = self.judge(**given, verdicts=[self.verdict(head, base=base, removals=removals)], runs=[
                        self.run_row(head, ids=IDS[:1]), self.run_row(head, twin, events=events, exit=code)])
                    self.assertEqual([self.suite(row, name)["state"] == "passed" for name in (SUITE, twin)],
                                     [accepted, state == "pass"])
                    self.assertEqual(row["ready"], accepted and state == "pass", row["next"])

    def test_accepted_removal_does_not_excuse_a_test_that_is_still_there(self):
        for state, code in (("skip", 0), ("fail", 1)):
            with self.subTest(state=state):
                row = self.judge(verdicts=[self.verdict(removals=named(IDS[1:]))],
                                 runs=[self.run_row(events=[[IDS[0], "pass"], [IDS[1], state]], exit=code)])
                self.assertFalse(row["ready"])

    def test_removed_suite_can_be_accepted(self):
        self.git("checkout", "-q", "--detach", self.base)
        (self.root / SUITE).unlink()
        head = self.commit({"app/core.py": "def value():\n    return 1\n# alone\n"})
        given = {"pulls": [self.pull(head=head)], "runs": []}
        for removals, ready in [([], False), (IDS[:1], False), (IDS, True)]:
            with self.subTest(removals=removals):
                row = self.judge(**given, verdicts=[self.verdict(head, removals=named(removals))])
                self.assertEqual(row["ready"], ready, row["next"])

    def test_base_change_expires_a_test_added_by_the_pull(self):
        base = self.branch(self.base, {"app/far.py": "FAR = 1\n"})
        name = "app/test_new.py"
        head = self.branch(base, {name: "import unittest\nimport far\n\n\nclass New(unittest.TestCase):\n"
                                        "    def test_new(self):\n        self.assertEqual(far.FAR, 1)\n"})
        moved = self.branch(base, {"app/far.py": "FAR = 2\n"})
        given = {"pulls": [self.pull(head=head)], "runs": [self.run_row(head, name, ["New.test_new"])],
                 "verdicts": [self.verdict(head, base=base)]}
        self.assertTrue(self.judge(base=base, **given)["ready"])
        row = self.judge(base=moved, **given)
        self.assertEqual(self.suite(row, name)["local"]["state"], "stale")
        self.assertEqual(row["review"]["records"][0]["state"], "stale")

    def test_each_system_keeps_its_own_last_attempt(self):
        failed = {"events": [[IDS[0], "pass"], [IDS[1], "fail"]], "exit": 1}
        skipped = {"events": [[IDS[0], "pass"], [IDS[1], "skip"]]}
        linux = {"env": {"os": "Linux", "runtime": "Python 3"}}
        for case, runs, wanted, ready in [
                ("other system failed", [self.run_row(**failed), self.run_row(**linux)], [], False),
                ("same system retried", [self.run_row(**failed), self.run_row(attempt="2")], [], True),
                ("both passed", [self.run_row(), self.run_row(**linux)], [], True),
                ("needed one is not the last", [self.run_row(), self.run_row(**linux)], ["Windows"], True),
                ("failure where it is not needed", [self.run_row(), self.run_row(**failed | linux)], ["Windows"], False),
                ("skip where it is not needed", [self.run_row(), self.run_row(**skipped | linux)], ["Windows"], True),
                ("skip where it is not named", [self.run_row(), self.run_row(**skipped | linux)], [], False),
                ("dirty retry after a failure", [self.run_row(**failed), self.run_row(clean=False)], [], False),
                ("dirty retry after a pass", [self.run_row(), self.run_row(clean=False)], [], True),
                ("one of two needed", [self.run_row()], ["Windows", "Linux"], False),
                ("both needed", [self.run_row(), self.run_row(**linux)], ["Windows", "Linux"], True)]:
            with self.subTest(case=case):
                row = self.judge(runs=self.timed(runs), environments={SUITE: wanted})
                self.assertEqual(row["ready"], ready, row["next"])

    def test_late_success_cannot_clear_newer_failure(self):
        # Contributed by the external review that found the defect.
        a, b = "2026-12-27T17:30:00+00:00", "2026-12-27T17:31:00+00:00"
        old = self.run_row(at=a)
        new = self.run_row(at=b, attempt="2", exit=1, events=[[IDS[0], "pass"], [IDS[1], "fail"]])
        pairs = [("runs", "failure", old, new)]
        for state in ("reject", "withdrawn"):
            pairs.append(("verdicts", state, self.verdict(at=a), self.verdict(at=b, result=state)))
        self.assertTrue(self.judge()["ready"])
        for key, state, older, newer in pairs:
            for rows in ([older, newer], [newer, older]):
                with self.subTest(state=state, first=rows[0]["at"]):
                    self.assertFalse(self.judge(**{key: rows})["ready"])

    def test_pass_on_another_tree_does_not_hide_a_failure(self):
        moved = self.branch(self.base, {"app/README.md": "# App\n\nnew\n"})
        tree = self.repo.merge(moved, self.one)[0]
        self.assertNotEqual(tree, self.run_row()["tree"])
        first_passed = [IDS[0], "pass"]
        for bad, state in [({"exit": 1, "events": [first_passed, [IDS[1], "fail"]]}, "failed"),
                           ({"events": [first_passed]}, "incomplete"),
                           ({"events": [first_passed, [IDS[1], "skip"]]}, "skipped")]:
            for there, here in (({"tree": tree}, {}), ({}, {"tree": tree})):
                first, other, again = self.timed([self.run_row(**there, **bad), self.run_row(**here), self.run_row(**there)])
                for wanted in ({}, {SUITE: ["Windows"]}):
                    for rows in permutations((first, other)):
                        with self.subTest(state=state, planned=bool(there), wanted=wanted, first=rows[0]["at"]):
                            row = self.judge(base=moved, runs=list(rows), environments=wanted)
                            self.assertEqual((row["ready"], self.suite(row)["local"]["state"]), (False, state))
                # A new attempt on the same tree is what repairs it, in any order of delivery.
                for rows in permutations((first, other, again)):
                    self.assertTrue(self.judge(base=moved, runs=list(rows))["ready"])
        # An unusable record of one tree does not cancel a pass on the other.
        for change in ({"clean": False}, {"tree": "1" * 40}):
            self.assertTrue(self.judge(base=moved, runs=[self.run_row(), self.run_row(**{"tree": tree} | change)])["ready"])

    def merged(self, base, head):
        """A real trial merge of the head into a base."""
        self.git("checkout", "-q", "--detach", base)
        self.git("merge", "-q", "--no-ff", "-m", "x", head)
        return self.git("rev-parse", "HEAD")

    def test_failure_on_an_earlier_planned_merge_stays_until_the_present_one_passes(self):
        # Contributed by the review that found the defect.
        first = self.branch(self.base, {"app/README.md": "# App\n\nfirst\n"})
        second = self.branch(first, {"app/README.md": "# App\n\nsecond\n"})
        old, new = self.merged(first, self.one), self.merged(second, self.one)
        self.assertEqual(self.run_row(new)["tree"], self.repo.merge(second, self.one)[0])
        gone = {"commit": "1" * 40, "parents": [first, self.one]}  # Tried in a clone that is not at hand.
        linux = {"env": {"os": "Linux", "runtime": "Python 3"}}
        head, again = self.run_row(), self.run_row(new)
        for bad, state in [({"exit": 1, "events": [[i, "fail"] for i in IDS]}, "failed"),
                           ({"events": [[IDS[0], "pass"]]}, "incomplete"),
                           ({"events": [[i, "skip"] for i in IDS]}, "skipped")]:
            lost = self.run_row(old, **bad)
            for case, runs, ready in [
                    ("nothing newer", [head, lost], False), ("only the trial", [lost], False),
                    ("head tried later", [lost, head], False), ("trial of an unknown commit", [head, lost | gone], False),
                    ("present merge passed", [head, lost, again], True),
                    ("present merge passed before", [head, again, lost], False),
                    ("present merge on another system", [head, lost, again | linux], False),
                    ("present merge was dirty", [head, lost, again | {"clean": False}], False),
                    ("present merge skipped", [head, lost, again | {"events": [[i, "skip"] for i in IDS]}], False),
                    ("same trial repeated", [head, lost, self.run_row(old)], True),
                    ("dirty trial", [head, lost | {"clean": False}], True),
                    ("trial of another head", [head, lost | gone | {"parents": [first, "2" * 40]}], True),
                    ("not a merge", [head, lost | gone | {"parents": [self.one]}], True)]:
                for rows in (self.timed(runs), self.timed(runs)[::-1]):
                    with self.subTest(state=state, case=case, first=rows[0]["at"]):
                        row = self.judge(base=second, runs=rows)
                        self.assertEqual(row["ready"], ready, row["next"])
                        if not ready:
                            self.assertEqual(self.suite(row)["local"]["state"], state)
        self.assertFalse(self.judge(base=second, runs=[head, lost])["ready"])  # Nothing shows which one came last.
        unread = self.timed([head, self.run_row(old) | {"clean": None}])
        self.assertEqual(self.suite(self.judge(base=second, runs=unread))["local"]["state"], "incomplete")
        # A skip on a system that is not required holds nothing here either.
        self.assertTrue(self.judge(base=second, environments={SUITE: ["Windows"]}, runs=self.timed(
            [head, self.run_row(old, events=[[i, "skip"] for i in IDS]) | linux]))["ready"])

    def test_failure_of_a_child_that_took_in_the_lead_holds_only_the_child(self):
        child = self.merged(self.branch(self.base, {"app/other.py": "OTHER = 2\n"}), self.one)
        bad = self.run_row(child, exit=1, events=[[i, "fail"] for i in IDS])
        report = check.inspect(self.repo, self.snapshot(
            pulls=[self.pull(), self.pull(2, child)], runs=self.timed([self.run_row(), bad]),
            verdicts=[self.verdict(), self.verdict(child, pr=2)],
            writers=dict.fromkeys("12", {"families": ["openai"], "complete": True})))
        self.assertEqual([row["ready"] for row in report["pulls"]], [True, False])
        self.assertEqual(self.suite(report["pulls"][1])["state"], "failed")
        # Once the child is closed, its commit looks like any planned merge, so the lead waits for one new attempt.
        self.assertFalse(self.judge(runs=self.timed([self.run_row(), bad]))["ready"])
        self.assertTrue(self.judge(runs=self.timed([self.run_row(), bad, self.run_row()]))["ready"])

    def test_pass_that_overlaps_a_failure_does_not_replace_it(self):
        # Contributed, like the next five, by the reviews that found the defects.
        second = lambda n: f"2026-12-28T00:00:{n:02}+00:00"
        span = lambda start, end: {"at": second(start), "ended": second(end)}
        moved = self.branch(self.base, {"app/README.md": "# App\n\nfirst\n"})
        later = self.branch(moved, {"app/README.md": "# App\n\nsecond\n"})
        old, new = self.merged(moved, self.one), self.merged(later, self.one)
        for bad in ({"exit": 1, "events": [[i, "fail"] for i in IDS]}, {"events": [[IDS[0], "pass"]]}):
            for failed, passed, ready in [
                    (span(10, 20), span(12, 14), False), (span(10, 20), span(12, 30), False),
                    (span(10, 20), span(20, 30), False), (span(10, 20), span(21, 30), True),
                    (span(12, 14), span(10, 20), False), (span(21, 30), span(10, 20), False),
                    ({"at": second(10)}, span(21, 30), False), (span(10, 5), span(21, 30), False),
                    ({"at": second(10), "ended": "later"}, span(21, 30), False),
                    (span(10, 20), {"at": second(21)}, False)]:
                for case, given in (("same tree", {"runs": [self.run_row(**bad) | failed, self.run_row() | passed]}),
                                    ("earlier merge", {"base": later, "runs": [self.run_row(old, **bad) | failed,
                                                                               self.run_row(new) | passed]})):
                    for rows in (given["runs"], given["runs"][::-1]):
                        with self.subTest(case=case, failed=failed, passed=passed, first=rows[0]["exit"]):
                            row = self.judge(**given | {"runs": rows})
                            self.assertEqual(row["ready"], ready, row["next"])

    def test_pass_whose_own_times_disagree_replaces_nothing(self):
        # Contributed, like the next three, by the review that found the defects.
        second = lambda n: f"2026-12-28T00:00:{n:02}+00:00"
        bad = {"exit": 1, "events": [[i, "fail"] for i in IDS], "at": second(10), "ended": second(20)}
        self.assertTrue(self.judge(runs=[self.run_row(at=second(21), ended=second(5))])["ready"])
        reversed_failure = self.run_row(**(bad | {"ended": second(5)}))
        retry = self.run_row(at=second(21), ended=second(30))
        self.assertFalse(self.judge(runs=[reversed_failure, retry])["ready"])
        self.assertTrue(self.judge(runs=[self.run_row(**bad), retry])["ready"])
        moved = self.branch(self.base, {"app/README.md": "# App\n\nfirst\n"})
        later = self.branch(moved, {"app/README.md": "# App\n\nsecond\n"})
        touching = self.branch(self.base, {SUITE: CORE + "\n# changed\n"})
        on = lambda base: {"tree": self.repo.merge(base, self.one)[0]}
        for case, base, old, new in [("same tree", self.base, {}, {}),
                                     ("earlier merge", later, {"commit": self.merged(moved, self.one)} | on(moved), on(later)),
                                     ("head before a base change", touching, {}, on(touching))]:
            given = {"base": base, "verdicts": [self.verdict(base=base)]}
            for ended, ready in [({"ended": second(30)}, True), ({}, False), ({"ended": second(5)}, False),
                                 ({"ended": "later"}, False), ({"ended": None}, False), ({"ended": 123}, False),
                                 ({"ended": second(30)[:19]}, False)]:
                rows = [self.run_row(**bad, **old), self.run_row(at=second(21), **new) | ended]
                for runs in (rows, rows[::-1]):
                    with self.subTest(case=case, ended=ended, first=runs[0]["exit"]):
                        row = self.judge(**given, runs=runs)
                        self.assertEqual(row["ready"], ready, row["next"])

    def test_attempts_on_an_earlier_merge_are_settled_there_or_by_the_present_one(self):
        # Contributed by the comparison of every short sequence with a model of the written rules.
        second = lambda n: f"2026-12-28T00:00:{n:02}+00:00"
        span = lambda start, end: {"at": second(start), "ended": second(end)}
        moved = self.branch(self.base, {"app/README.md": "# App\n\nfirst\n"})
        later = self.branch(moved, {"app/README.md": "# App\n\nsecond\n"})
        earlier = {"commit": self.merged(moved, self.one), "tree": self.repo.merge(moved, self.one)[0]}
        present = {"tree": self.repo.merge(later, self.one)[0]}
        fail = {"exit": 1, "events": [[i, "fail"] for i in IDS]}
        lost, skip = {"events": [[IDS[0], "pass"]]}, {"events": [[i, "skip"] for i in IDS]}
        for name, bad in (("fail", fail), ("lost", lost), ("skip", skip)):
            bad = self.run_row(**earlier, **bad, **span(2, 4))
            for case, others, ready in [
                    ("settled there", [self.run_row(**span(1, 2)), self.run_row(**earlier, **span(6, 9))], True),
                    ("no end there", [self.run_row(**span(1, 2)), self.run_row(**earlier, at=second(6))], False),
                    ("overlap there", [self.run_row(**span(1, 2)), self.run_row(**earlier, **span(3, 9))], False),
                    ("overlap, then present", [self.run_row(**earlier, **span(3, 9)),
                                               self.run_row(**present, **span(6, 8))], True),
                    ("no end, then present", [self.run_row(**earlier, at=second(3)),
                                              self.run_row(**present, **span(6, 8))], True),
                    ("present too early", [self.run_row(**earlier, **span(3, 9)),
                                           self.run_row(**present, **span(4, 8))], False)]:
                for runs in ([bad, *others], [*others[::-1], bad]):
                    with self.subTest(bad=name, case=case, first=runs[0] is bad):
                        row = self.judge(base=later, runs=runs)
                        self.assertEqual(row["ready"], ready, row["next"])
        alone = self.run_row(at=second(1))
        self.assertNotIn("ended", alone)
        self.assertTrue(self.judge(runs=[alone])["ready"])

    def test_skip_does_not_replace_a_failure(self):
        linux = {"env": {"os": "Linux", "runtime": "Python 3"}}
        good, skip = self.run_row(**linux), self.run_row(events=[[i, "skip"] for i in IDS], **linux)
        fail = self.run_row(exit=1, events=[[i, "fail"] for i in IDS], **linux)
        lost = self.run_row(events=[[IDS[0], "pass"]], **linux)
        for case, runs, wanted, state in [
                ("failure", [fail, skip], ["Windows"], "failed"), ("twice", [fail, skip, skip], ["Windows"], "failed"),
                ("lost result", [lost, skip], ["Windows"], "incomplete"),
                ("where it is needed", [fail, skip], ["Linux"], "failed"),
                ("repaired in between", [fail, good, skip], ["Windows"], "passed"),
                ("repaired afterwards", [fail, skip, good], ["Windows"], "passed"),
                ("pass", [good, skip], ["Linux"], "skipped"), ("nothing before", [skip], ["Windows"], "passed")]:
            runs = self.timed([self.run_row(), *runs])
            for rows in (runs, runs[::-1]):
                with self.subTest(case=case, first=rows[0]["env"]["os"]):
                    row = self.judge(runs=rows, environments={SUITE: wanted})
                    self.assertEqual((self.suite(row)["local"]["state"], row["ready"]), (state, state == "passed"))

    def test_test_that_only_the_base_has_is_enough_for_a_new_file(self):
        head = self.branch(self.base, {"one/helper.py": "VALUE = 1\n"})
        base = self.branch(self.base, {"tests/test_helper.py": "import unittest\nimport helper\n\n\n"
                                       "class T(unittest.TestCase):\n    def test_a(self):\n        self.assertTrue(helper)\n"})
        self.assertEqual(list(check.Pull(self.repo, self.pull(head=head), base).needed), ["tests/test_helper.py"])
        self.assertIn(SUITE, check.Pull(self.repo, self.pull(head=head), self.base).needed)  # Nothing reads it here.

    def test_conflict_and_surplus_keys_do_not_confuse_the_report(self):
        moved = self.branch(self.base, {"app/core.py": "def value():\n    return 7\n"})
        row = self.judge(base=moved)
        self.assertFalse(row["ready"])
        self.assertEqual(self.suite(row)["declared"], len(IDS))
        reject, good = self.timed([self.verdict(result="reject"), self.verdict()])
        for extra in ({"suite": SUITE}, {"ended": None}, {"suite": SUITE, "ended": None}):
            for rows in ([reject | extra, good | extra], [good | extra, reject | extra]):
                self.assertTrue(self.judge(verdicts=rows)["ready"], extra)
            again = self.timed([self.verdict(), self.verdict(result="reject")])
            self.assertFalse(self.judge(verdicts=[r | extra for r in again])["ready"], extra)

    def test_base_change_does_not_hide_a_failure_on_the_head(self):
        touching = self.branch(self.base, {SUITE: CORE + "\n# changed\n"})
        linux = {"env": {"os": "Linux", "runtime": "Python 3"}}
        planned = self.run_row(tree=self.repo.merge(touching, self.one)[0])
        for bad in ({"exit": 1, "events": [[i, "fail"] for i in IDS]}, {"events": [[IDS[0], "pass"]]}):
            for runs, ready in (([self.run_row(**bad), planned | linux], False), ([self.run_row(**bad), planned], True),
                                ([planned, self.run_row(**bad)], False), ([self.run_row(), planned | linux], True)):
                for rows in (self.timed(runs), self.timed(runs)[::-1]):
                    row = self.judge(base=touching, runs=rows, verdicts=[self.verdict(base=touching)])
                    self.assertEqual(row["ready"], ready, row["next"])
        name, one = "tools/test_a.py", "A.test_a"
        head = self.branch(self.base, {"tools/a.py": "A = 2 - 1\n"})
        moved = self.branch(self.base, {name: FILES[name] + "# changed\n"})
        given = {"base": moved, "pulls": [self.pull(head=head, checks=[self.hosted(head, moved)])],
                 "verdicts": [self.verdict(head, base=moved)]}
        bad = self.run_row(head, suite=name, ids=[one], exit=1, events=[[one, "fail"]])
        self.assertEqual(self.suite(self.judge(**given, runs=[bad]), name)["state"], "failed")
        self.assertTrue(self.judge(**given, runs=[])["ready"])

    def test_earlier_planned_merge_is_compared_with_its_own_tests(self):
        linux = {"env": {"os": "Linux", "runtime": "Python 3"}}
        three = CORE + "\n    def test_three(self):\n        pass\n"
        fewer = CORE.partition("    def test_two")[0].rstrip() + "\n"
        for text, ran, now, ready in ((three, IDS, [*IDS, "Core.test_three"], False),
                                      (three, [*IDS, "Core.test_three"], [*IDS, "Core.test_three"], True),
                                      (fewer, IDS[:1], IDS[:1], True), (fewer, [], IDS[:1], False)):
            first = self.branch(self.base, {SUITE: text})
            second = self.branch(first, {"app/README.md": "# App\n\nsecond\n"})
            lost, new = self.run_row(self.merged(first, self.one), ids=ran), self.merged(second, self.one)
            away = lost | {"commit": "1" * 40, "parents": [first, self.one]}
            for row in (lost, away):
                got = self.judge(base=second, runs=self.timed([row, self.run_row(new, ids=now) | linux]),
                                 verdicts=[self.verdict(base=second)])
                self.assertEqual(got["ready"], ready, (ran, got["next"]))

    def test_unreadable_run_holds_the_pull_it_can_belong_to(self):
        other = self.branch(self.base, {"app/other.py": "OTHER = 2\n"})
        far = {"commit": "1" * 40, "tree": "2" * 40, "exit": 1}

        def ready(**broken):
            report = check.inspect(self.repo, self.snapshot(
                pulls=[self.pull(), self.pull(2, other)],
                runs=[self.run_row(), self.run_row(other), self.run_row(**broken)],
                verdicts=[self.verdict(), self.verdict(other, pr=2)],
                writers=dict.fromkeys("12", {"families": ["openai"], "complete": True})))
            return [row["ready"] for row in report["pulls"]]

        for broken, expected in [
                (far | {"parents": [self.one, 123]}, [False, True]), (far | {"parents": [None, other]}, [True, False]),
                (far | {"parents": "bad"}, [False, False]), (far | {"parents": None}, [False, False]),
                (far | {"parents": [123, "3" * 40]}, [False, False]), (far | {"tree": None}, [False, False]),
                (far | {"tree": None, "parents": [self.base, other]}, [True, False]),
                ({"tree": None, "commit": other}, [True, False]), ({"tree": None}, [False, True]),
                ({"tree": None, "commit": self.base}, [True, True]), ({"tree": None, "commit": None}, [False, False]),
                # Contributed, like the next test, by the review that found the defects.
                (far | {"commit": None}, [False, False]), (far | {"tree": "?"}, [False, False]),
                (far | {"commit": None, "tree": "?"}, [False, False]),
                (far | {"commit": "?", "tree": "?", "parents": ["?"]}, [False, False]),
                *((far | {"commit": commit, "parents": parents}, [False, False])
                  for commit in (None, "?") for parents in ([self.base], [self.base, "3" * 40])),
                # The version is known and is another one, so what else is broken holds nobody.
                *((far | broken, [True, True]) for broken in ({}, {"exit": None}, {"events": None}, {"clean": None},
                                                              {"exit": None, "parents": [self.base]})),
                (far | {"parents": [other]}, [True, True]),
                (far | {"commit": self.base, "tree": self.repo.tree(self.base),
                        "parents": None, "exit": None}, [True, True]),
                (far | {"parents": [self.base, "3" * 40], "exit": None}, [True, True]),
                (far | {"exit": None, "parents": [other]}, [True, True]),
                (far | {"parents": [self.base, other]}, [True, False]),
                (far | {"exit": None, "parents": [self.base, other]}, [True, False]),
                (far | {"commit": None, "parents": [self.base, other]}, [True, False]),
                *((far | {"commit": commit, "tree": self.repo.tree(other), "parents": parents}, [True, False])
                  for commit in (None, "?") for parents in ([], [None], "bad", ["?"])),
                (far | {"commit": None, "tree": self.repo.tree(other), "parents": [None, self.one]}, [False, False])]:
            with self.subTest(broken=broken):
                self.assertEqual(ready(**broken), expected)

    def test_resume_after_hosted_skip(self):
        name = "tools/test_a.py"
        head = self.branch(self.base, {"tools/a.py": "A = 2 - 1\n"})
        linux, windows = [self.run_row(head, name, ["A.test_a"], env={"os": os})
                          for os in ("Linux", "Windows")]

        def judge(systems, runs, skipped=1):
            ci_run = self.hosted(head)
            ci_run["steps"]["tools"]["skipped"] = skipped
            return self.judge(pulls=[self.pull(head=head, checks=[ci_run])], runs=runs,
                              verdicts=[self.verdict(head)], environments={name: systems})

        for systems in (["Linux"], ["Linux", "Windows"], ["Windows", "Linux"]):
            with self.subTest(systems=systems):
                row = judge(systems, [linux, windows])
                self.assertFalse(row["ready"])
                if "Windows" in systems:
                    self.assertFalse(judge(systems, [linux], skipped=0)["ready"])
                self.assertIn("skipなしのCI成功", [step["resume"] for step in row["next"]])
                self.assertNotIn("Windows", str(row["next"]))
                self.assertTrue(judge(systems, [linux, windows], skipped=0)["ready"])

        row = judge([], [windows])
        self.assertFalse(row["ready"])
        self.assertTrue(any("Linux以外" in step["resume"] for step in row["next"]))
        row = judge(["Windows"], [linux])
        self.assertFalse(row["ready"])
        self.assertIn("指定したOSで全IDが成功", [step["resume"] for step in row["next"]])
        self.assertTrue(judge(["Windows"], [windows])["ready"])

        def requested(row):
            return [step["do"] for step in row["next"] if step["resume"] == "指定したOSで全IDが成功"]

        failed = linux | {"exit": 1, "events": [["A.test_a", "fail"]]}
        row = judge(["Windows"], [windows, failed])
        self.assertFalse(row["ready"])
        self.assertEqual(requested(row), [])
        row = judge(["Windows", "Darwin"], [windows, failed])
        self.assertIn("Darwin", requested(row)[0])
        self.assertNotIn("Windows", requested(row)[0])
        row = judge(["Windows"], [linux], skipped=0)
        self.assertFalse(row["ready"])
        self.assertEqual(requested(row), [])
        self.assertNotIn("skip", str(row["next"]))

    def test_hosted_skip_asks_for_no_run_that_only_another_pull_lacks(self):
        # The failure together waits with #2, so #1 has its Windows pass and only needs the hosted run.
        name = "tools/test_a.py"
        one = self.branch(self.base, {"tools/a.py": "A = 2 - 1\n"})
        two = self.branch(self.base, {name: FILES[name] + "\n# two\n"})
        ci_run = self.hosted(one)
        ci_run["steps"]["tools"]["skipped"] = 1
        alone = self.run_row(one, name, ["A.test_a"])
        fail = self.run_row(self.base, name, ["A.test_a"], **self.mixed(one, two) | {
            "parents": [one, two], "events": [["A.test_a", "fail"]], "exit": 1})
        known = {"families": ["openai"], "complete": True}
        for runs in ([alone], [alone, fail]):
            with self.subTest(failed_together=len(runs) > 1):
                row = self.judge(pulls=[self.pull(head=one, checks=[ci_run]), self.pull(2, two)], runs=runs, order=[1, 2],
                                 verdicts=[self.verdict(one), self.verdict(two, pr=2)], writers={"1": known, "2": known},
                                 environments={name: ["Linux", "Windows"]})
                resumes = [step["resume"] for step in row["next"]]
                self.assertIn("skipなしのCI成功", resumes)
                self.assertNotIn("指定したOSで全IDが成功", resumes)

    def test_hosted_skip_groups_files_by_action(self):
        names = [f"tools/test_{i}.py" for i in range(6)]
        head = self.branch(self.base, {name: FILES["tools/test_a.py"] for name in names})
        ci_run = self.hosted(head)
        ci_run["steps"]["tools"]["skipped"] = 1
        systems = {name: ["Linux"] if i < 4 else ["Windows"] for i, name in enumerate(names)}
        row = self.judge(pulls=[self.pull(head=head, checks=[ci_run])], runs=[],
                         verdicts=[self.verdict(head)], environments=systems)
        for resume, files in [("skipなしのCI成功", names[:4]), ("指定したOSで全IDが成功", names[4:])]:
            actions = [step["do"] for step in row["next"] if step["resume"] == resume]
            self.assertEqual(len(actions), 1, row["next"])
            for name in files[:3]:
                self.assertIn(name, actions[0])
        linux = next(step["do"] for step in row["next"] if step["resume"] == "skipなしのCI成功")
        self.assertIn("4件", linux)
        self.assertNotIn(names[3], linux)

    def test_stating_another_system_does_not_excuse_the_hosted_check(self):
        name, moved = "tools/test_a.py", self.branch(self.base, {"tools/a.py": "A = 1\n\n"})
        head = self.branch(self.base, {name: FILES[name] + "\n# changed\n"})
        step = lambda **change: self.hosted(head, self.base) | {"steps": {"tools": change}}
        good = {"conclusion": "success", "tests": 1}
        full, skips = step(**good), step(**good, skipped=1)

        def local(system, event="pass"):
            return self.run_row(head, name, ["A.test_a"], events=[["A.test_a", event]], env={"os": system},
                                exit=int(event == "fail"))

        for case, checks, base, extra, ready in [
                ("current", [full], self.base, [], True), ("current, skips", [skips], self.base, [], True),
                ("base moved", [full], moved, [], False), ("base moved, skips", [skips], moved, [], False),
                ("base unknown", [full | {"merged_into": None}], self.base, [], False),
                ("base not fetched", [full | {"merged_into": "1" * 40}], self.base, [], False),
                ("no counts", [step(conclusion="success")], self.base, [], False),
                ("failed", [step(conclusion="failure")], self.base, [], False), ("no run", [], self.base, [], False),
                ("skipped on the hosted system", [full], self.base, [local("Linux", "skip")], False),
                ("that skip is hosted too", [skips], self.base, [local("Linux", "skip")], True),
                ("skipped on a third system", [full], self.base, [local("Darwin", "skip")], True),
                ("passed on both", [full], self.base, [local("Linux")], True),
                ("failed on the hosted system", [full], self.base, [local("Linux", "fail")], False)]:
            given = {"base": base, "pulls": [self.pull(head=head, checks=checks)],
                     "verdicts": [self.verdict(head, base=base)], "environments": {name: ["Windows"]}}
            for runs in ([local("Windows"), *extra], [*extra, local("Windows")]):
                with self.subTest(case=case, first=runs[0]["env"]["os"]):
                    row = self.judge(**given, runs=runs)
                    self.assertEqual(row["ready"], ready, row["next"])
            self.assertFalse(self.judge(**given, runs=extra)["ready"], case)

    def test_record_without_a_time_does_not_undo_a_later_pass(self):
        first = self.branch(self.base, {"app/README.md": "# App\n\nfirst\n"})
        second = self.branch(first, {"app/README.md": "# App\n\nsecond\n"})
        new = self.run_row(self.merged(second, self.one))
        lost, again = self.timed([self.run_row(self.merged(first, self.one), exit=1), new])
        for rows in permutations([lost, again, new]):
            self.assertTrue(self.judge(base=second, runs=list(rows))["ready"])
        self.assertFalse(self.judge(base=second, runs=[lost, new])["ready"])
        reject, good = self.timed([self.verdict(result="reject"), self.verdict()])
        for rows in permutations([reject, good, self.verdict()]):
            self.assertTrue(self.judge(verdicts=list(rows))["ready"])

    def test_test_known_only_to_the_planned_merge_is_required(self):
        head = self.branch(self.base, {"one/test_a.py": "import unittest\n\n\nclass T(unittest.TestCase):\n"
                                                        "    def test_a(self):\n        pass\n"})
        new = "one/test_new.py"
        source = ("import unittest\ntry:\n    import test_a\nexcept ImportError:\n    test_a = None\n\n\n"
                  "class Added(unittest.TestCase):\n    def test_absent(self):\n        self.assertIsNone(test_a)\n")
        base = self.branch(self.base, {new: source})
        given = {"base": base, "pulls": [self.pull(head=head)], "verdicts": [self.verdict(head, base=base)]}
        mine = self.run_row(head, "one/test_a.py", ["T.test_a"])
        row = self.judge(**given, runs=[mine])
        self.assertIn(new, [c["suite"] for c in row["checks"]])
        self.assertFalse(row["ready"])
        merged = self.run_row(self.merged(base, head), new, ["Added.test_absent"])
        self.assertTrue(self.judge(**given, runs=[mine, merged])["ready"])
        self.assertFalse(self.judge(**given, runs=[mine, merged | {
            "exit": 1, "events": [["Added.test_absent", "fail"]]}])["ready"])

    def test_every_pair_of_attempts_follows_one_rule(self):
        """A plain statement of the rule, compared on both trees, both systems and every order."""
        plain = self.branch(self.base, {"app/README.md": "# App\n\nnew\n"})
        touching = self.branch(self.base, {SUITE: CORE + "\n# changed\n"})
        self.repo.git = lru_cache(None)(self.repo.git)
        kinds = {"pass": {}, "fail": {"exit": 1, "events": [[i, "fail"] for i in IDS]},
                 "lost": {"events": [[IDS[0], "pass"]]}, "skip": {"events": [[i, "skip"] for i in IDS]},
                 "dirty": {"clean": False, "exit": 1, "events": [[i, "fail"] for i in IDS]}}
        states = set()
        for base, affected in ((plain, False), (touching, True)):
            pull = check.Pull(self.repo, self.pull(), base)
            trees = {"head": self.run_row()["tree"], "planned": pull.tree}
            row = {(tree, system, kind): self.run_row(tree=trees[tree], env={"os": system}, **change)
                   for tree, system, (kind, change) in product(trees, ("Windows", "Linux"), kinds.items())}
            for wanted in ((), ("Windows",), ("Linux",), ("Windows", "Linux")):
                for keys in (*((key,) for key in row), *product(row, repeat=2)):
                    last = {}
                    for tree, system, kind in keys:
                        if affected and (tree, kind) == ("planned", "pass"):
                            last.pop(("head", system), None)  # Only this can answer a failure from before the change.
                        # A skip settles nothing, so the failure before it still counts.
                        if kind != "dirty" and not (kind == "skip" and last.get((tree, system)) in ("fail", "lost")):
                            last[tree, system] = kind
                    last = {key: kind for key, kind in last.items() if not (affected and key[0] == "head" and kind == "pass")}
                    passed = {system for (_, system), kind in last.items() if kind == "pass"}
                    expected = (passed >= set(wanted) and bool(passed)
                                and not any(kind in ("fail", "lost") or kind == "skip" and (not wanted or system in wanted)
                                            for (_, system), kind in last.items()))
                    runs = self.timed([row[key] for key in keys])
                    got = all(check._check(pull, SUITE, runs, one, set())["state"] == "passed"
                              for one in ([[w] for w in wanted] or [()]))
                    if got != expected:
                        self.fail((affected, wanted, keys, got))
                    states.add((affected, len(wanted), got))
        self.assertEqual(len(states), 12)  # Both answers appear for every tree and requirement.

    def test_hosted_pass_does_not_hide_a_failed_planned_merge(self):
        name, one = "tools/test_a.py", "A.test_a"
        head = self.branch(self.base, {"tools/a.py": "A = 2 - 1\n"})
        moved = self.branch(self.base, {"app/other.py": "OTHER = 2\n"})
        tree = self.repo.merge(moved, head)[0]
        given = {"base": moved, "pulls": [self.pull(head=head, checks=[self.hosted(head, moved)])],
                 "verdicts": [self.verdict(head)]}
        good = self.run_row(head, suite=name, ids=[one])
        self.assertEqual(self.suite(self.judge(**given, runs=[good]), name)["state"], "passed")
        rows = self.timed([good | {"tree": tree, "exit": 1, "events": [[one, "fail"]]}, good])
        for order in permutations(rows):
            self.assertEqual(self.suite(self.judge(**given, runs=list(order)), name)["state"], "failed")

    def test_record_of_an_unknown_commit_stops_nothing_else(self):
        gone = "1" * 40
        planned = self.run_row() | {"commit": gone}
        self.assertTrue(self.judge(runs=[planned])["ready"])  # The tested content decides, not the trial commit.
        self.assertTrue(self.judge(runs=[self.run_row(), planned | {"tree": gone}])["ready"])
        row = self.judge(runs=[planned | {"tree": gone}])
        self.assertEqual((row["ready"], row["checks"][0]["local"]["state"]), (False, "no_record"))
        for case in ({"head": gone}, {"base": gone}):
            with self.subTest(case=case):
                row = self.judge(verdicts=[self.verdict(**case)])
                self.assertEqual((row["ready"], row["review"]["records"][0]["state"]), (False, "version_unknown"))
        other = self.branch(self.base, {"app/other.py": "OTHER = 2\n"})
        report = check.inspect(self.repo, self.snapshot(
            pulls=[self.pull(), self.pull(2, other)], runs=[self.run_row(), self.run_row(other)],
            verdicts=[self.verdict(head=gone), self.verdict(other, pr=2)],
            writers=dict.fromkeys("12", {"families": ["openai"], "complete": True})))
        self.assertEqual([row["ready"] for row in report["pulls"]], [False, True], report["pulls"][1]["next"])

    def test_order_of_delivery_does_not_change_the_result(self):
        failed = self.run_row(events=[[IDS[0], "pass"], [IDS[1], "fail"]], exit=1)
        reject = self.verdict(result="reject", findings=[{"severity": "High", "text": "x"}])
        asked = {"author": "a", "state": "CHANGES_REQUESTED", "commit": self.one}
        approved = asked | {"state": "APPROVED"}
        reviews = lambda rows: {"pulls": [self.pull(reviews={"reviews": rows, "open_threads": 0})]}
        for case, good, bad, given in [
                ("failure", self.run_row(), failed, lambda rows: {"runs": rows}),
                ("rejection", self.verdict(), reject, lambda rows: {"verdicts": rows}),
                ("withdrawal", self.verdict(), self.verdict(result="withdrawn"), lambda rows: {"verdicts": rows}),
                ("change request", approved, asked, reviews)]:
            # The old success arrives late in one of the orders. A newer success still counts in all of them.
            for made, ready in [([good, bad], False), ([bad, good], True), ([good, bad, good], True)]:
                for rows in permutations(self.timed(made)):
                    with self.subTest(case=case, made=len(made), ready=ready, delivered=[r["at"][-8:-6] for r in rows]):
                        row = self.judge(**given(list(rows)))
                        self.assertEqual(row["ready"], ready, row["next"])

    def test_records_without_a_provable_order_are_held_only_when_they_disagree(self):
        failed = self.run_row(events=[[IDS[0], "pass"], [IDS[1], "fail"]], exit=1)
        early, late = (f"2026-12-28T0{hour}:00:00+00:00" for hour in (1, 2))
        for case, good, bad in [("no time on either", {}, {}), ("no time on the success", {}, {"at": late}),
                                ("no time on the other", {"at": late}, {}), ("same time", {"at": late}, {"at": late}),
                                ("no offset", {"at": late[:19]}, {"at": early}),
                                ("same moment, other offset", {"at": "2026-12-28T11:00:00+09:00"}, {"at": late}),
                                ("unreadable", {"at": "yesterday"}, {"at": early})]:
            ended = lambda time: time | {"ended": time["at"]} if time else {}
            for name, rows in [("runs", [self.run_row() | ended(good), failed | ended(bad)]),
                               ("verdicts", [self.verdict() | good, self.verdict(result="withdrawn") | bad]),
                               ("verdicts", [self.verdict() | good, self.verdict(result="reject") | bad])]:
                for given in (rows, rows[::-1]):
                    with self.subTest(case=case, name=name, first=given[0].get("result", given[0].get("exit"))):
                        row = self.judge(**{name: given})
                        self.assertFalse(row["ready"])
                        self.assertIn("食い違う記録の順番を発行元で確認", [step["do"] for step in row["next"]])
        # The same record delivered twice says nothing new.
        self.assertTrue(self.judge(runs=[self.run_row()] * 2, verdicts=[self.verdict()] * 2)["ready"])
        # Only the pull request with the unclear record waits.
        other = self.branch(self.base, {"app/other.py": "OTHER = 2\n"})
        report = check.inspect(self.repo, self.snapshot(
            pulls=[self.pull(), self.pull(2, other)], runs=[self.run_row(), self.run_row(other)],
            verdicts=[self.verdict(), self.verdict(result="withdrawn"), self.verdict(other, pr=2)],
            writers=dict.fromkeys("12", {"families": ["openai"], "complete": True})))
        self.assertEqual([row["ready"] for row in report["pulls"]], [False, True], report["pulls"][1]["next"])

    def test_order_of_systems_does_not_hide_a_failure(self):
        linux = {"env": {"os": "Linux", "runtime": "Python 3"}}
        name = "tools/test_a.py"
        tools = self.branch(self.base, {"tools/a.py": "A = 2 - 1\n"})
        pulls = [self.pull(head=tools, checks=[self.hosted(tools)])]
        for suite, ids, given in [
                (name, ["A.test_a"], {"pulls": pulls, "verdicts": [self.verdict(tools)]}), (SUITE, IDS, {})]:
            head = tools if given else None
            events = [[i, "pass"] for i in ids[1:]]
            failed = self.run_row(head, suite, ids, events=[[ids[0], "fail"], *events], exit=1, **linux)
            for other in ({"clean": False}, {"events": [[ids[0], "skip"], *events]}, {"events": events}, {}):
                rows = [self.run_row(head, suite, ids, **other), failed]
                for runs in (rows, rows[::-1]):
                    with self.subTest(suite=suite, other=other, first=runs[0]["env"]["os"]):
                        row = self.judge(runs=runs, **given)
                        self.assertEqual((self.suite(row, suite)["state"], row["ready"]), ("failed", False))

    def test_order_of_systems_does_not_hide_a_skip_that_counts(self):
        name, ids = "tools/test_a.py", ["A.test_a"]
        tools = self.branch(self.base, {"tools/a.py": "A = 2 - 1\n"})
        hosted = {"pulls": [self.pull(head=tools, checks=[self.hosted(tools)])], "verdicts": [self.verdict(tools)]}
        skip = lambda ids: {"events": [[i, "skip"] for i in ids]}
        for case, suite, windows, linux, wanted, state in [
                ("hosted system", name, skip(ids), skip(ids), [], "skipped"),
                ("required and hosted system", name, {}, skip(ids), ["Linux"], "skipped"),
                ("one of two required", name, {}, skip(ids), ["Linux", "Windows"], "skipped"),
                ("required system", SUITE, {}, skip(IDS), ["Linux"], "skipped"),
                ("stale state of another system", name, {"clean": False}, skip(ids), ["Linux"], "skipped"),
                ("another system only", name, skip(ids), {}, ["Linux"], "passed")]:
            head, tests, given = (tools, ids, hosted) if suite == name else (self.one, IDS, {})
            rows = [self.run_row(head, suite, tests, **windows),
                    self.run_row(head, suite, tests, **linux, env={"os": "Linux", "runtime": "Python 3"})]
            for runs in (rows, rows[::-1]):
                with self.subTest(case=case, first=runs[0]["env"]["os"]):
                    row = self.judge(runs=runs, environments={suite: wanted}, **given)
                    self.assertEqual((self.suite(row, suite)["local"]["state"], row["ready"]),
                                     (state, state == "passed"), row["next"])

    def test_hosted_pass_does_not_hide_a_removed_test_or_a_known_gap(self):
        name = "tools/test_a.py"
        two = FILES[name] + "\n    def test_b(self):\n        self.assertTrue(a.A)\n"
        ids = ["A.test_a", "A.test_b"]
        base = self.branch(self.base, {name: two})
        cut = self.branch(base, {name: FILES[name]})
        self.git("checkout", "-q", "--detach", base)
        (self.root / name).unlink()
        gone = self.commit({"tools/test_b.py": FILES[name]})
        kept = self.branch(base, {"tools/a.py": "A = 2 - 1\n"})
        local = lambda head, **extra: [self.run_row(head, name, ids, **extra)]
        skip = {"events": [[ids[0], "pass"], [ids[1], "skip"]]}
        linux = {"env": {"os": "Linux", "runtime": "Python 3"}}
        for case, head, runs, removals, ready in [
                ("one test removed", cut, [], [], False),
                ("another one accepted", cut, [], ids[:1], False),
                ("removal accepted", cut, [], ids[1:], True),
                ("local run lacks it", cut, [self.run_row(cut, name, ids[:1])], [], False),
                ("local run lacks it, accepted", cut, [self.run_row(cut, name, ids[:1])], ids[1:], True),
                ("suite removed", gone, [], [], False),
                ("suite removal partly accepted", gone, [], ids[:1], False),
                ("suite removal accepted", gone, [], ids, True),
                ("nothing removed", kept, [], [], True),
                ("local result lost", kept, local(kept, events=[[ids[0], "pass"]]), [], False),
                ("skipped on the hosted system", kept, local(kept, **skip | linux), [], False),
                ("skipped only on another system", kept, local(kept, **skip), [], True)]:
            with self.subTest(case=case):
                row = self.judge(base=base, runs=runs, pulls=[self.pull(head=head, checks=[self.hosted(head, base)])],
                                 verdicts=[self.verdict(head, base=base, removals=named(removals, name))])
                self.assertEqual(row["ready"], ready, row["next"])
        row = self.judge(base=base, runs=[], pulls=[self.pull(head=gone, checks=[self.hosted(gone, base)])],
                         verdicts=[self.verdict(gone, base=base)])
        self.assertEqual(self.suite(row, name)["removed"], named(ids, name))
        self.assertIn("消えた試験", row["next"][0]["do"] + row["next"][1]["do"])

    def test_draft_waits_for_its_author(self):
        row = self.judge(pulls=[self.pull(draft=True)])
        self.assertFalse(row["ready"])
        self.assertEqual([step["do"] for step in row["next"]], ["Draftを解除"])

    def test_planned_merge_is_compared_with_the_tests_of_its_base(self):
        moved = self.branch(self.base, {SUITE: CORE + "\n    def test_three(self):\n        self.assertTrue(core)\n"})
        tree, ids = self.repo.merge(moved, self.one)[0], [*IDS, "Core.test_three"]
        local = lambda **run: self.suite(self.judge(base=moved, runs=[self.run_row(tree=tree, **run)]))["local"]
        self.assertEqual(local(ids=ids)["state"], "passed")
        for missing in ids:  # The test added by the base is required as well.
            self.assertEqual(local(ids=[i for i in ids if i != missing])["state"], "incomplete")

    def test_new_suite_of_the_base_is_not_taken_for_an_accepted_removal(self):
        name, one = "app/test_new.py", "New.test_new"
        moved = self.branch(self.base, {name: "import unittest\nimport core\n\n\nclass New(unittest.TestCase):\n"
                                              "    def test_new(self):\n        self.assertEqual(core.value(), 1)\n"})
        self.assertEqual(self.suite(self.judge(base=moved), name)["local"]["state"], "no_record")
        run = self.run_row(suite=name, ids=[one], tree=self.repo.merge(moved, self.one)[0])
        self.assertEqual(self.suite(self.judge(base=moved, runs=[run]), name)["local"]["state"], "passed")

    def test_broken_record_holds_only_its_own_pull(self):
        other = self.branch(self.base, {"app/other.py": "OTHER = 2\n"})

        def ready(verdicts=(), runs=(), writers=None):
            known = {"families": ["openai"], "complete": True}
            report = check.inspect(self.repo, self.snapshot(
                pulls=[self.pull(), self.pull(2, other)], runs=[self.run_row(), self.run_row(other), *runs],
                verdicts=[*verdicts, self.verdict(other, pr=2)], writers={"1": writers or known, "2": known}))
            return [row["ready"] for row in report["pulls"]]

        self.assertEqual(ready([self.verdict()]), [True, True])
        reject = {"result": "reject", "head": "1" * 40, "findings": [{"severity": "High", "text": "x"}]}
        blank = [{key: value} for key in ("family", "head", "base", "source") for value in (None, "", " \t", 1)]
        for change in (*blank, {"result": "ok"}, {"findings": None}, {"findings": [{"severity": None}]},
                       {"findings": [{"severity": " "}]}, {"removals": None}, {"removals": "Core.test_one"},
                       {"removals": [None]}, {"pr": "1"}, {"pr": " #1 "}, {"pr": "1", **reject}, reject):
            with self.subTest(change=change):
                self.assertEqual(ready([self.verdict() | change]), [False, True])
                self.assertEqual(ready([self.verdict(), self.verdict() | change]), [False, True])
        # Nothing shows which pull request this decision is about, so it is not dropped in silence.
        for row in (self.verdict(pr=None), self.verdict(pr="x"), self.verdict(pr=True), None, {}):
            with self.subTest(row=row):
                self.assertEqual(ready([self.verdict(), row]), [False, False])
        self.assertEqual(ready([self.verdict(), self.verdict(pr=3, **reject)]), [True, True])
        for names in (["openai", " "], ["openai", None], [""], "openai", None, []):
            with self.subTest(writers=names):
                self.assertEqual(ready([self.verdict()], writers={"families": names, "complete": True}), [False, True])
        for change in ({"env": None}, {"env": {}}, {"events": None}, {"events": [["x"]]}, {"selected": None},
                       {"exit": None}, {"attempt": None}, {"suite": None}, {"commit": None}, {"parents": [None]},
                       {"parents": "x"}, {"clean": None}, {"clean": "true"}, {"clean": 1}):
            with self.subTest(run=change):
                self.assertEqual(ready([self.verdict()], [self.run_row(**change)]), [False, True])

    def test_dynamic_names_do_not_hide_a_removed_test(self):
        text = CORE.partition("    def test_two")[0].rstrip() + "\n\n\nsetattr(Core, 'test_' + 'x', lambda self: None)\n"
        head = self.branch(self.base, {SUITE: text})
        given = {"pulls": [self.pull(head=head)], "runs": [self.run_row(head, ids=[IDS[0], "Core.test_x"])]}
        real = check.declarations

        def unreadable(path, source):
            if "setattr" in source:
                raise ValueError("dynamic")
            return real(path, source)

        with mock.patch.object(check, "declarations", unreadable):
            row = self.judge(**given, verdicts=[self.verdict(head)])
            self.assertEqual(self.suite(row)["local"]["detail"]["missing_selection"], IDS[1:])
            self.assertFalse(row["ready"])
            self.assertTrue(self.judge(**given, verdicts=[self.verdict(head, removals=named(IDS[1:]))])["ready"])
            # An accepted ID that ran after all counts with the result it had.
            for state, code in (("pass", 0), ("skip", 0), ("fail", 1)):
                with self.subTest(state=state):
                    given["runs"] = [self.run_row(head, events=[[IDS[0], "pass"], [IDS[1], state]], exit=code)]
                    row = self.judge(**given, verdicts=[self.verdict(head, removals=named(IDS[1:]))])
                    self.assertEqual(row["ready"], state == "pass", row["next"])

    def test_names_made_in_a_loop_are_not_surplus(self):
        suite = "app/loop.test.mjs"
        source = ['test("plain", () => {});', 'for (const k of ["a", "b"]) test("made " + k, () => {});']
        head = self.branch(self.one, {suite: "\n".join(source)})

        def judge(ids):
            return self.judge(pulls=[self.pull(head=head)], verdicts=[self.verdict(head)],
                              runs=[self.run_row(head), self.run_row(head, suite, ids)])
        row = judge(["plain", "made a", "made b"])
        self.assertTrue(row["ready"], row["next"])
        self.assertIn(suite, [c["suite"] for c in row["checks"] if c.get("local", {}).get("ids") == "実行側の一覧だけ"])
        self.assertFalse(judge(["made a", "made b"])["ready"])  # The readable name is still required.
        source[1] = source[1].replace(") test(", ")\n    test(")
        head = self.branch(self.one, {suite: "\n".join(source)})
        self.assertTrue(judge(["plain", "made a", "made b"])["ready"])
        self.assertFalse(judge(["made a", "made b"])["ready"])

    def test_unreadable_declarations_are_reported(self):
        head = self.branch(self.base, {SUITE: "import unittest\nimport core\n"})
        report = check.inspect(self.repo, self.snapshot(pulls=[self.pull(head=head)], runs=[self.run_row(head)]))
        self.assertIsNone(self.suite(report["pulls"][0])["declared"])
        self.assertIn("試験IDの宣言を読めない " + SUITE, "\n".join(check.lines(report)))

    def test_unknown_impact_returns_to_every_test(self):
        head = self.branch(self.base, {"data/unknown.bin": "y\n"})
        row = self.judge(pulls=[self.pull(head=head)])
        self.assertEqual({c["suite"] for c in row["checks"]}, {SUITE, "tools/test_a.py", check.DOCS})

    def test_prose_reaches_its_reader_but_not_every_import(self):
        base = self.branch(self.base, {
            "app/reader.py": "NAME = 'README.md'\n", "app/far.py": "import reader\n",
            "app/test_reader.py": "import reader\n", "app/test_far.py": "import far\n"})
        for path, suites in [("app/README.md", {check.DOCS, "app/test_reader.py"}),
                             ("app/reader.py", {"app/test_reader.py", "app/test_far.py"})]:
            with self.subTest(path=path):
                self.assertEqual(set(check.needed(self.repo, [path], base)), suites)

    def test_hosted_result_needs_the_same_version_and_readable_counts(self):
        name = "tools/test_a.py"
        tools = self.branch(self.base, {"tools/a.py": "A = 2 - 1\n"})
        moved = self.branch(self.base, {name: FILES[name] + "# new\n"})

        def hosted(step=None, **extra):
            return {"run": 1, "attempt": 1, "head": tools, "merged_into": self.base, "env": {"os": "Linux"},
                    "steps": {"tools": step or {"conclusion": "success", "tests": 1}}} | extra

        failure = {"conclusion": "failure"}
        for case, checks, base, state in [
                ("passed", [hosted()], self.base, "passed"),
                ("no run", [], self.base, "no_record"),
                ("fetch failed", {"error": "HTTP 503"}, self.base, "unavailable"),
                ("never fetched", None, self.base, "unavailable"),
                ("other head", [hosted(head=self.one)], self.base, "old_version"),
                ("run number is no number", [hosted(run=True)], self.base, "unavailable"),
                ("attempt is no number", [hosted(), hosted(attempt=True, **failure)], self.base, "unavailable"),
                ("unknown base", [hosted(merged_into=None)], self.base, "unavailable"),
                ("older base", [hosted()], moved, "stale"),
                ("failed", [hosted(failure)], self.base, "failed"),
                ("cancelled", [hosted({"conclusion": "cancelled"})], self.base, "not_run"),
                ("no counts", [hosted({"conclusion": "success"})], self.base, "unavailable"),
                ("skips", [hosted({"conclusion": "success", "tests": 1, "skipped": 1})], self.base, "skipped"),
                ("retry failed", [hosted(), hosted(failure, attempt=2)], self.base, "failed"),
                ("old attempt arrived last", [hosted(failure, attempt=2), hosted()], self.base, "failed"),
                ("retry passed", [hosted(attempt=2), hosted(failure)], self.base, "passed"),
                ("old run arrived last", [hosted(failure, run=2), hosted(attempt=2)], self.base, "failed"),
                ("one attempt, two results", [hosted(), hosted(failure)], self.base, "unavailable"),
                ("same record twice", [hosted(), hosted()], self.base, "passed"),
                ("no attempt number", [hosted(attempt=None), hosted(failure)], self.base, "unavailable"),
                ("base not fetched", [hosted(merged_into="1" * 40)], self.base, "unavailable")]:
            with self.subTest(case=case):
                row = self.judge(base=base, pulls=[self.pull(head=tools, checks=checks)], runs=[],
                                 verdicts=[self.verdict(tools)])
                self.assertEqual(self.suite(row, name)["ci"]["state"], state)
                self.assertEqual(row["ready"], state == "passed")
        # A local pass cannot replace a hosted check that should have run, or hide its failure.
        for checks in ([], [hosted(failure)]):
            row = self.judge(pulls=[self.pull(head=tools, checks=checks)], verdicts=[self.verdict(tools)],
                             runs=[self.run_row(tools, name, ["A.test_a"])])
            self.assertEqual(self.suite(row, name)["local"]["state"], "passed")
            self.assertFalse(row["ready"])
        # Nor one that skipped something, unless the required system is stated as another one.
        skips = hosted({"conclusion": "success", "tests": 1, "skipped": 1})
        for systems, event, ready in [([], "pass", False), (["Linux"], "pass", False),
                                      (["Windows"], "pass", True), (["Windows"], "skip", False)]:
            with self.subTest(systems=systems, event=event):
                run = self.run_row(tools, name, ["A.test_a"], events=[["A.test_a", event]])
                row = self.judge(pulls=[self.pull(head=tools, checks=[skips])], verdicts=[self.verdict(tools)],
                                 runs=[run], environments={name: systems})
                self.assertEqual(row["ready"], ready, row["next"])
        # Every stated system needs its own result.
        both = {name: ["Linux", "Windows"]}
        for runs, ready in [([], False), ([self.run_row(tools, name, ["A.test_a"])], True)]:
            with self.subTest(runs=len(runs)):
                row = self.judge(pulls=[self.pull(head=tools, checks=[hosted()])], runs=runs,
                                 verdicts=[self.verdict(tools)], environments=both)
                self.assertEqual(row["ready"], ready, row["next"])
        changed = self.branch(tools, {check.WORKFLOW: "name: other\n"})
        row = self.judge(pulls=[self.pull(head=changed, checks=[hosted(head=changed)])])
        self.assertEqual(self.suite(row, name)["ci"]["state"], "unavailable")

    def test_only_an_outside_family_can_decide(self):
        known = {"families": ["openai"], "complete": True}
        for case, writers, verdict, state in [
                ("contributor", known, {"family": "openai"}, "assist"),
                ("subtask joined later", known | {"families": ["openai", "gemini"]}, {}, "assist"),
                ("history incomplete", known | {"complete": False}, {}, "independence_unknown"),
                ("history absent", None, {}, "independence_unknown"),
                ("unverified report", known, {"verified": False}, "unverified_source"),
                ("withdrawn", known, {"result": "withdrawn"}, "withdrawn"),
                ("contributor's old version", known, {"family": "openai", "head": self.base}, "old_version")]:
            with self.subTest(case=case):
                row = self.judge(writers={"1": writers}, verdicts=[self.verdict(**verdict)])
                self.assertEqual(row["review"]["records"][0]["state"], state)
                self.assertFalse(row["ready"])
        self.assertEqual(self.judge(verdicts=[])["next"][-1]["who"], "anthropic・gemini")

    def test_finding_stays_open_until_its_reviewer_passes_the_current_head(self):
        finding = {"severity": "High", "text": "x"}
        old = self.verdict(self.base, result="reject", findings=[finding])
        other = self.verdict(family="anthropic")
        for case, verdicts, ready in [
                ("another family passed", [old, other], False),
                ("only the old objection", [old], False),
                ("same family passed later", [old, self.verdict()], True),
                ("pass with a High", [self.verdict(findings=[finding])], False),
                ("pass with a Low", [self.verdict(findings=[finding | {"severity": "Low"}])], True),
                ("reject without a reason", [other, self.verdict(result="reject")], False),
                ("reject with a Low", [other, self.verdict(result="reject", findings=[
                    finding | {"severity": "Low"}])], False),
                ("reject marked as resolved", [other, self.verdict(result="reject", findings=[
                    finding | {"state": "resolved"}])], False),
                ("reject in lower case", [other, self.verdict(result="reject", findings=[
                    finding | {"severity": "high"}])], False),
                ("such a reject, then its own pass", [other, self.verdict(result="reject", findings=[
                    finding | {"severity": "high", "state": "resolved"}]), self.verdict()], True),
                ("pass with a high", [self.verdict(findings=[finding | {"severity": " high"}])], False),
                ("pass with a low", [self.verdict(findings=[finding | {"severity": "low"}])], True),
                ("pass with a resolved High", [self.verdict(findings=[finding | {"state": "resolved"}])], True),
                ("then an unverified pass", [other, self.verdict(result="reject"), self.verdict(verified=False)], False),
                ("then a verified pass", [other, self.verdict(result="reject"), self.verdict()], True),
                ("reject after its own pass", [other, self.verdict(), self.verdict(result="reject")], False),
                ("unverified High after a pass", [self.verdict(), self.verdict(
                    verified=False, result="reject", findings=[finding])], False),
                ("unverified pass after a pass", [self.verdict(), self.verdict(verified=False)], True),
                ("contributor's High", [self.verdict(family="openai", result="reject", findings=[finding]), other], False),
                ("contributor confirmed the fix", [self.verdict(self.base, family="openai", result="reject", findings=[
                    finding]), self.verdict(family="openai"), other], True),
                ("contributor alone", [self.verdict(family="openai")], False),
                ("contributor in capitals", [self.verdict(family="OpenAI ")], False)]:
            with self.subTest(case=case):
                self.assertEqual(self.judge(verdicts=self.timed(verdicts))["ready"], ready)
        for reviews in ({"error": "HTTP 503"}, {"reviews": [], "open_threads": 1},
                        {"reviews": [{"author": "a", "state": "CHANGES_REQUESTED", "commit": self.one}],
                         "open_threads": 0}):
            with self.subTest(reviews=reviews):
                self.assertFalse(self.judge(pulls=[self.pull(reviews=reviews)])["ready"])

    def test_pair_conflict_names_both_places_and_stops_only_its_pull(self):
        text = FILES["app/README.md"]
        left, right = (self.branch(self.base, {"app/README.md": text.replace("base", side)})
                       for side in ("left", "right"))
        report = check.inspect(self.repo, self.snapshot(
            pulls=[self.pull(1, left), self.pull(2, right), self.pull(3)], order=[3, 1, 2],
            writers={"3": {"families": ["openai"], "complete": True}}, verdicts=[self.verdict(pr=3)]))
        one, _, free = report["pulls"]
        clash, = one["conflicts"]["open"]
        place, = clash["files"][0]["places"]
        self.assertEqual((clash["with"], place["after"], place["ours"], place["theirs"]),
                         (2, "## Notes", "left", "right"))
        self.assertEqual(["conflicts" in s for s in report["order"]], [False, False, True])
        self.assertTrue(free["ready"], free["next"])
        self.assertEqual(one["stop"], ["#1 の合流"])
        self.git("checkout", "-q", "--detach", right)
        self.git("merge", "-q", "-s", "ours", left)
        solved = check.inspect(self.repo, self.snapshot(
            pulls=[self.pull(1, left), self.pull(2, self.git("rev-parse", "HEAD"))]))
        self.assertEqual(["conflicts" in s for s in solved["order"]], [False, False])

    def test_planned_conflict_holds_the_later_pull_and_nothing_after_it(self):
        text = FILES["app/README.md"]
        left, right = (self.branch(self.base, {"app/README.md": text.replace("base", side)})
                       for side in ("left", "right"))
        heads = {1: left, 2: right, 3: self.one}
        docs = [self.run_row(head, check.DOCS, [], exit=0) for head in (left, right)]
        known = {"families": ["openai"], "complete": True}
        design = lambda head: [{"run": 1, "attempt": 1, "head": head, "merged_into": self.base, "env": {"os": "Linux"},
                                "steps": {"design": {"conclusion": "success"}}}]
        given = {"pulls": [self.pull(n, head, checks=design(head)) for n, head in heads.items()],
                 "writers": dict.fromkeys("123", known), "runs": [self.run_row(), *docs],
                 "verdicts": [self.verdict(head, pr=n) for n, head in heads.items()]}
        for order, ready in [([1, 2, 3], [True, False, True]), ([2, 1, 3], [False, True, True])]:
            with self.subTest(order=order):
                report = check.inspect(self.repo, self.snapshot(**given, order=order))
                self.assertEqual([row["ready"] for row in report["pulls"]], ready)
                held = report["pulls"][order[1] - 1]
                self.assertEqual(held["planned"]["conflicts"], ["app/README.md"])
                self.assertIn("先に入るPRとの競合", held["next"][0]["do"])
                self.assertIn("tree", report["order"][2])
                self.assertEqual(report["order"][2]["after"], report["order"][0]["tree"])

    def together(self):
        """Pulls that pass alone. The test that the first one adds fails on what the second one changes."""
        added = "app/test_added.py"
        one = self.branch(self.base, {added: "import unittest\nimport other\n\n\nclass Added(unittest.TestCase):\n"
                                             "    def test_added(self):\n        self.assertEqual(other.OTHER, 1)\n"})
        two = self.branch(self.base, {"app/other.py": "OTHER = 2\n", SUITE: CORE + "\n# two\n"})
        three = self.branch(self.base, {"app/third.py": "THIRD = 3\n", "app/test_third.py":
                                        "import unittest\nimport third\n\n\nclass Third(unittest.TestCase):\n"
                                        "    def test_third(self):\n        self.assertEqual(third.THIRD, 3)\n"})
        heads = {1: one, 2: two, 3: three}
        known = {"families": ["openai"], "complete": True}
        given = {"pulls": [self.pull(n, head) for n, head in heads.items()], "writers": dict.fromkeys("123", known),
                 "verdicts": [self.verdict(head, pr=n) for n, head in heads.items()]}
        alone = [self.run_row(one, added, ["Added.test_added"]), self.run_row(two),
                 self.run_row(three, "app/test_third.py", ["Third.test_third"])]
        return added, heads, given, alone

    def mixed(self, *heads):
        """The planned merge of these versions, as another clone records it. Its commits are not known here."""
        top = self.base
        for head in heads:
            tree = self.repo.merge(top, head)[0]
            top = self.repo.join(tree, top, head)
        return {"tree": tree, "commit": "c" * 40, "parents": ["d" * 40, heads[-1]]}

    def test_failure_together_with_an_earlier_pull_holds_the_later_one(self):
        # Contributed by an external review: the later pull's own planned merge does not have the test.
        added, heads, given, alone = self.together()
        fail = {"events": [["Added.test_added", "fail"]], "exit": 1}
        run = lambda mix, **extra: self.run_row(self.base, added, ["Added.test_added"], **mix | extra)
        ready = lambda runs, order: [row["ready"] for row in check.inspect(
            self.repo, self.snapshot(**given, runs=runs, order=order))["pulls"]]
        self.assertEqual(ready(alone, [1, 2, 3]), [True, True, True])
        both, whole = self.mixed(heads[1], heads[2]), self.mixed(heads[1], heads[3], heads[2])
        for case, mix, order, expected in [
                ("in this order", both, [1, 2, 3], [True, False, True]),
                ("the other way round", both, [2, 1, 3], [False, True, True]),
                ("another one in between", both, [1, 3, 2], [True, False, True]),
                ("in between, the other way round", both, [2, 3, 1], [False, True, True]),
                ("all of them", whole, [1, 3, 2], [True, False, True]),
                ("all of them, an unrelated one last", whole, [1, 2, 3], [True, False, True])]:
            for bad in (fail, {"events": []}, {"exit": "?"}):
                with self.subTest(case=case, bad=bad):
                    self.assertEqual(ready([*alone, run(mix, **bad)], order), expected)
                    self.assertEqual(ready([run(mix, **bad), *alone], order), expected)
        report = check.inspect(self.repo, self.snapshot(**given, runs=[*alone, run(both, **fail)], order=[1, 2, 3]))
        held = report["pulls"][1]
        self.assertEqual([(row["suite"], row["state"]) for row in held["together"]], [(added, "failed")])
        self.assertIn(added, held["next"][0]["do"])
        self.assertIn("ほかのPRと合わせると", "\n".join(check.lines(report)))

    def test_result_together_does_not_count_again_for_an_earlier_pull(self):
        # Contributed by a comparison: the parents can name the earlier pull, or both of them.
        added, heads, given, alone = self.together()
        ready = lambda runs, order: [row["ready"] for row in check.inspect(
            self.repo, self.snapshot(**given, runs=[*alone, *runs], order=order))["pulls"]]
        both = self.mixed(heads[1], heads[2])
        for parents in (["d" * 40, heads[1]], ["d" * 40, heads[2]], [self.base, heads[1], heads[2]]):
            for order in ([1, 2, 3], [1, 3, 2], [3, 1, 2]):
                run = lambda state, exit=0: self.run_row(self.base, added, ["Added.test_added"], **both | {
                    "parents": parents, "events": [["Added.test_added", state]] if state else [], "exit": exit})
                with self.subTest(parents=parents, order=order):
                    for bad, ends in ((run("fail", 1), True), (run(None), True), (run("pass", "?"), False)):
                        self.assertEqual(ready([bad], order), [True, False, True])
                        # Nothing shows what an unreadable record would have said, so a later pass does not end it.
                        self.assertEqual(ready(self.timed([bad, run("pass")]), order), [True, ends, True])
                    self.assertEqual(ready([run("skip")], order), [True, True, True])
        # Without the content, nothing shows that the earlier pull is not the reason.
        lost = self.run_row(self.base, added, ["Added.test_added"], tree="e" * 40, commit="c" * 40,
                            parents=["d" * 40, heads[1], heads[2]], events=[["Added.test_added", "fail"]], exit=1)
        self.assertEqual(ready([lost], [1, 2, 3]), [False, False, True])

    def test_failure_together_ends_with_a_later_pass_of_the_planned_content(self):
        added, heads, given, alone = self.together()
        run = lambda mix, **extra: self.run_row(self.base, added, ["Added.test_added"], **mix | extra)
        fail = {"events": [["Added.test_added", "fail"]], "exit": 1}
        skip = {"events": [["Added.test_added", "skip"]]}
        linux = {"env": {"os": "Linux", "runtime": "Python 3"}}
        both, plan = self.mixed(heads[1], heads[2]), self.mixed(heads[1], heads[3], heads[2])
        first = run(both, **fail)
        for case, then, order, expected in [
                ("same content", run(both), [1, 2, 3], True),
                ("present plan", run(plan), [1, 3, 2], True),
                ("only a skip", run(both, **skip), [1, 2, 3], False),
                ("other system", run(both, **linux), [1, 2, 3], False),
                ("dirty", run(both, clean=False), [1, 2, 3], False),
                ("the later one alone", self.run_row(heads[2]), [1, 2, 3], False),
                ("the earlier one alone", alone[0], [1, 2, 3], False),
                ("a later step of the plan", run(plan), [1, 2, 3], False)]:
            for rows in permutations(self.timed([first, then])):
                with self.subTest(case=case, first=rows[0]["at"]):
                    report = check.inspect(self.repo, self.snapshot(**given, runs=[*alone, *rows], order=order))
                    self.assertEqual([row["ready"] for row in report["pulls"]], [True, expected, True])
        # A later run that leaves out some of the tests does not show that they pass.
        broken = self.run_row(self.base, **both | {"events": [[IDS[0], "pass"], [IDS[1], "fail"]], "exit": 1})
        for mix, order in ((both, [1, 2, 3]), (plan, [1, 3, 2])):
            for ids in (IDS[:1], IDS):
                with self.subTest(order=order, ids=ids):
                    rows = self.timed([broken, self.run_row(self.base, ids=ids, **mix)])
                    row = self.judge(2, **given, runs=[*alone, *rows], order=order)
                    self.assertEqual(row["together"] == [], ids == IDS)
        # A skip alone is no failure, and nothing is held for a test that no open pull adds any more.
        self.assertTrue(self.judge(2, **given, runs=[*alone, run(both, **skip)])["ready"])
        rest = given | {"pulls": given["pulls"][1:], "verdicts": given["verdicts"][1:]}
        self.assertTrue(self.judge(2, **rest, runs=[*alone, first])["ready"])

    def test_together_needs_every_test_and_ignores_what_no_pull_can_affect(self):
        added, heads, given, alone = self.together()
        pair = ["Added.test_added", "Added.test_more"]
        both = self.mixed(heads[1], heads[2])
        bad = self.run_row(self.base, added, pair, **both | {"events": [[pair[0], "pass"], [pair[1], "fail"]], "exit": 1})
        for ids, expected in ((pair[:1], False), (pair, True)):
            with self.subTest(ids=ids):
                runs = self.timed([bad, self.run_row(self.base, added, ids, **both)])
                self.assertEqual(self.judge(2, **given, runs=[*alone, *runs])["ready"], expected)
        # A test that also fails on the base says nothing about these two.
        other = self.branch(self.base, {"far/test_far.py": "import unittest\n"})
        pulls = [self.pull(n, head) for n, head in heads.items()]
        far = self.run_row(self.base, "far/test_far.py", ["Far.test_far"], **self.mixed(other, heads[1], heads[2]) | {
            "events": [["Far.test_far", "fail"]], "exit": 1})
        rows = check.inspect(self.repo, self.snapshot(base=other, pulls=pulls, runs=[far]))["pulls"]
        self.assertEqual([row["together"] for row in rows], [[], [], []])

    def test_failure_on_a_mix_that_cannot_be_rebuilt_holds_the_pull_it_names(self):
        added, heads, given, alone = self.together()
        unknown = {"tree": "e" * 40, "commit": "c" * 40, "parents": ["d" * 40, heads[2]]}
        bad = self.run_row(self.base, added, ["Added.test_added"], **unknown | {
            "events": [["Added.test_added", "fail"]], "exit": 1})
        good = self.run_row(self.base, added, ["Added.test_added"], **self.mixed(heads[1], heads[2]))
        ready = lambda runs: [row["ready"] for row in check.inspect(
            self.repo, self.snapshot(**given, runs=[*alone, *runs]))["pulls"]]
        self.assertEqual(ready([bad]), [True, False, True])
        self.assertEqual(ready(self.timed([bad, good])), [True, True, True])
        self.assertEqual(ready(self.timed([good, bad])), [True, False, True])

    def test_failure_on_a_mix_that_cannot_be_rebuilt_holds_every_pull_it_names(self):
        # Contributed by a comparison: the planned merge of the first one does not have the test yet.
        added, heads, given, alone = self.together()
        row = lambda **extra: self.run_row(self.base, added, ["Added.test_added"], tree="e" * 40, commit="c" * 40,
                                           parents=[self.base, heads[1], heads[2]], **extra)
        bad = row(events=[["Added.test_added", "fail"]], exit=1)
        for order in ([1, 2, 3], [2, 1, 3], [3, 2, 1], [2, 3, 1]):
            for runs, expected in [([*alone, bad], False), ([bad, *alone], False), (self.timed([bad, row()]), True),
                                   (self.timed([row(), bad]), False)]:
                with self.subTest(order=order, runs=len(runs), expected=expected):
                    rows = runs if len(runs) > 2 else [*alone, *runs]
                    report = check.inspect(self.repo, self.snapshot(**given, runs=rows, order=order))
                    self.assertEqual({p["pr"]: p["ready"] for p in report["pulls"]}, {1: expected, 2: expected, 3: True})

    def test_skip_on_a_mix_that_cannot_be_rebuilt_holds_no_pull(self):
        # Contributed by a comparison. A failure before the skip still counts.
        added, heads, given, alone = self.together()
        for parents in (["d" * 40, heads[1]], ["d" * 40, heads[2]], [self.base, heads[1], heads[2]]):
            for name, ids in ((added, ["Added.test_added"]), (SUITE, IDS[:1])):
                row = lambda state, exit=0: self.run_row(self.base, name, ids, tree="e" * 40, commit="c" * 40,
                                                         parents=parents, events=[[ids[0], state]], exit=exit)
                for order in ([1, 2, 3], [2, 1, 3]):
                    for runs, held in [([row("skip")], False), (self.timed([row("fail", 1), row("skip")]), True)]:
                        for rows in ([*alone, *runs], [*runs, *alone]):
                            with self.subTest(parents=parents, name=name, order=order, held=held):
                                report = check.inspect(self.repo, self.snapshot(**given, runs=rows, order=order))
                                # The first one cannot affect the other suite.
                                reach = heads[2] in parents or name == added
                                self.assertEqual({p["pr"]: p["ready"] for p in report["pulls"]}, {
                                    n: not (held and reach and head in parents) for n, head in heads.items()})

    def test_part_of_the_tests_does_not_end_a_failure_together(self):
        # Contributed by an independent review.
        _, heads, given, alone = self.together()
        added, two = "app/test_added.py", ["Added.test_one", "Added.test_two"]
        text = ("import unittest\nimport other\nimport shared\n\n\nclass Added(shared.Shared, unittest.TestCase):\n"
                "    def test_one(self):\n        self.assertTrue(other.OTHER)\n\n"
                "    def test_two(self):\n        self.assertEqual(other.OTHER, 1)\n")
        # Only the runner knows the inherited test.
        one = self.branch(self.base, {added: text, "app/shared.py":
                                      "class Shared:\n    def test_shared(self):\n        pass\n"})
        given = given | {"pulls": [self.pull(1, one), *given["pulls"][1:]],
                         "verdicts": [self.verdict(one, pr=1), *given["verdicts"][1:]]}
        every = [*two, "Added.test_shared"]
        alone = [self.run_row(one, added, every), *alone[1:]]
        both, plan = self.mixed(one, heads[2]), self.mixed(one, heads[3], heads[2])
        run = lambda mix, ids, **extra: self.run_row(self.base, added, ids, **mix | extra)
        crash = run(both, [], exit=1)
        fail = run(both, two[:1], events=[[two[0], "fail"]], exit=1)
        shared = run(both, every, events=[*([i, "pass"] for i in two), [every[2], "fail"]], exit=1)
        for bad, ids, ends in [(crash, two[:1], False), (crash, two, True), (fail, two[:1], False), (fail, two, True),
                               (shared, two, False), (shared, every, True)]:
            for mix, order in ((both, [1, 2, 3]), (plan, [1, 3, 2])):
                with self.subTest(bad=bad["selected"], ids=ids, order=order):
                    rows = self.timed([bad, run(mix, ids)])
                    self.assertEqual(self.judge(2, **given, runs=[*alone, *rows], order=order)["ready"], ends)
        # Without a failure, a part is no reason to wait. A later skip of a part does not undo a full pass.
        skip = run(both, two[:1], events=[[two[0], "skip"]])
        for rows in ([run(both, two[:1])], [skip], self.timed([fail, run(both, every), skip])):
            self.assertTrue(self.judge(2, **given, runs=[*alone, *rows])["ready"])
        # The plan does not have to show a declared test that a pull request in between removes.
        less = text.partition("    def test_two")[0].rstrip() + "\n"
        third = self.branch(one, {added: less})
        accepted = self.verdict(third, pr=3, removals=named(two[1:], added))
        given["pulls"], given["verdicts"] = [*given["pulls"][:2], self.pull(3, third)], [*given["verdicts"][:2], accepted]
        rows = self.timed([run(both, every, events=[[two[0], "pass"], [two[1], "fail"], [every[2], "pass"]], exit=1),
                           run(self.mixed(one, third, heads[2]), [two[0], every[2]])])
        self.assertEqual(self.judge(2, **given, runs=[*alone, *rows], order=[1, 3, 2])["together"], [])

    def test_own_suite_together_follows_the_same_rules(self):
        # Contributed by an independent review: the later pull's own test can fail only on the mix.
        _, heads, given, alone = self.together()
        both, plan = self.mixed(heads[1], heads[2]), self.mixed(heads[1], heads[3], heads[2])
        real = {"commit": self.repo.join(both["tree"], heads[1], heads[2]),
                "tree": both["tree"], "parents": [heads[1], heads[2]]}
        run = lambda content, state="pass": self.run_row(self.base, **content | {
            "events": [[i, state] for i in IDS], "exit": int(state == "fail")})
        for mix in (both, real):
            for rows, order, expected in [([run(mix, "fail")], [1, 3, 2], False), ([run(mix, "skip")], [1, 2, 3], True),
                                          ([run(mix, "fail"), run(plan)], [1, 3, 2], True),
                                          ([run(plan), run(mix, "fail")], [1, 3, 2], False)]:
                with self.subTest(known=mix is real, order=order, expected=expected):
                    row = self.judge(2, **given, runs=[*alone, *self.timed(rows)], order=order)
                    self.assertEqual(row["ready"], expected, row["next"])

    def test_failure_together_does_not_blame_a_child_for_its_lead(self):
        # Contributed by an independent review: the child shows the lead's test among its changes.
        added, heads, _, _ = self.together()
        third = {name: self.git("show", f"{heads[3]}:{name}") + "\n" for name in ("app/third.py", "app/test_third.py")}
        child = self.branch(heads[1], third)
        rival = self.branch(heads[1], {"app/other.py": "OTHER = 2\n"})
        fail = {"events": [["Added.test_added", "fail"]], "exit": 1}
        for case, two, three, order, held in [
                ("child", heads[2], child, [1, 2, 3], 2), ("child", heads[2], child, [1, 3, 2], 2),
                ("child", heads[2], child, [2, 1, 3], 1), ("child", heads[2], child, [2, 3, 1], 3),
                ("the child breaks it", heads[3], rival, [1, 2, 3], 3),
                ("the child breaks it", heads[3], rival, [1, 3, 2], 3)]:
            now = {1: heads[1], 2: two, 3: three}
            run = self.run_row(self.base, added, ["Added.test_added"], **self.mixed(*(now[n] for n in order)) | fail)
            with self.subTest(case=case, order=order):
                report = check.inspect(self.repo, self.snapshot(
                    pulls=[self.pull(n, head) for n, head in now.items()], runs=[run], order=order))
                self.assertEqual([p["pr"] for p in report["pulls"] if p["together"]], [held])

    def test_pass_alone_does_not_end_a_failure_with_an_unknown_partner(self):
        # The parents cannot show if the unknown one is an old base or another pull request.
        added, heads, given, alone = self.together()
        unknown = {"tree": "e" * 40, "commit": "c" * 40, "parents": ["d" * 40, heads[2]]}
        bad = self.run_row(self.base, **unknown | {"events": [[i, "fail"] for i in IDS], "exit": 1})
        planned = self.run_row(self.base, **self.mixed(heads[1], heads[2]))
        single = self.run_row(self.base, **self.mixed(heads[2]))
        # It ends for the plan and for the pull request alone, each with its own later pass.
        for case, later, clear, ready in (("alone", [single], False, False), ("plan", [planned], True, False),
                                          ("both", [planned, single], True, True)):
            with self.subTest(case=case):
                rows = self.timed([single, bad, *later])
                row = self.judge(2, **given, runs=[*alone, *rows], order=[1, 2, 3])
                self.assertEqual((row["together"] == [], row["ready"]), (clear, ready), row["next"])
        # The first plan that holds the pull request can still lack the test.
        lost = self.run_row(self.base, added, ["Added.test_added"], **unknown | {
            "events": [["Added.test_added", "fail"]], "exit": 1})
        self.assertFalse(self.judge(2, **given, runs=[*alone, lost], order=[2, 1, 3])["ready"])

    def test_failure_settled_for_one_pull_still_counts_for_its_copy(self):
        # Contributed by a comparison. The run settles for 2 and 4, but 1 would bring in the same content.
        added, heads, given, alone = self.together()
        copy = self.git("commit-tree", heads[1] + "^{tree}", "-p", self.base, "-m", "copy")
        given = given | {"pulls": [*given["pulls"][:2], self.pull(4, copy)],
                         "writers": given["writers"] | {"4": given["writers"]["1"]},
                         "verdicts": [*given["verdicts"][:2], self.verdict(copy, pr=4)]}
        fail = self.run_row(self.base, added, ["Added.test_added"], **self.mixed(heads[2], heads[1]) | {
            "events": [["Added.test_added", "fail"]], "exit": 1})
        for runs, ready in (([], True), ([fail], False)):
            with self.subTest(failed=not ready):
                report = check.inspect(self.repo, self.snapshot(**given, runs=[*alone[:2], *runs], order=[2, 4, 1]))
                self.assertEqual({p["pr"]: p["ready"] for p in report["pulls"]}, {1: ready, 2: True, 4: ready})

    def test_stack_is_read_from_history_and_notices_a_new_lead(self):
        child = self.branch(self.one, {"app/other.py": "OTHER = 2\n"})
        row = self.judge(2, pulls=[self.pull(1), self.pull(2, child)])
        self.assertEqual(row["depends"], [{"pr": 1, "included": self.one, "state": "current"}])
        self.assertEqual((len(row["paths"]), row["own"]["paths"]), (2, ["app/other.py"]))
        lead = self.branch(self.one, {"app/core.py": "def value():\n    return 1\n# lead\n"})
        row = self.judge(2, pulls=[self.pull(1, lead), self.pull(2, child)])
        self.assertEqual(row["depends"][0]["state"], "stale")
        self.assertFalse(row["ready"])

    def test_new_lead_holds_only_the_pulls_stacked_on_it(self):
        child = self.branch(self.one, {"app/other.py": "OTHER = 2\n"})
        sibling = self.branch(self.one, {"app/third.py": "THIRD = 3\n"})
        grandchild = self.branch(child, {"app/fourth.py": "FOURTH = 4\n"})
        lead = self.branch(self.one, {"app/core.py": "def value():\n    return 1\n# lead\n"})
        named = {2: 1, 3: 1, 4: 2}
        for case, first, parents, stale in [
                ("lead advanced", lead, named, {1: [], 2: [1], 3: [1], 4: [1]}),
                ("lead advanced, all into the base", lead, {}, {1: [], 2: [1], 3: [1], 4: [1]}),
                ("lead unchanged", self.one, named, {1: [], 2: [], 3: [], 4: []}),
                ("lead unchanged, all into the base", self.one, {}, {1: [], 2: [], 3: [], 4: []})]:
            pulls = [self.pull(n, head, **({"parent": parents[n]} if n in parents else {}))
                     for n, head in ((1, first), (2, child), (3, sibling), (4, grandchild))]
            for rows in (pulls, pulls[::-1]):
                with self.subTest(case=case, first=rows[0]["number"]):
                    report = check.inspect(self.repo, self.snapshot(pulls=rows))
                    self.assertEqual({row["pr"]: [d["pr"] for d in row["depends"] if d["state"] == "stale"]
                                      for row in sorted(report["pulls"], key=lambda row: row["pr"])}, stale)
        # The lead's own evidence is enough, with or without a child.
        given = {"runs": [self.run_row(lead)], "verdicts": [self.verdict(lead)]}
        for extra in ([], [self.pull(2, child)], [self.pull(2, child, parent=1)]):
            row = self.judge(pulls=[self.pull(1, lead), *extra], **given)
            self.assertTrue(row["ready"], row["next"])

    def test_lead_with_the_higher_number_is_found(self):
        old = self.branch(self.base, {"app/other.py": "OTHER = 2\n"})
        lead = self.branch(old, {"app/other.py": "OTHER = 3\n"})
        self.git("checkout", "-q", "--detach", self.one)
        self.git("merge", "-q", "--no-ff", "-m", "x", old)
        child = self.git("rev-parse", "HEAD")
        for extra in ({}, {"parent": 2}):  # Taken in by a merge, or named as the parent.
            report = check.inspect(self.repo, self.snapshot(pulls=[self.pull(1, child, **extra), self.pull(2, lead)]))
            self.assertEqual([[(d["pr"], d["state"]) for d in row["depends"]] for row in report["pulls"]],
                             [[(2, "stale")], []])
        plain = self.branch(old, {"app/third.py": "THIRD = 3\n"})
        report = check.inspect(self.repo, self.snapshot(pulls=[self.pull(1, plain, parent=2), self.pull(2, lead)]))
        self.assertEqual([[d["pr"] for d in row["depends"]] for row in report["pulls"]], [[2], []])

    def test_approval_of_another_version_does_not_close_a_change_request(self):
        def judge(*rows):
            reviews = [{"author": "a", "state": state, "commit": commit} for state, commit in rows]
            return self.judge(pulls=[self.pull(reviews={"reviews": self.timed(reviews), "open_threads": 0})])["ready"]

        asked = ("CHANGES_REQUESTED", self.one)
        for commit in (self.base, "1" * 40, None):
            with self.subTest(commit=commit):
                self.assertFalse(judge(asked, ("APPROVED", commit)))
        self.assertFalse(judge(asked, ("DISMISSED", self.one)))  # Another review was dismissed, not this one.
        self.assertTrue(judge(asked, ("APPROVED", self.one)))
        self.assertTrue(judge(("CHANGES_REQUESTED", self.base), ("APPROVED", self.one), ("APPROVED", self.base)))
        self.assertTrue(judge(("DISMISSED", self.one)))
        nobody = [{"author": None, "state": state, "commit": self.one} for state in ("CHANGES_REQUESTED", "APPROVED")]
        row = self.judge(pulls=[self.pull(reviews={"reviews": self.timed(nobody), "open_threads": 0})])
        self.assertFalse(row["ready"])

    def test_job_of_another_attempt_is_not_used(self):
        run = {"id": 7, "run_attempt": 2, "head_sha": self.one, "path": check.WORKFLOW}
        job = {"id": 9, "run_id": 7, "run_attempt": 2, "head_sha": self.one, "labels": ["ubuntu"], "steps": []}
        for change, error in [({}, False), ({"run_attempt": 1}, True), ({"run_id": 6}, True), ({"head_sha": self.base}, True)]:
            asked = []

            def gh(_, place):
                asked.append(place)
                return ("" if place.endswith("/logs") else json.dumps(
                    {"jobs": [job | change]} if "/jobs?" in place else {"total_count": 1, "workflow_runs": [run]}))

            with self.subTest(change=change), mock.patch.object(check, "gh", gh):
                row, = check._checks("o/n", self.one)
                self.assertEqual("error" in row, error)
                self.assertIn("/runs/7/attempts/2/jobs", asked[1])
        with mock.patch.object(check, "gh", return_value=json.dumps({"total_count": 2, "workflow_runs": [run]})):
            self.assertIn("error", check._checks("o/n", self.one))

    def test_child_waits_for_its_parent_and_for_a_new_base(self):
        child = self.branch(self.one, {"app/other.py": "OTHER = 2\n"})
        known = {"families": ["openai"], "complete": True}
        given = {"runs": [self.run_row(), self.run_row(child)], "writers": dict.fromkeys("12", known),
                 "verdicts": [self.verdict(), self.verdict(child, pr=2)], "ref": "main"}
        stacked = {"parent": 1, "target": "feature/one"}
        report = check.inspect(self.repo, self.snapshot(pulls=[self.pull(), self.pull(2, child, **stacked)], **given))
        parent, held = report["pulls"]
        self.assertTrue(parent["ready"], parent["next"])
        self.assertEqual([step["do"] for step in held["next"]], ["#1 の合流後に合流先を切り替える"])
        # The parent is merged, but the child still names the parent's branch.
        self.git("checkout", "-q", "--detach", self.base)
        self.git("merge", "-q", "--no-ff", "-m", "x", self.one)
        joined = self.git("rev-parse", "HEAD")
        row = self.judge(2, base=joined, pulls=[self.pull(2, child, **stacked)], **given)
        self.assertEqual([step["do"] for step in row["next"]], ["#1 は合流済み。合流先を切り替える"])
        # Once the base is switched, the same evidence is enough.
        row = self.judge(2, base=joined, pulls=[self.pull(2, child)], **given)
        self.assertTrue(row["ready"], row["next"])
        # A rewritten parent shares no commit with its child, but it is still named by the child.
        rewritten = self.branch(self.base, {"app/core.py": "def value():\n    return 1\n# again\n"})
        row = self.judge(2, pulls=[self.pull(1, rewritten), self.pull(2, child, **stacked)], **given)
        self.assertEqual([(d["pr"], d["state"]) for d in row["depends"]], [(1, "stale")])

    def test_pulls_into_the_branches_of_open_pulls_are_collected(self):
        def node(number, target, branch, fork=False):
            return {"number": number, "baseRefName": target, "headRefName": branch, "isCrossRepository": fork}

        nodes = [node(5, "c", "d"), node(4, "b", "c"), node(3, "a", "b"), node(2, "main", "a"),
                 node(6, "other", "e"), node(7, "main", "gone", True), node(8, "gone", "f"),
                 node(9, "h", "g"), node(10, "g", "h"), node(11, "merged-2", "i"), node(12, "old-fork", "j"),
                 node(13, "main", "merged-1", True)]  # A fork's open pull request does not take over the name.
        # 20 was merged into the integration branch and 21 into 20. Both branches still have the old name.
        merged = [node(21, "merged-1", "merged-2"), node(20, "main", "merged-1"), node(22, "main", "old-fork", True),
                  node(23, "main", "a")]  # The name "a" is in use again by an open pull request.
        answer = {"data": {"repository": {"merged": {"nodes": merged}, "ref": {"target": {"oid": "1"}}, "p1": node(1, "main", "old"),
                                          "open": {"pageInfo": {"hasNextPage": False}, "nodes": nodes}}}}
        with mock.patch.object(check, "gh", return_value=json.dumps(answer)):
            _, rows, outside = check._pulls("o", "n", "main", [1])
        self.assertEqual({n: row["parent"] for n, row in rows.items()},
                         {1: None, 2: None, 3: 2, 4: 3, 5: 4, 7: None, 11: 21, 13: None})
        # Nothing is dropped in silence: another target, a fork's branch name, and two that name each other.
        self.assertEqual([row["pr"] for row in outside], [6, 8, 9, 10, 12])
        nodes.append(node(5, "main", "again"))
        with mock.patch.object(check, "gh", return_value=json.dumps(answer)), self.assertRaises(ValueError):
            check._pulls("o", "n", "main", [1])
        report = check.inspect(self.repo, self.snapshot(outside=outside))
        self.assertIn("照合の対象外 #6: 合流先 other", list(check.lines(report)))

    def test_only_the_synthetic_workflow_is_compared(self):
        text = WORKFLOW.read_text("utf8")
        blob = self.git("rev-parse", f"{self.base}:{check.WORKFLOW}")
        self.assertEqual(blob, ci.DESIGN_BLOB)
        self.assertEqual(set(re.findall(r"^ +run: (.+)$", text, re.M)), set(check.STEPS))
        for path in re.findall(r"^ +- '(.+)'$", text, re.M):
            self.assertTrue(ci.triggered([path.replace("**", "a/b").replace("*", "A")]), path)
        # A repository with its own workflow, or with none, gets no approval from a green hosted run.
        tools = {"tools/a.py": "A = 2 - 1\n"}
        self.git("checkout", "-q", "--detach", self.base)
        self.git("rm", "-q", check.WORKFLOW)
        for case, base in (("the fixture", self.base), ("none", self.commit({})),
                           ("its own", self.branch(self.base, {check.WORKFLOW: text + "# own\n"}))):
            head = self.branch(base, tools)
            row = self.judge(base=base, pulls=[self.pull(head=head, checks=[self.hosted(head, base)])],
                             runs=[self.run_row(head, "tools/test_a.py", ["A.test_a"])],
                             verdicts=[self.verdict(head, base=base)])
            with self.subTest(case=case):
                self.assertEqual(row["ready"], case == "the fixture", row["next"])

    def test_order_and_numbers_are_checked(self):
        for extra in ({"order": [1, 1]}, {"order": [9]}, {"pulls": [self.pull(), self.pull()]}):
            with self.subTest(extra=list(extra)), self.assertRaises(ValueError):
                check.inspect(self.repo, self.snapshot(**extra))

    def test_recorder_output_is_accepted_and_failures_survive(self):
        self.git("checkout", "-q", "--detach", self.one)
        row = recorder.record(self.root, SUITE, "手元")
        self.assertEqual((sorted(row["selected"]), row["exit"], row["clean"]), (IDS, 0, True))
        self.assertEqual(row["parents"], [self.base])
        self.assertLessEqual(check._when(row), check._when(row, "ended"))
        self.assertTrue(self.judge(runs=[row])["ready"])
        broken = self.branch(self.one, {"app/core.py": "def value():\n    return 2\n"})
        row = recorder.record(self.root, SUITE, "手元")
        self.assertEqual(dict(row["events"]), {IDS[0]: "fail", IDS[1]: "pass"})
        self.assertEqual(self.suite(self.judge(pulls=[self.pull(head=broken)], runs=[row]))["state"], "failed")
        (self.root / "extra.txt").write_text("x")
        self.assertFalse(recorder.record(self.root, SUITE, "手元")["clean"])

    def test_a_result_file_belongs_to_one_run_from_its_start(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        place = Path(folder.name)
        out, started, go = place / "out.json", place / "started", place / "go"
        self.branch(self.one, {"app/test_gate.py": f"""import pathlib
import time
import unittest

STARTED, GO = pathlib.Path({str(started)!r}), pathlib.Path({str(go)!r})


class Gate(unittest.TestCase):
    def test_gate(self):
        self.assertFalse(STARTED.exists())
        STARTED.touch()
        end = time.monotonic() + 60
        while not GO.exists() and time.monotonic() < end:
            time.sleep(.02)
"""})
        run = [sys.executable, "-B", recorder.__file__, "app/test_gate.py", "--out", str(out), "--root"]
        with subprocess.Popen([*run, str(self.root)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as first:
            try:
                end = time.monotonic() + 60
                while not started.exists() and first.poll() is None and time.monotonic() < end:
                    time.sleep(.02)
                self.assertTrue(started.exists())
                # The second run would fail. It must stop before it tests anything, not lose that failure later.
                second = subprocess.run([*run, str(self.root)], capture_output=True)
                self.assertEqual((second.returncode, second.stdout), (2, b""))
            finally:
                go.touch()
                first.communicate(timeout=60)
        self.assertEqual(first.returncode, 0)
        row, = json.loads(out.read_text("utf8"))["runs"]
        self.assertEqual((row["events"], row["clean"]), ([["Gate.test_gate", "pass"]], True))
        # A run that ends early leaves a file that is not evidence and cannot be written again.
        out.unlink()
        (place / "nowhere").mkdir()  # Not a repository, so the first command there fails.
        self.assertEqual(subprocess.run([*run, str(place / "nowhere")], capture_output=True).returncode, 1)
        self.assertEqual(subprocess.run([*run, str(self.root)], capture_output=True).returncode, 2)
        (place / "snapshot.json").write_text("{}")
        judged = subprocess.run([sys.executable, "-B", check.__file__, "--snapshot", place / "snapshot.json",
                                 "--evidence", out], capture_output=True)
        self.assertEqual((judged.returncode, judged.stdout), (2, b""))
        self.assertIn(b"JSONDecodeError", judged.stderr)
        out.write_text(json.dumps({"runs": [row]})[:-1], "utf8")  # Cut off while it was being written.
        judged = subprocess.run([sys.executable, "-B", check.__file__, "--snapshot", place / "snapshot.json",
                                 "--evidence", out], capture_output=True)
        self.assertEqual((judged.returncode, judged.stdout), (2, b""))

    def test_node_records_keep_skips(self):
        text = "TAP version 13\nok 1 - a\n  ---\n  ...\nnot ok 2 - b\nok 3 - c \\# d # SKIP why\n    ok 1 - in\n"
        self.assertEqual(recorder._node(text)["events"], [["a", "pass"], ["b", "fail"], ["c # d", "skip"]])

    def test_log_counts_come_from_the_named_steps_only(self):
        base = "c" * 40
        text = "\n".join("2026-12-28T00:00:00Z " + line for line in [
            f"HEAD is now at abc1234 Merge {'d' * 40} into {base}", "Ran 9 tests in 1s",
            "##[group]Run python3 -B -m unittest discover -s tools -p 'test_*.py'", "Ran 176 tests in 9.1s",
            "OK (skipped=3)", "##[group]Run node --test unharness/*.test.ts", "\x1b[34mℹ tests 33\x1b[39m",
            "ℹ skipped 0", "##[group]Run other", "Ran 5 tests in 1s"])
        self.assertEqual(check.read_log(text), (base, {"tools": {"tests": 176, "skipped": 3},
                                                       "unharness": {"tests": 33, "skipped": 0}}))
        for ending, count in [("OK (expected failures=1)", 1), ("OK (skipped=2, expected failures=1)", 3), ("OK", None)]:
            log = text.replace("OK (skipped=3)", ending)
            self.assertEqual(check.read_log(log)[1]["tools"].get("skipped"), count)


def readme(*sections):
    """The shared page. Every pull request adds its section at the same place."""
    return "# Pack\n\n## Design\n\nplan\n\n" + "".join(f"## {s}\n\n{s} result\n\n" for s in sections) + "## Limits\n\nnone\n"


def reuse(*done):
    """A page whose entries are far enough apart to merge."""
    return "".join(f"## Item {n}\n\nbefore\n\n{'done' if n in done else 'open'}\n\nafter\n\n" for n in (13, 14, 19))


def python_tests(module, *names):
    return (f"import unittest\nimport {module}\n\n\nclass Trial(unittest.TestCase):\n"
            + "\n".join(f"    def test_{name}(self):\n        self.assertTrue({module}.READY)\n" for name in names))


NODE_TEST = "import {{ test }} from 'node:test';\nimport {{ value }} from './{0}.mjs';\n\ntest('{0} value', () => value);\n"
ISSUER_TEST = """import { test } from "node:test";
import { issue } from "./trial.ts";

test("1: the receipt survives", () => issue());
for (const role of ["coauthor", "child"] as const) {
  test("2: new " + role + " from an alias", () => issue());
}
"""
PACK_README = "experiments/pack/README.md"
ISSUER = {"docs/design/reuse.md": reuse(13), "experiments/issuer/README.md": "# Issuer\n",
          "experiments/issuer/issuer.ts": "export const id = 1;\n",
          "experiments/issuer/trial.ts": 'import { id } from "./issuer.ts";\nexport const issue = () => id;\n',
          "experiments/issuer/trial.test.ts": ISSUER_TEST}
PACK = {"docs/design/reuse.md": reuse(14), PACK_README: readme("Dependencies"),
        "experiments/pack/dependencies.py": "READY = True\n",
        "experiments/pack/test_dependencies.py": python_tests("dependencies", *"abcdef")}
BACKUP = {"docs/design/reuse.md": reuse(19), PACK_README: readme("Old backups"),
          "experiments/pack/stale_backup.py": "READY = True\n",
          "experiments/pack/test_stale_backup.py": python_tests("stale_backup", "a")}
SCREENS = {"screen/README.md": "# Screen\n", "screen/sample.json": "{}\n",
           "screen/t3.mjs": "export const value = 1;\n", "screen/t3.test.mjs": NODE_TEST.format("t3"),
           "screen/view.mjs": "import './t3.mjs';\nexport const value = 'sample.json';\n",
           "screen/view.test.mjs": NODE_TEST.format("view")}


class Recorded(unittest.TestCase):
    """The shapes of pull requests that were once missed, rebuilt without their content.
    Hosted results are stated in each case."""

    @classmethod
    def setUpClass(cls):
        folder = TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        made = Scratch()
        made.start(Path(folder.name))
        fork = made.commit(FILES | {"docs/design/reuse.md": reuse(), PACK_README: readme()})
        cls.base = made.commit({"docs/later.md": "# Later\n"})  # The base moved on after most of them began.
        backup = made.branch(fork, BACKUP)
        screen = made.branch(cls.base, SCREENS)
        cls.heads = {13: made.branch(fork, ISSUER), 14: made.branch(fork, PACK), 18: screen[:7], 19: backup,
                     20: made.branch(backup, {PACK_README: readme("Old backups", "Unreadable backups"),
                                              "experiments/pack/recover_unit.py": "READY = True\n",
                                              "experiments/pack/test_unreadable.py": python_tests("recover_unit", "a")})}
        # A later version of #18, after its description was written.
        cls.screen = made.branch(screen, {"screen/board.mjs": "export const value = 2;\n",
                                          "screen/t3.mjs": "export const value = 3;\n"})
        # A later version of #19, which took in the base after #14 was merged there. #20 still has the old one.
        made.git("checkout", "-q", "--detach", cls.base)
        made.git("merge", "-q", "--no-ff", "-m", "x", cls.heads[14])
        landed = made.git("rev-parse", "HEAD")
        made.git("checkout", "-q", "--detach", backup)
        made.git("merge", "-q", "--no-commit", "-s", "ours", landed)
        cls.stale = made.commit(PACK | {"docs/later.md": "# Later\n", "docs/design/reuse.md": reuse(14, 19),
                                        PACK_README: readme("Old backups", "Dependencies")})
        cls.repo = check.Repo(made.root)
        cls.addClassCleanup(cls.repo.__exit__)

    def pulls(self, *numbers, heads={}, body=""):
        steps = {g: {"conclusion": "success", "tests": 1} for g in ("design", "tools", "unharness")}
        rows = []
        for n in numbers:
            head = self.repo.commit(heads.get(n, self.heads[n]))
            rows.append({"number": n, "head": head, "body": body, "reviews": {"reviews": [], "open_threads": 0},
                         "checks": [{"run": 1, "attempt": 1, "head": head, "merged_into": self.base,
                                     "env": {"os": "Linux"}, "steps": steps}]})
        return rows

    def report(self, pulls, **extra):
        report = check.inspect(self.repo, {"base": self.base, "pulls": pulls} | extra)
        return report, {row["pr"]: row for row in report["pulls"]}

    def test_green_hosted_checks_do_not_cover_the_isolated_trials(self):
        _, rows = self.report(self.pulls(13, 14))
        # One of the issuer's names is built in a loop, so its declarations cannot be read.
        for number, suite, count in [(13, "experiments/issuer/trial.test.ts", None),
                                     (14, "experiments/pack/test_dependencies.py", 6)]:
            row = next(c for c in rows[number]["checks"] if c["suite"] == suite)
            self.assertEqual((row["declared"], row["ci"]["state"], row["local"]["state"], row["state"]),
                             (count, "not_in_workflow", "no_record", "missing"))
            docs = next(c for c in rows[number]["checks"] if c["suite"] == check.DOCS)
            self.assertEqual(docs["state"], "passed")
            self.assertFalse(rows[number]["ready"])

    def test_screen_pull_never_started_hosted_checks(self):
        body = f"対象 `{self.heads[18]}` 29件成功"
        pulls = self.pulls(18, body=body)
        pulls[0]["checks"] = []
        helper = {"pr": 18, "family": "anthropic", "head": self.heads[18], "base": self.base, "result": "pass", "source": "T3",
                  "verified": True}
        _, rows = self.report(pulls, verdicts=[helper], families=["openai", "anthropic", "gemini"],
                              writers={"18": {"families": ["openai", "anthropic"], "complete": True}})
        row = rows[18]
        self.assertEqual({c["suite"]: c["ci"]["state"] for c in row["checks"]},
                         {check.DOCS: "not_triggered", "screen/t3.test.mjs": "not_in_workflow",
                          "screen/view.test.mjs": "not_in_workflow"})
        self.assertEqual((row["review"]["records"][0]["state"], row["next"][-1]["who"]), ("assist", "gemini"))
        self.assertTrue(row["claims"]["current"])
        _, rows = self.report(self.pulls(18, heads={18: self.screen}, body=body))
        self.assertFalse(rows[18]["claims"]["current"])

    def test_green_pulls_still_conflict_in_the_shared_readme(self):
        report, rows = self.report(self.pulls(14, 19), order=[14, 19])
        clash, = rows[14]["conflicts"]["open"]
        self.assertEqual((clash["with"], [f["path"] for f in clash["files"]]), (19, [PACK_README]))
        self.assertTrue(clash["files"][0]["places"])
        self.assertEqual(report["order"][1]["conflicts"], [PACK_README])
        # The resolved version merges after #14 and keeps the sections of both.
        report, rows = self.report(self.pulls(14, 19, heads={19: self.stale}), order=[14, 19])
        self.assertEqual((rows[14]["conflicts"]["open"], "conflicts" in report["order"][1]), ([], False))
        sections = lambda ref: {line for line in self.repo.read(ref, PACK_README).splitlines()
                                if line.startswith("## ")}
        self.assertLessEqual(sections(self.heads[14]) | sections(self.heads[19]), sections(self.stale))

    def test_stack_and_its_own_diff(self):
        _, rows = self.report(self.pulls(19, 20))
        self.assertEqual(rows[20]["depends"], [{"pr": 19, "included": self.heads[19], "state": "current"}])
        own = set(rows[20]["own"]["paths"])
        self.assertEqual(own, set(self.repo.changed(self.heads[19], self.heads[20])))
        self.assertLess(own, set(rows[20]["paths"]))
        _, rows = self.report(self.pulls(19, 20, heads={19: self.stale}))
        self.assertEqual(rows[20]["depends"][0]["state"], "stale")
        self.assertIn("先行PRの現行版", rows[20]["next"][0]["do"])


if __name__ == "__main__":
    unittest.main()
