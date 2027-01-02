"""Tests for production workflow verification and issue_intake --report generation (tools/pr_report.py)."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import current_state
import issue_intake as intake
import merge_evidence as gate
import pr_report as reporter
import review_records as records

REPO = "example/project"
BASE = "a" * 40
HEAD = "b" * 40
TREE = "c" * 40
MERGE = "d" * 40
OTHER_HEAD = "e" * 40
OTHER_BASE = "f" * 40
GH_TREE = "1" * 40
WF_TREE = "2" * 40
NOW = datetime(2027, 1, 2, 9, 0, 0, tzinfo=timezone.utc)
NOW_MS = int(NOW.timestamp() * 1000)
PR_UPDATED = "2027-01-02T08:55:00Z"


def design_log(head=HEAD, base=BASE, *, tools_ran=352, u_tests=33, u_pass=33, u_fail=0, u_skip=0,
               checkout=True, complete_all=True, fail_step=None, extra_group=None, dup_group=None):
    lines = [
        f"2027-01-02T08:56:00.000Z ##[group]Run {reporter.CHECKOUT_GROUP}",
    ]
    if checkout:
        lines.append(f"2027-01-02T08:56:01.000Z HEAD is now at 1234567 Merge {head} into {base}")
    lines.extend([
        f"2027-01-02T08:56:02.000Z ##[group]Run {reporter.DESIGN_LOG_GROUPS['check_public']}",
        "2027-01-02T08:56:03.000Z Step failed." if fail_step == "check_public"
        else ("2027-01-02T08:56:03.000Z Step completed." if complete_all else "2027-01-02T08:56:03.000Z ..."),
        f"2027-01-02T08:56:04.000Z ##[group]Run {reporter.DESIGN_LOG_GROUPS['docs']}",
        "2027-01-02T08:56:05.000Z Step failed." if fail_step == "docs" else "2027-01-02T08:56:05.000Z Step completed.",
        f"2027-01-02T08:56:06.000Z ##[group]Run {reporter.DESIGN_LOG_GROUPS['tools']}",
        f"2027-01-02T08:57:00.000Z Ran {tools_ran} tests in 12.345s",
        "2027-01-02T08:57:00.001Z ℹ tests 0",  # Negative-control noise inside test_pr_regression.py must be ignored.
        "2027-01-02T08:57:01.000Z Step failed." if fail_step == "tools" else "2027-01-02T08:57:01.000Z Step completed.",
        f"2027-01-02T08:57:02.000Z ##[group]Run {reporter.DESIGN_LOG_GROUPS['unharness']}",
        f"2027-01-02T08:57:03.000Z \x1b[34mℹ tests {u_tests}\x1b[39m",
        f"2027-01-02T08:57:03.001Z ℹ pass {u_pass}",
        f"2027-01-02T08:57:03.002Z ℹ fail {u_fail}",
        f"2027-01-02T08:57:03.003Z ℹ skipped {u_skip}",
        "2027-01-02T08:57:04.000Z Step failed." if fail_step == "unharness" else "2027-01-02T08:57:04.000Z Step completed.",
    ])
    if dup_group:
        lines.append(f"2027-01-02T08:57:05.000Z ##[group]Run {reporter.DESIGN_LOG_GROUPS[dup_group]}")
    if extra_group:
        lines.append(extra_group)
    return "\n".join(lines) + "\n"


def regression_log(head=HEAD, base=BASE, *, py_ran=17, n_tests=833, n_pass=833, n_fail=0, n_skip=0,
                   checkout=True, completed=True, failed=False, extra_node_tests=False):
    lines = [
        f"2027-01-02T08:56:00.000Z ##[group]Run {reporter.CHECKOUT_GROUP}",
    ]
    if checkout:
        lines.append(f"2027-01-02T08:56:01.000Z HEAD is now at 1234567 Merge {head} into {base}")
    lines.extend([
        f"2027-01-02T08:56:02.000Z ##[group]Run {reporter.REGRESSION_LOG_GROUP}",
        f"2027-01-02T08:57:00.000Z Ran {py_ran} tests in 25.000s",
        f"2027-01-02T08:57:01.000Z ℹ tests {n_tests}",
        f"2027-01-02T08:57:01.001Z ℹ pass {n_pass}",
        f"2027-01-02T08:57:01.002Z ℹ fail {n_fail}",
        f"2027-01-02T08:57:01.003Z ℹ skipped {n_skip}",
    ])
    if extra_node_tests:
        lines.append("2027-01-02T08:57:01.004Z ℹ tests 5")
    if failed:
        lines.append("2027-01-02T08:57:02.000Z Step failed. Run the command shown above locally for details.")
    elif completed:
        lines.append("2027-01-02T08:57:02.000Z Step completed.")
    return "\n".join(lines) + "\n"


class SyntheticGitHub:
    def __init__(self, *, number=1, base=BASE, head=HEAD, tree=TREE, merge=MERGE, draft=False,
                 base_ref="main", mergeable=True, behind_by=0):
        self.number = number
        self.base = base
        self.head = head
        self.tree = tree
        self.merge = merge
        self.pr = {
            "number": number, "state": "open", "draft": draft, "merged": False, "mergeable": mergeable,
            "merge_commit_sha": merge,
            "base": {"ref": base_ref, "sha": base, "repo": {"full_name": REPO}},
            "head": {"ref": "feat/x", "sha": head},
            "updated_at": PR_UPDATED,
        }
        self.runs = []
        self.checks = []
        self.api = {
            "git/ref/heads/main": {"ref": "refs/heads/main", "object": {"type": "commit", "sha": base}},
            "pulls?state=open&sort=created&direction=asc&per_page=100": [{"number": number}],
            f"pulls/{number}": self.pr,
            f"commits/{merge}": {"parents": [{"sha": base}, {"sha": head}], "commit": {"tree": {"sha": tree}}},
            f"compare/{base}...{head}": {"behind_by": behind_by},
            f"git/trees/{base}": {"truncated": False, "tree": [{"path": ".github", "type": "tree", "mode": "040000", "sha": GH_TREE}]},
            f"git/trees/{head}": {"truncated": False, "tree": [{"path": ".github", "type": "tree", "mode": "040000", "sha": GH_TREE}]},
            f"git/trees/{tree}": {"truncated": False, "tree": [{"path": ".github", "type": "tree", "mode": "040000", "sha": GH_TREE}]},
            f"git/trees/{GH_TREE}": {"truncated": False, "tree": [
                {"path": "ci.py", "type": "blob", "mode": "100644", "sha": reporter.PINNED_FILES[".github/ci.py"]},
                {"path": "workflows", "type": "tree", "mode": "040000", "sha": WF_TREE},
            ]},
            f"git/trees/{WF_TREE}": {"truncated": False, "tree": [
                {"path": "design.yml", "type": "blob", "mode": "100644", "sha": reporter.PINNED_FILES[".github/workflows/design.yml"]},
                {"path": "pr-regression.yml", "type": "blob", "mode": "100644", "sha": reporter.PINNED_FILES[".github/workflows/pr-regression.yml"]},
            ]},
            f"commits/{head}/check-runs?filter=latest&per_page=100": {"total_count": 2, "check_runs": self.checks},
            f"actions/runs?event=pull_request&head_sha={head}&per_page=100": {"total_count": 2, "workflow_runs": self.runs},
        }
        self.logs = {
            f"repos/{REPO}/actions/jobs/1/logs": design_log(head, base),
            f"repos/{REPO}/actions/jobs/2/logs": regression_log(head, base),
        }
        for i, (name, path) in enumerate(reporter.REQUIRED_WORKFLOWS.items(), 1):
            run = {
                "id": i, "path": path, "event": "pull_request", "repository": {"full_name": REPO},
                "head_sha": head, "run_attempt": 1, "check_suite_id": i,
                "status": "completed", "conclusion": "success", "pull_requests": [self.pr],
            }
            self.runs.append(run)
            self.api[f"actions/runs/{i}"] = run
            self.checks.append({
                "id": i, "name": name, "app": {"id": gate.ACTIONS_APP}, "head_sha": head,
                "check_suite": {"id": i}, "status": "completed", "conclusion": "success",
                "details_url": f"https://github.com/{REPO}/actions/runs/{i}/job/{i}",
            })
            self.api[f"actions/runs/{i}/attempts/1/jobs?per_page=100"] = {
                "total_count": 1,
                "jobs": [{
                    "id": i, "name": name, "run_id": i, "run_attempt": 1, "head_sha": head,
                    "status": "completed", "conclusion": "success",
                    "labels": [reporter.REQUIRED_RUNNERS[name]],
                    "steps": [{"name": s, "status": "completed", "conclusion": "success"}
                              for s in reporter.REQUIRED_STEPS[name]],
                }],
            }
        self.graphql_by_pr = {
            number: {
                "reviews": {"pageInfo": {"hasNextPage": False}, "nodes": []},
                "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": []},
            },
        }

    def read_json(self, path, hook=None):
        rel = path.removeprefix(f"repos/{REPO}/")
        if hook:
            hook(rel)
        value = self.api[rel]
        if isinstance(value, Exception):
            raise value
        return deepcopy(value)

    def read_text(self, path, hook=None):
        if hook:
            hook(path)
        value = self.logs[path]
        if isinstance(value, Exception):
            raise value
        return value

    def graphql(self, query, variables, hook=None):
        import re
        m = re.search(r"pullRequest\(number:(\d+)\)", query)
        num = int(m[1]) if m else None
        if hook:
            hook(num)
        node = self.graphql_by_pr.get(num)
        if isinstance(node, Exception):
            raise node
        if isinstance(node, dict) and "errors" in node:
            return deepcopy(node)
        return {"data": {"repository": {"pullRequest": deepcopy(node)}}}


def write_valid_review(directory, pr=1, base=BASE, head=HEAD, tree=TREE, *,
                       family="Claude", writers=("Codex",), mission="red-team",
                       expires="2100-01-01T00:00:00Z", result="pass", md_hash=True):
    md_name = f"pr{pr}-r1.md"
    md_text = (
        f"# PR #{pr} {result.upper()}\n\n"
        f"- 基準: {base}\n"
        f"- 対象: {head}\n"
        f"- 予定ツリー: {tree}\n"
        f"- 査読系列: {family}\n"
        f"- 判定: {result.upper()}\n\n"
        "## 単体\n確認済み。\n\n## 結合\n確認済み。\n"
    )
    md_path = Path(directory) / md_name
    md_bytes = md_text.encode("utf-8")
    md_path.write_bytes(md_bytes)
    sha = hashlib.sha256(md_bytes).hexdigest()
    records.append(directory, pr, {
        "pr": pr, "id": f"w-{pr}", "kind": "writers", "head": head,
        "families": list(writers), "complete": True, "verified": True,
        "at": "2027-01-02T08:50:00Z", "source": "writers",
    })
    row = {
        "repository": REPO, "pr": pr, "id": f"r-{pr}", "kind": "external",
        "source": md_name, "at": "2027-01-02T08:58:00Z", "verified": True,
        "independent": True, "mission": mission, "result": result, "revoked": False,
        "family": family, "base": base, "head": head, "tree": tree,
        "component": f"{md_name}#単体", "composition": f"{md_name}#結合",
        "expires": expires,
    }
    if md_hash:
        row["source_sha256"] = sha
    records.append(directory, pr, row)
    return md_path


class ProductionReport(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def run_pipeline(self, fx, *, numbers=None, json_hook=None, text_hook=None, gql_hook=None, prior=None, now_ms=NOW_MS):
        report = reporter.generate(
            REPO, self.dir, numbers=numbers,
            read_json=lambda p: fx.read_json(p, json_hook),
            read_text=lambda p: fx.read_text(p, text_hook),
            graphql=lambda q, v: fx.graphql(q, v, gql_hook), clock=lambda: NOW,
        )
        snap = {
            "repo": REPO, "base": fx.base,
            "pulls": [{"number": p["pr"], "head": p["head"], "draft": bool(p["draft"]),
                       "branch": "feat/x", "target": "main", "owner": REPO, "updated": PR_UPDATED}
                      for p in report["pulls"]],
        }
        policy = {"repo": REPO, "rules": [{"number": p["pr"], "head": p["head"], "kind": "candidate"}
                                          for p in report["pulls"]]}
        ordered = intake.order(snap, policy, report, contains=lambda a, b: False)
        timed = intake.timing(REPO, ordered, report, prior or {}, now_ms)
        page = current_state.render({"status": "ok", "integration": ordered, "timing": timed})
        return report, ordered, timed, page

    def test_pinned_production_workflows_match_repository(self):
        for rel, expected in reporter.PINNED_FILES.items():
            raw = (reporter.ROOT / rel).read_bytes()
            self.assertNotIn(b"\r\n", raw, rel)
            blob = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()
            self.assertEqual(blob, expected, rel)
        design = (reporter.ROOT / ".github/workflows/design.yml").read_text(encoding="utf-8")
        reg = (reporter.ROOT / ".github/workflows/pr-regression.yml").read_text(encoding="utf-8")
        for name, step_names in reporter.REQUIRED_STEPS.items():
            text = design if name == "design" else reg
            self.assertIn(reporter.REQUIRED_RUNNERS[name], text)
            for s in step_names:
                self.assertIn(s, text)
        self.assertIn(reporter.CHECKOUT_GROUP, design)
        self.assertIn(reporter.CHECKOUT_GROUP, reg)
        for cmd in reporter.DESIGN_LOG_GROUPS.values():
            self.assertIn(cmd, design)
        for line in reporter.REGRESSION_LOG_GROUP.splitlines():
            self.assertIn(line, reg)

    def test_end_to_end_real_workflow_fills_ready_since_ms(self):
        fx = SyntheticGitHub()
        write_valid_review(self.dir)
        report, ordered, timed, page = self.run_pipeline(fx)
        self.assertEqual(report["workflow_drift"], [])
        row = ordered["pulls"][0]
        self.assertTrue(row["ready"], row["next"])
        self.assertEqual(row["ready_since_ms"], NOW_MS)
        self.assertEqual(timed["current"]["1"]["at"], NOW_MS)
        self.assertIn("個別候補（合流可、", page)
        self.assertIn("passed 2", page)
        self.assertNotIn("ワークフロー定義が照合済みの版と不一致", page)

    def test_workflow_drift_fails_closed_and_warns_without_hiding_siblings(self):
        # Base drift holds everything and warns clearly.
        for path in reporter.PINNED_FILES:
            with self.subTest(base_path=path):
                fx = SyntheticGitHub()
                write_valid_review(self.dir)
                if path.endswith("ci.py"):
                    fx.api[f"git/trees/{GH_TREE}"]["tree"][0]["sha"] = "9" * 40
                elif path.endswith("design.yml"):
                    fx.api[f"git/trees/{WF_TREE}"]["tree"][0]["sha"] = "9" * 40
                else:
                    fx.api[f"git/trees/{WF_TREE}"]["tree"][1]["sha"] = "9" * 40
                report, ordered, _, page = self.run_pipeline(fx)
                self.assertEqual(sorted({d["path"] for d in report["workflow_drift"]}), [path])
                self.assertEqual([d["scope"] for d in report["workflow_drift"]], ["base", "head", "merge"])
                self.assertNotIn("checks", [w.get("kind") for w in report["pulls"][0]["next"]])
                self.assertFalse(ordered["pulls"][0]["ready"])
                self.assertEqual(ordered["pulls"][0]["ready_since_ms"], "不明")
                self.assertIn("ワークフロー定義が照合済みの版と不一致", page)
                self.assertIn(path, page)
                self.assertNotIn("個別候補（合流可、", page)

        # Missing/symlink/truncated tree fails closed: drift vs read_errors separated (L3).
        for label, mutate, expect_drift in (
            ("missing_github", lambda fx: fx.api[f"git/trees/{BASE}"].__setitem__("tree", []), True),
            ("symlink_blob", lambda fx: fx.api[f"git/trees/{WF_TREE}"]["tree"][0].__setitem__("mode", "120000"), True),
            ("symlink_ci", lambda fx: fx.api[f"git/trees/{GH_TREE}"]["tree"][0].__setitem__("mode", "120000"), True),
            ("truncated", lambda fx: fx.api[f"git/trees/{WF_TREE}"].__setitem__("truncated", True), False),
            ("tree_error", lambda fx: fx.api.__setitem__(f"git/trees/{WF_TREE}", OSError("boom")), False),
        ):
            with self.subTest(label=label):
                fx = SyntheticGitHub()
                mutate(fx)
                drift, errors = reporter.inspect_workflows(lambda p: fx.read_json(p), BASE, {}, scope="base")
                if expect_drift:
                    self.assertTrue(drift)
                    self.assertFalse(errors)
                else:
                    self.assertFalse(drift)
                    self.assertTrue(errors)

        # Head drift on PR #2 keeps PR #1 ready.
        fx = SyntheticGitHub()
        write_valid_review(self.dir, pr=1)
        head2, tree2, merge2 = "7" * 40, "8" * 40, "6" * 40
        bad_gh, bad_wf = "5" * 40, "4" * 40
        pr2 = {
            "number": 2, "state": "open", "draft": False, "merged": False, "mergeable": True,
            "merge_commit_sha": merge2,
            "base": {"ref": "main", "sha": BASE, "repo": {"full_name": REPO}},
            "head": {"ref": "feat/y", "sha": head2}, "updated_at": PR_UPDATED,
        }
        fx.api["pulls?state=open&sort=created&direction=asc&per_page=100"].append({"number": 2})
        fx.api["pulls/2"] = pr2
        fx.api[f"commits/{merge2}"] = {"parents": [{"sha": BASE}, {"sha": head2}], "commit": {"tree": {"sha": tree2}}}
        fx.api[f"compare/{BASE}...{head2}"] = {"behind_by": 0}
        fx.api[f"git/trees/{head2}"] = {"truncated": False, "tree": [{"path": ".github", "type": "tree", "mode": "040000", "sha": bad_gh}]}
        fx.api[f"git/trees/{tree2}"] = {"truncated": False, "tree": [{"path": ".github", "type": "tree", "mode": "040000", "sha": bad_gh}]}
        fx.api[f"git/trees/{bad_gh}"] = {"truncated": False, "tree": [
            {"path": "ci.py", "type": "blob", "mode": "100644", "sha": reporter.PINNED_FILES[".github/ci.py"]},
            {"path": "workflows", "type": "tree", "mode": "040000", "sha": bad_wf},
        ]}
        fx.api[f"git/trees/{bad_wf}"] = {"truncated": False, "tree": [
            {"path": "design.yml", "type": "blob", "mode": "100644", "sha": "9" * 40},
            {"path": "pr-regression.yml", "type": "blob", "mode": "100644", "sha": reporter.PINNED_FILES[".github/workflows/pr-regression.yml"]},
        ]}
        fx.api[f"commits/{head2}/check-runs?filter=latest&per_page=100"] = {"total_count": 0, "check_runs": []}
        fx.api[f"actions/runs?event=pull_request&head_sha={head2}&per_page=100"] = {"total_count": 0, "workflow_runs": []}
        fx.graphql_by_pr[2] = {
            "reviews": {"pageInfo": {"hasNextPage": False}, "nodes": []},
            "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": []},
        }
        write_valid_review(self.dir, pr=2, head=head2, tree=tree2)
        report, ordered, _, page = self.run_pipeline(fx)
        self.assertTrue(ordered["pulls"][0]["ready"])
        self.assertEqual(ordered["pulls"][0]["ready_since_ms"], NOW_MS)
        self.assertFalse(ordered["pulls"][1]["ready"])
        self.assertEqual(ordered["pulls"][1]["ready_since_ms"], "不明")
        self.assertIn("#2 .github/workflows/design.yml", page)

        # Merge tree drift fails closed even if base and head match pinned blobs.
        fx = SyntheticGitHub()
        write_valid_review(self.dir)
        bad_merge_gh = "3" * 40
        fx.api[f"git/trees/{TREE}"] = {"truncated": False, "tree": [{"path": ".github", "type": "tree", "mode": "040000", "sha": bad_merge_gh}]}
        fx.api[f"git/trees/{bad_merge_gh}"] = {"truncated": False, "tree": [
            {"path": "ci.py", "type": "blob", "mode": "100644", "sha": "0" * 40},
            {"path": "workflows", "type": "tree", "mode": "040000", "sha": WF_TREE},
        ]}
        report, ordered, _, _ = self.run_pipeline(fx)
        self.assertEqual([(d["scope"], d["path"]) for d in report["workflow_drift"]], [("merge", ".github/ci.py")])
        self.assertFalse(ordered["pulls"][0]["ready"])

    def test_skipped_and_malformed_checks_never_pass(self):
        cases = (
            ("run_skipped", lambda fx: fx.runs[0].__setitem__("conclusion", "skipped")),
            ("run_pending", lambda fx: fx.runs[0].__setitem__("status", "in_progress")),
            ("run_missing_regression", lambda fx: (fx.runs.pop(1), fx.api[f"actions/runs?event=pull_request&head_sha={HEAD}&per_page=100"].__setitem__("total_count", 1))),
            ("dup_run", lambda fx: (fx.runs.append(deepcopy(fx.runs[0]) | {"id": 99}), fx.api[f"actions/runs?event=pull_request&head_sha={HEAD}&per_page=100"].__setitem__("total_count", 3))),
            ("job_skipped", lambda fx: fx.api["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"][0].__setitem__("conclusion", "skipped")),
            ("extra_job", lambda fx: (fx.api["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"].append({"id": 99, "name": "extra", "run_id": 1, "run_attempt": 1, "head_sha": HEAD, "status": "completed", "conclusion": "failure"}), fx.api["actions/runs/1/attempts/1/jobs?per_page=100"].__setitem__("total_count", 2))),
            ("step_skipped", lambda fx: fx.api["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"][0]["steps"][1].__setitem__("conclusion", "skipped")),
            ("step_missing", lambda fx: fx.api["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"][0]["steps"].pop(2)),
            ("step_dup", lambda fx: fx.api["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"][0]["steps"].append(deepcopy(fx.api["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"][0]["steps"][0]))),
            ("wrong_runner", lambda fx: fx.api["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"][0].__setitem__("labels", ["ubuntu-22.04"])),
            ("log_design_skip", lambda fx: fx.logs.__setitem__(f"repos/{REPO}/actions/jobs/1/logs", design_log(u_skip=1))),
            ("log_design_fail", lambda fx: fx.logs.__setitem__(f"repos/{REPO}/actions/jobs/1/logs", design_log(u_fail=1))),
            ("log_design_zero", lambda fx: fx.logs.__setitem__(f"repos/{REPO}/actions/jobs/1/logs", design_log(tools_ran=0))),
            ("log_design_uncompleted", lambda fx: fx.logs.__setitem__(f"repos/{REPO}/actions/jobs/1/logs", design_log(complete_all=False))),
            ("log_design_step_failed", lambda fx: fx.logs.__setitem__(f"repos/{REPO}/actions/jobs/1/logs", design_log(fail_step="docs"))),
            ("log_design_dup_group", lambda fx: fx.logs.__setitem__(f"repos/{REPO}/actions/jobs/1/logs", design_log(dup_group="docs"))),
            ("log_reg_skip", lambda fx: fx.logs.__setitem__(f"repos/{REPO}/actions/jobs/2/logs", regression_log(n_skip=1))),
            ("log_reg_fail", lambda fx: fx.logs.__setitem__(f"repos/{REPO}/actions/jobs/2/logs", regression_log(n_fail=1))),
            ("log_reg_mismatch", lambda fx: fx.logs.__setitem__(f"repos/{REPO}/actions/jobs/2/logs", regression_log(n_pass=832))),
            ("log_reg_unbalanced", lambda fx: fx.logs.__setitem__(f"repos/{REPO}/actions/jobs/2/logs", regression_log(extra_node_tests=True))),
            ("log_reg_failed", lambda fx: fx.logs.__setitem__(f"repos/{REPO}/actions/jobs/2/logs", regression_log(failed=True))),
            ("log_reg_uncompleted", lambda fx: fx.logs.__setitem__(f"repos/{REPO}/actions/jobs/2/logs", regression_log(completed=False))),
            ("log_reg_zero_py", lambda fx: fx.logs.__setitem__(f"repos/{REPO}/actions/jobs/2/logs", regression_log(py_ran=0))),
        )
        for label, mutate in cases:
            with self.subTest(case=label):
                fx = SyntheticGitHub()
                write_valid_review(self.dir)
                mutate(fx)
                _, ordered, _, _ = self.run_pipeline(fx)
                self.assertFalse(ordered["pulls"][0]["ready"])
                self.assertEqual(ordered["pulls"][0]["ready_since_ms"], "不明")

    def test_wrong_head_base_attempt_and_binding_never_pass(self):
        cases = (
            ("run_wrong_head", lambda fx: fx.runs[0].__setitem__("head_sha", OTHER_HEAD)),
            ("check_wrong_head", lambda fx: fx.checks[0].__setitem__("head_sha", OTHER_HEAD)),
            ("check_wrong_app", lambda fx: fx.checks[0].__setitem__("app", {"id": 99})),
            ("check_wrong_url", lambda fx: fx.checks[0].__setitem__("details_url", "https://example.org/x")),
            ("check_wrong_suite", lambda fx: fx.checks[0].__setitem__("check_suite", {"id": 99})),
            ("job_wrong_head", lambda fx: fx.api["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"][0].__setitem__("head_sha", OTHER_HEAD)),
            ("job_wrong_attempt", lambda fx: fx.api["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"][0].__setitem__("run_attempt", 2)),
            ("log_wrong_head", lambda fx: fx.logs.__setitem__(f"repos/{REPO}/actions/jobs/1/logs", design_log(head=OTHER_HEAD))),
            ("log_wrong_base", lambda fx: fx.logs.__setitem__(f"repos/{REPO}/actions/jobs/1/logs", design_log(base=OTHER_BASE))),
            ("log_no_checkout", lambda fx: fx.logs.__setitem__(f"repos/{REPO}/actions/jobs/1/logs", design_log(checkout=False))),
            ("pr_behind", lambda fx: fx.api[f"compare/{BASE}...{HEAD}"].__setitem__("behind_by", 1)),
            ("pr_stale_base", lambda fx: fx.pr["base"].__setitem__("sha", OTHER_BASE)),
            ("pr_non_main", lambda fx: fx.pr["base"].__setitem__("ref", "dev")),
            ("merge_wrong_parent", lambda fx: fx.api[f"commits/{MERGE}"].__setitem__("parents", [{"sha": OTHER_BASE}, {"sha": HEAD}])),
            ("mergeable_false", lambda fx: fx.pr.__setitem__("mergeable", False)),
            ("pr_merged_true", lambda fx: fx.pr.__setitem__("merged", True)),
            ("draft", lambda fx: fx.pr.__setitem__("draft", True)),
        )
        for label, mutate in cases:
            with self.subTest(case=label):
                fx = SyntheticGitHub()
                write_valid_review(self.dir)
                mutate(fx)
                _, ordered, _, _ = self.run_pipeline(fx)
                self.assertFalse(ordered["pulls"][0]["ready"])
                self.assertEqual(ordered["pulls"][0]["ready_since_ms"], "不明")

    def test_review_and_github_review_failures(self):
        # Missing journal.
        fx = SyntheticGitHub()
        _, ordered, _, _ = self.run_pipeline(fx)
        self.assertFalse(ordered["pulls"][0]["ready"])

        # Non-red-team, expired, writer self-review.
        for label, kwargs in (
            ("non_red_team", dict(mission="ordinary")),
            ("expired", dict(expires="2020-01-01T00:00:00Z")),
            ("self_review", dict(family="Codex", writers=("Codex",))),
        ):
            with self.subTest(case=label), TemporaryDirectory() as tmp:
                self.dir = Path(tmp)
                fx = SyntheticGitHub()
                write_valid_review(self.dir, **kwargs)
                _, ordered, _, _ = self.run_pipeline(fx)
                self.assertFalse(ordered["pulls"][0]["ready"])

        # Legacy unhashed markdown row already in the journal fails closed.
        with TemporaryDirectory() as tmp:
            self.dir = Path(tmp)
            fx = SyntheticGitHub()
            write_valid_review(self.dir)
            jpath = self.dir / "1.jsonl"
            lines = [json.loads(line) for line in jpath.read_bytes().splitlines()]
            for row in lines:
                row.pop("source_sha256", None)
            jpath.write_bytes(b"".join(records.encode(row) for row in lines))
            report, ordered, _, _ = self.run_pipeline(fx)
            self.assertFalse(ordered["pulls"][0]["ready"])
            self.assertIn("unreadable_record", [w.get("kind") for w in report["pulls"][0]["next"]])
            self.assertNotIn("作成側", str(ordered["pulls"][0]["next"]))

        # Tampered markdown yields unreadable_record (not writer rejection).
        with TemporaryDirectory() as tmp:
            self.dir = Path(tmp)
            fx = SyntheticGitHub()
            md = write_valid_review(self.dir)
            md.write_bytes(md.read_bytes() + b"\ntampered\n")
            report, ordered, _, _ = self.run_pipeline(fx)
            self.assertFalse(ordered["pulls"][0]["ready"])
            self.assertIn("unreadable_record", [w.get("kind") for w in report["pulls"][0]["next"]])
            self.assertNotIn("作成側", str(ordered["pulls"][0]["next"]))

        # Broken journal line yields unreadable_record even when tree is present.
        with TemporaryDirectory() as tmp:
            self.dir = Path(tmp)
            fx = SyntheticGitHub()
            (self.dir / "1.jsonl").write_bytes(b"{broken\n")
            report, ordered, _, _ = self.run_pipeline(fx)
            self.assertFalse(ordered["pulls"][0]["ready"])
            self.assertIn("unreadable_record", [w.get("kind") for w in report["pulls"][0]["next"]])
            self.assertNotIn("作成側", str(ordered["pulls"][0]["next"]))

        # GitHub reviews: CHANGES_REQUESTED, open_threads, unavailable/hasNextPage.
        for label, node_override, expect_kind in (
            ("changes_requested", {"reviews": {"pageInfo": {"hasNextPage": False}, "nodes": [
                {"state": "CHANGES_REQUESTED", "submittedAt": "2027-01-02T08:50:00Z", "author": {"login": "rev"}, "commit": {"oid": HEAD}},
            ]}, "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": []}}, "reject"),
            ("open_thread", {"reviews": {"pageInfo": {"hasNextPage": False}, "nodes": []},
                             "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": [{"isResolved": False}]}}, "reject"),
            ("has_next_page", {"reviews": {"pageInfo": {"hasNextPage": True}, "nodes": []},
                               "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": []}}, "github_reviews"),
        ):
            with self.subTest(case=label), TemporaryDirectory() as tmp:
                self.dir = Path(tmp)
                fx = SyntheticGitHub()
                write_valid_review(self.dir)
                fx.graphql_by_pr[1] = node_override
                report, ordered, _, _ = self.run_pipeline(fx)
                self.assertFalse(ordered["pulls"][0]["ready"])
                self.assertIn(expect_kind, [w.get("kind") for w in report["pulls"][0]["next"]])
                if expect_kind == "github_reviews":
                    self.assertNotIn("作成側", str(ordered["pulls"][0]["next"]))

        # Closed CHANGES_REQUESTED by same author with later APPROVED on HEAD passes.
        with TemporaryDirectory() as tmp:
            self.dir = Path(tmp)
            fx = SyntheticGitHub()
            write_valid_review(self.dir)
            fx.graphql_by_pr[1] = {
                "reviews": {"pageInfo": {"hasNextPage": False}, "nodes": [
                    {"state": "CHANGES_REQUESTED", "submittedAt": "2027-01-02T08:50:00Z", "author": {"login": "rev"}, "commit": {"oid": HEAD}},
                    {"state": "APPROVED", "submittedAt": "2027-01-02T08:59:00Z", "author": {"login": "rev"}, "commit": {"oid": HEAD}},
                ]},
                "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": []},
            }
            _, ordered, _, _ = self.run_pipeline(fx)
            self.assertTrue(ordered["pulls"][0]["ready"])

    def test_fault_and_toctou_injection(self):
        # 1. main moves during report -> raises.
        fx = SyntheticGitHub()
        write_valid_review(self.dir)
        seen_main = [0]

        def move_main(rel):
            if rel == "git/ref/heads/main":
                seen_main[0] += 1
                if seen_main[0] == 2:
                    fx.api["git/ref/heads/main"]["object"]["sha"] = OTHER_BASE

        with self.assertRaisesRegex(ValueError, "main moved during report"):
            self.run_pipeline(fx, json_hook=move_main)

        # 2. PR moves during report -> held, tree cleared.
        fx = SyntheticGitHub()
        write_valid_review(self.dir)
        seen_pr = [0]

        def move_pr(rel):
            if rel == "pulls/1":
                seen_pr[0] += 1
                if seen_pr[0] == 2:
                    fx.pr["head"]["sha"] = OTHER_HEAD

        report, ordered, _, _ = self.run_pipeline(fx, json_hook=move_pr)
        self.assertFalse(ordered["pulls"][0]["ready"])
        self.assertIsNone(report["pulls"][0]["tree"])

        # 3. Actions run changes during check -> unavailable.
        fx = SyntheticGitHub()
        write_valid_review(self.dir)
        seen_runs = [0]

        def move_run(rel):
            if rel == f"actions/runs?event=pull_request&head_sha={HEAD}&per_page=100":
                seen_runs[0] += 1
                if seen_runs[0] == 2:
                    fx.runs[0]["run_attempt"] = 2

        _, ordered, _, _ = self.run_pipeline(fx, json_hook=move_run)
        self.assertFalse(ordered["pulls"][0]["ready"])

        # 4. Journal modified during verification -> unreadable_record.
        fx = SyntheticGitHub()
        write_valid_review(self.dir)
        journal_path = self.dir / "1.jsonl"
        orig_check = gate.check_review

        def mutate_journal(*args, **kwargs):
            orig_check(*args, **kwargs)
            journal_path.write_bytes(journal_path.read_bytes() + b"\n")

        with patch.object(gate, "check_review", mutate_journal):
            report, ordered, _, _ = self.run_pipeline(fx)
        self.assertFalse(ordered["pulls"][0]["ready"])
        self.assertIn("unreadable_record", [w.get("kind") for w in report["pulls"][0]["next"]])

        # 5. External errors fail closed without crashing.
        for label, setup in (
            ("log_error", lambda f: f.logs.__setitem__(f"repos/{REPO}/actions/jobs/1/logs", OSError("timeout"))),
            ("runs_error", lambda f: f.api.__setitem__(f"actions/runs?event=pull_request&head_sha={HEAD}&per_page=100", OSError("503"))),
            ("graphql_error", lambda f: f.graphql_by_pr.__setitem__(1, OSError("net"))),
        ):
            with self.subTest(case=label):
                fx = SyntheticGitHub()
                write_valid_review(self.dir)
                setup(fx)
                _, ordered, _, _ = self.run_pipeline(fx)
                self.assertFalse(ordered["pulls"][0]["ready"])

    def test_cli_warns_on_drift_and_refuses_checkout_journal(self):
        # Journal inside checkout refused.
        inside = reporter.ROOT / "tools"
        err = StringIO()
        with patch("sys.argv", ["pr_report.py", REPO, str(inside)]), redirect_stderr(err):
            code = reporter.main()
        self.assertEqual(code, 1)
        self.assertIn("separate review directory", err.getvalue())

        # Valid --out (outside journal dir) with drift emits warning on stderr.
        with TemporaryDirectory() as out_tmp:
            fx = SyntheticGitHub()
            fx.api[f"git/trees/{WF_TREE}"]["tree"][0]["sha"] = "9" * 40
            out_path = Path(out_tmp) / "report.json"
            err = StringIO()
            with patch("sys.argv", ["pr_report.py", REPO, str(self.dir), "--pr", "1", "--out", str(out_path)]), \
                    patch.object(reporter, "generate", return_value=reporter.generate(
                        REPO, self.dir, numbers=[1], read_json=fx.read_json,
                        read_text=fx.read_text, graphql=fx.graphql, clock=lambda: NOW,
                    )), redirect_stderr(err):
                code = reporter.main()
            self.assertEqual(code, 0)
            self.assertIn("warning: workflow drift detected (.github/workflows/design.yml)", err.getvalue())
            loaded = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(loaded["workflow_drift"][0]["path"], ".github/workflows/design.yml")

    def _add_pr2(self, fx, *, head2="4" * 40, tree2="5" * 40, merge2="6" * 40, review=True):
        pr2 = {
            "number": 2, "state": "open", "draft": False, "merged": False, "mergeable": True,
            "merge_commit_sha": merge2,
            "base": {"ref": "main", "sha": BASE, "repo": {"full_name": REPO}},
            "head": {"ref": "feat/y", "sha": head2},
            "updated_at": PR_UPDATED,
        }
        fx.api["pulls?state=open&sort=created&direction=asc&per_page=100"].append({"number": 2})
        fx.api["pulls/2"] = pr2
        fx.api[f"commits/{merge2}"] = {"parents": [{"sha": BASE}, {"sha": head2}], "commit": {"tree": {"sha": tree2}}}
        fx.api[f"compare/{BASE}...{head2}"] = {"behind_by": 0}
        fx.api[f"git/trees/{head2}"] = {"truncated": False, "tree": [{"path": ".github", "type": "tree", "mode": "040000", "sha": GH_TREE}]}
        fx.api[f"git/trees/{tree2}"] = {"truncated": False, "tree": [{"path": ".github", "type": "tree", "mode": "040000", "sha": GH_TREE}]}
        runs2, checks2 = [], []
        for idx, (name, path) in enumerate(reporter.REQUIRED_WORKFLOWS.items(), 3):
            run = {
                "id": idx, "path": path, "event": "pull_request", "repository": {"full_name": REPO},
                "head_sha": head2, "run_attempt": 1, "check_suite_id": idx,
                "status": "completed", "conclusion": "success", "pull_requests": [pr2],
            }
            runs2.append(run)
            fx.api[f"actions/runs/{idx}"] = run
            checks2.append({
                "id": idx, "name": name, "app": {"id": gate.ACTIONS_APP}, "head_sha": head2,
                "check_suite": {"id": idx}, "status": "completed", "conclusion": "success",
                "details_url": f"https://github.com/{REPO}/actions/runs/{idx}/job/{idx}",
            })
            fx.api[f"actions/runs/{idx}/attempts/1/jobs?per_page=100"] = {
                "total_count": 1,
                "jobs": [{
                    "id": idx, "name": name, "run_id": idx, "run_attempt": 1, "head_sha": head2,
                    "status": "completed", "conclusion": "success",
                    "labels": [reporter.REQUIRED_RUNNERS[name]],
                    "steps": [{"name": s, "status": "completed", "conclusion": "success"}
                              for s in reporter.REQUIRED_STEPS[name]],
                }],
            }
        fx.api[f"actions/runs?event=pull_request&head_sha={head2}&per_page=100"] = {"total_count": 2, "workflow_runs": runs2}
        fx.api[f"commits/{head2}/check-runs?filter=latest&per_page=100"] = {"total_count": 2, "check_runs": checks2}
        fx.logs[f"repos/{REPO}/actions/jobs/3/logs"] = design_log(head2, BASE)
        fx.logs[f"repos/{REPO}/actions/jobs/4/logs"] = regression_log(head2, BASE)
        fx.graphql_by_pr[2] = {
            "reviews": {"pageInfo": {"hasNextPage": False}, "nodes": []},
            "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": []},
        }
        if review:
            write_valid_review(self.dir, pr=2, base=BASE, head=head2, tree=tree2)
        return head2, tree2

    def test_input_table_null_empty_wrong_type_and_wrong_kind(self):
        # evaluate_ci fails closed on null, empty, wrong types, and non-dict rows.
        for bad in (None, "", [], {}, 123, True, "bad",
                    {"total_count": 1, "workflow_runs": ["bad"]},
                    {"total_count": 1, "workflow_runs": [None]}):
            with self.subTest(ci_runs=bad):
                def get_bad(path, payload=bad):
                    if "actions/runs?" in path:
                        return payload
                    return {"total_count": 0, "check_runs": []}
                rows = reporter.evaluate_ci(get_bad, lambda _: "", REPO, 1, BASE, HEAD, [])
                self.assertEqual([r["ci"]["state"] for r in rows[0]], ["unavailable", "unavailable"])

        # evaluate_review fails closed on null, empty, wrong types, and wrong journal record kinds.
        for bad_gh in (None, "", [], {}, 123, True, "bad",
                       {"open_threads": 0, "reviews": ["bad"]},
                       {"open_threads": True, "reviews": []}):
            with self.subTest(gh_reviews=bad_gh):
                review, nxt, _ = reporter.evaluate_review(self.dir, REPO, 1, BASE, HEAD, TREE, bad_gh, NOW)
                self.assertNotEqual(review["state"], "pass")
                self.assertIn("github_reviews", [w["kind"] for w in nxt])

        # Journal containing only writers (no verdict) stays missing / not pass.
        records.append(self.dir, 1, {
            "pr": 1, "id": "w-only", "kind": "writers", "head": HEAD,
            "families": ["Codex"], "complete": True, "verified": True,
            "at": "2027-01-02T08:50:00Z", "source": "writers",
        })
        valid_gh = {"open_threads": 0, "reviews": []}
        review, nxt, _ = reporter.evaluate_review(self.dir, REPO, 1, BASE, HEAD, TREE, valid_gh, NOW)
        self.assertEqual(review["state"], "missing")
        self.assertIn("review", [w["kind"] for w in nxt])

        # Journal containing a wrong record kind (check) where a verdict is expected fails closed.
        with TemporaryDirectory() as tmp2:
            d2 = Path(tmp2)
            records.append(d2, 1, {
                "pr": 1, "id": "w-1", "kind": "writers", "head": HEAD,
                "families": ["Codex"], "complete": True, "verified": True,
                "at": "2027-01-02T08:50:00Z", "source": "writers",
            })
            (d2 / "1.jsonl").write_text(
                (d2 / "1.jsonl").read_text(encoding="utf-8")
                + json.dumps({"pr": 1, "id": "c-1", "kind": "check", "head": HEAD, "result": "pass"}) + "\n",
                encoding="utf-8",
            )
            review, _, _ = reporter.evaluate_review(d2, REPO, 1, BASE, HEAD, TREE, valid_gh, NOW)
            self.assertNotEqual(review["state"], "pass")

        # Unverified resolved record must NOT clear a verified rejection (both tree=None and tree!=None).
        with TemporaryDirectory() as tmp3:
            d3 = Path(tmp3)
            write_valid_review(d3, pr=1, result="reject")
            res_md = d3 / "pr1-res.md"
            res_bytes = (
                "# PR #1 RESOLVED\n\n"
                f"- 基準: {BASE}\n"
                f"- 対象: {HEAD}\n"
                f"- 予定ツリー: {TREE}\n"
                "- 査読系列: Claude\n"
                "- 判定: RESOLVED\n\n"
                "## 単体\n確認済み。\n\n## 結合\n確認済み。\n"
            ).encode("utf-8")
            res_md.write_bytes(res_bytes)
            records.append(d3, 1, {
                "repository": REPO, "pr": 1, "id": "res-1", "kind": "external",
                "source": "pr1-res.md", "source_sha256": hashlib.sha256(res_bytes).hexdigest(),
                "at": "2027-01-02T08:59:00Z", "verified": False, "independent": False,
                "mission": "red-team", "result": "resolved", "resolves": ["r-1"],
                "revoked": False, "family": "Claude", "base": BASE, "head": HEAD, "tree": TREE,
                "component": "pr1-res.md#単体", "composition": "pr1-res.md#結合",
                "expires": "2100-01-01T00:00:00Z",
            })
            for t_val in (None, TREE):
                with self.subTest(unverified_resolved_tree=t_val):
                    rev, nxt, _ = reporter.evaluate_review(d3, REPO, 1, BASE, HEAD, t_val, valid_gh, NOW)
                    self.assertEqual(rev["state"], "rejected")
                    self.assertTrue(rev["unresolved"])
                    self.assertIn("reject", [w["kind"] for w in nxt])

        # generate fails closed on wrong repo types / empty / bad PR numbers.
        for bad_repo in (None, "", [], {}, 123, True, "bad"):
            with self.subTest(bad_repo=bad_repo), self.assertRaises(ValueError):
                reporter.generate(bad_repo, self.dir, numbers=[1])
        for bad_nums in ([0], [-1], [True], ["1"], [1, 1]):
            with self.subTest(bad_nums=bad_nums), self.assertRaises(ValueError):
                reporter.generate(REPO, self.dir, numbers=bad_nums)

    def test_paired_faults_isolate_pr2_and_preserve_pr1(self):
        head2 = "4" * 40
        bad_tree = "8" * 40
        for label in ("api_failure", "head_drift", "journal_toctou"):
            with self.subTest(fault=label), TemporaryDirectory() as tmp:
                self.dir = Path(tmp)
                fx = SyntheticGitHub()
                write_valid_review(self.dir, pr=1)
                self._add_pr2(fx, head2=head2)
                orig_check = gate.check_review
                if label == "api_failure":
                    fx.api["pulls/2"] = OSError("boom")
                elif label == "head_drift":
                    fx.api[f"git/trees/{head2}"]["tree"][0]["sha"] = bad_tree
                    fx.api[f"git/trees/{bad_tree}"] = {"truncated": False, "tree": [
                        {"path": "ci.py", "type": "blob", "mode": "100644", "sha": "9" * 40},
                        {"path": "workflows", "type": "tree", "mode": "040000", "sha": WF_TREE},
                    ]}
                else:
                    journal2 = self.dir / "2.jsonl"

                    def mutate_pr2(data, repo, number, *args, **kwargs):
                        orig_check(data, repo, number, *args, **kwargs)
                        if number == 2:
                            journal2.write_bytes(journal2.read_bytes() + b"\n")

                    with patch.object(gate, "check_review", mutate_pr2):
                        report, ordered, timed, page = self.run_pipeline(fx)
                    by_pr = {r["pr"]: r for r in report["pulls"]}
                    ord_pr = {r["number"]: r for r in ordered["pulls"]}
                    self.assertTrue(ord_pr[1]["ready"], by_pr[1]["next"])
                    self.assertEqual(ord_pr[1]["ready_since_ms"], NOW_MS)
                    self.assertFalse(ord_pr[2]["ready"])
                    self.assertIn("unreadable_record", [w["kind"] for w in by_pr[2]["next"]])
                    self.assertIn("うち合流可 1件", page)
                    continue

                report, ordered, timed, page = self.run_pipeline(fx)
                by_pr = {r["pr"]: r for r in report["pulls"]}
                ord_pr = {r["number"]: r for r in ordered["pulls"]}
                self.assertTrue(ord_pr[1]["ready"], by_pr[1]["next"])
                self.assertEqual(ord_pr[1]["ready_since_ms"], NOW_MS)
                self.assertFalse(ord_pr[2]["ready"])
                self.assertEqual(ord_pr[2]["ready_since_ms"], "不明")
                self.assertIn("うち合流可 1件", page)
                if label == "head_drift":
                    self.assertIn("警告: ワークフロー定義が照合済みの版と不一致（#2 .github/ci.py）", page)

    def test_documented_cli_procedure_second_pr_and_resume_after_stop(self):
        with TemporaryDirectory() as ext:
            ext_dir = Path(ext)
            state_db = ext_dir / "intake.sqlite3"
            policy_path = ext_dir / "policy.json"
            report_path = ext_dir / "report.json"
            intake_path = ext_dir / "intake.json"
            out_buf = StringIO()
            t1, t2, t3 = NOW_MS, NOW_MS + 60_000, NOW_MS + 120_000
            head2 = "4" * 40
            bad_tree = "8" * 40
            now_dt = [datetime.fromtimestamp(t1 / 1000, tz=timezone.utc)]
            now_ns = [t1 * 1_000_000]

            class FakeDT(datetime):
                @classmethod
                def now(cls, tz=None):
                    return now_dt[0].astimezone(tz) if tz else now_dt[0]

            def make_snapshot(nums, heads):
                return {
                    "repo": REPO, "base": BASE, "last": max(nums), "gaps": [], "invalid_issues": [],
                    "missing_pulls": [],
                    "issues": {str(n): {"state": "open", "updated": PR_UPDATED, "digest": f"{n:064x}",
                                        "url": f"https://github.com/{REPO}/issues/{n}"} for n in nums},
                    "pulls": [{"number": n, "head": h, "draft": False, "branch": f"feat/{n}",
                               "target": "main", "owner": REPO, "updated": PR_UPDATED} for n, h in zip(nums, heads)],
                }

            class Buf(StringIO):
                def reconfigure(self, **_kwargs):
                    pass

            def run_cli(fn, argv):
                buf = Buf()
                err = Buf()
                code = 0
                with patch("sys.argv", argv), redirect_stdout(buf), redirect_stderr(err):
                    try:
                        ret = fn()
                        if isinstance(ret, int):
                            code = ret
                    except SystemExit as exc:
                        code = exc.code if isinstance(exc.code, int) else 1
                return code, buf.getvalue(), err.getvalue()

            fx = SyntheticGitHub()
            write_valid_review(self.dir, pr=1)
            policy_path.write_text(json.dumps({
                "repo": REPO,
                "rules": [{"number": 1, "head": HEAD, "kind": "candidate"}],
            }), encoding="utf-8")

            orig_generate = reporter.generate
            orig_order = intake.order

            def wrapped_generate(repo, directory, *, numbers=None):
                return orig_generate(
                    repo, directory, numbers=numbers,
                    read_json=fx.read_json, read_text=fx.read_text,
                    graphql=fx.graphql, clock=lambda: now_dt[0],
                )

            with patch.object(reporter, "generate", wrapped_generate), \
                    patch.object(intake, "order", lambda s, p, r: orig_order(s, p, r, contains=lambda a, b: False)), \
                    patch.object(intake, "collect", lambda *a, **k: make_snapshot([1], [HEAD])), \
                    patch.object(intake.time, "time_ns", lambda: now_ns[0]):
                # 1. First PR via documented CLI -> --state -> --accept.
                rc, _, err = run_cli(reporter.main, ["pr_report.py", REPO, str(self.dir), "--out", str(report_path)])
                self.assertEqual((rc, err), (0, ""))
                rc, out, _ = run_cli(intake.main, ["issue_intake.py", str(policy_path), "--state", str(state_db), "--report", str(report_path)])
                self.assertEqual(rc, 0)
                first = json.loads(out)
                self.assertEqual(first["integration"]["pulls"][0]["ready_since_ms"], t1)
                rc, _, _ = run_cli(intake.main, ["issue_intake.py", str(policy_path), "--state", str(state_db), "--accept", first["receipt"]])
                self.assertEqual(rc, 0)

                # 2. Add 2nd PR with head drift + simulate stopped scan (no --accept): PR #1 keeps t1.
                self._add_pr2(fx, head2=head2)
                fx.api[f"git/trees/{head2}"]["tree"][0]["sha"] = bad_tree
                fx.api[f"git/trees/{bad_tree}"] = {"truncated": False, "tree": [
                    {"path": "ci.py", "type": "blob", "mode": "100644", "sha": "9" * 40},
                    {"path": "workflows", "type": "tree", "mode": "040000", "sha": WF_TREE},
                ]}
                policy_path.write_text(json.dumps({
                    "repo": REPO,
                    "rules": [{"number": 1, "head": HEAD, "kind": "candidate"},
                              {"number": 2, "head": head2, "kind": "candidate"}],
                }), encoding="utf-8")
                now_dt[0] = datetime.fromtimestamp(t2 / 1000, tz=timezone.utc)
                now_ns[0] = t2 * 1_000_000
                with patch.object(intake, "collect", lambda *a, **k: make_snapshot([1, 2], [HEAD, head2])):
                    rc, _, err = run_cli(reporter.main, ["pr_report.py", REPO, str(self.dir), "--out", str(report_path)])
                    self.assertEqual(rc, 0)
                    self.assertIn("warning: workflow drift detected (.github/ci.py)", err)
                    rc, out, _ = run_cli(intake.main, ["issue_intake.py", str(policy_path), "--state", str(state_db), "--report", str(report_path)])
                    self.assertEqual(rc, 0)
                    stopped = json.loads(out)
                    by_pr = {r["number"]: r for r in stopped["integration"]["pulls"]}
                    self.assertEqual(by_pr[1]["ready_since_ms"], t1)
                    self.assertEqual(by_pr[2]["ready_since_ms"], "不明")
                    # Concurrent Position.offer collision: second writer fails, first offer preserved.
                    pos = intake.Position(state_db, REPO)
                    seen_before = pos.unused()
                    with self.assertRaisesRegex(ValueError, "another output was saved during the scan"):
                        pos.offer(first["receipt"], dict(stopped["checkpoint"], extra="race"), stopped["timing"], False, "stale-seen")
                    self.assertEqual(pos.unused(), seen_before)

                # 3. Restore PR #2 drift, resume scan without having accepted stopped, then --accept.
                fx.api[f"git/trees/{head2}"]["tree"][0]["sha"] = GH_TREE
                now_dt[0] = datetime.fromtimestamp(t3 / 1000, tz=timezone.utc)
                now_ns[0] = t3 * 1_000_000
                with patch.object(intake, "collect", lambda *a, **k: make_snapshot([1, 2], [HEAD, head2])):
                    # Concurrent stale-offer attempt is refused, then re-scan succeeds cleanly.
                    rc, _, err = run_cli(reporter.main, ["pr_report.py", REPO, str(self.dir), "--out", str(report_path)])
                    self.assertEqual((rc, err), (0, ""))
                    rc, out, _ = run_cli(intake.main, ["issue_intake.py", str(policy_path), "--state", str(state_db), "--report", str(report_path)])
                    self.assertEqual(rc, 0)
                    resumed = json.loads(out)
                    by_pr = {r["number"]: r for r in resumed["integration"]["pulls"]}
                    self.assertEqual(by_pr[1]["ready_since_ms"], t1)
                    self.assertEqual(by_pr[2]["ready_since_ms"], t3)
                    self.assertTrue(resumed["detected"])
                    rc, _, _ = run_cli(intake.main, ["issue_intake.py", str(policy_path), "--state", str(state_db), "--accept", resumed["receipt"]])
                    self.assertEqual(rc, 0)

                # 4. current_state.main renders both PRs as 合流可.
                intake_path.write_text(out, encoding="utf-8")
                rc, rendered, err = run_cli(current_state.main, ["current_state.py", str(intake_path)])
                self.assertEqual((rc, err), (0, ""))
                self.assertIn("Open PR 2件、うち合流可 2件", rendered)
                self.assertNotIn("警告: ワークフロー定義が照合済みの版と不一致", rendered)

    def test_m1_phase2_barrier_catches_mid_scan_changes_at_every_call(self):
        def write_pr1_verdict(vid, fname, family, result, withdraws=None):
            md = self.dir / fname
            md_bytes = (
                f"# PR #1 {result.upper()}\n\n"
                f"- 基準: {BASE}\n- 対象: {HEAD}\n- 予定ツリー: {TREE}\n"
                f"- 査読系列: {family}\n- 判定: {result.upper()}\n"
            ).encode("utf-8")
            md.write_bytes(md_bytes)
            row = {
                "repository": REPO, "pr": 1, "id": vid, "kind": "external",
                "source": fname, "source_sha256": hashlib.sha256(md_bytes).hexdigest(),
                "at": "2027-01-02T08:59:30Z", "verified": True, "independent": True,
                "mission": "red-team", "result": result,
                "revoked": False, "family": family, "base": BASE, "head": HEAD, "tree": TREE,
            }
            if withdraws:
                row["withdraws"] = withdraws
            records.append(self.dir, 1, row)

        # (a) 2-PR scan: rejection, withdrawal, CI re-run, or GitHub CHANGES_REQUESTED on PR #1
        # right before pulls/2 -> PR #1 held, PR #2 stays ready.
        for kind in ("reject_journal", "withdraw_journal", "journal_trailing_nl", "md_tampered", "ci_rerun", "gh_changes"):
            with self.subTest(change=kind), TemporaryDirectory() as tmp:
                self.dir = Path(tmp)
                fx = SyntheticGitHub()
                md1 = write_valid_review(self.dir, pr=1)
                self._add_pr2(fx)
                fired = [False]

                def hook(rel, k=kind, md_path=md1):
                    if rel == "pulls/2" and not fired[0]:
                        fired[0] = True
                        if k == "reject_journal":
                            write_pr1_verdict("rej-1", "pr1-rej.md", "Google", "reject")
                        elif k == "withdraw_journal":
                            write_pr1_verdict("wd-1", "pr1-wd.md", "Claude", "withdrawn", withdraws="r-1")
                        elif k == "journal_trailing_nl":
                            j1 = self.dir / "1.jsonl"
                            j1.write_bytes(j1.read_bytes() + b"\n")
                        elif k == "md_tampered":
                            md_path.write_bytes(md_path.read_bytes() + b"\ntampered\n")
                        elif k == "ci_rerun":
                            fx.runs[0]["run_attempt"] = 2
                        elif k == "gh_changes":
                            fx.graphql_by_pr[1]["reviews"]["nodes"].append({
                                "state": "CHANGES_REQUESTED", "submittedAt": "2027-01-02T08:59:30Z",
                                "author": {"login": "rev"}, "commit": {"oid": HEAD},
                            })

                _, ordered, _, _ = self.run_pipeline(fx, json_hook=hook)
                by_pr = {r["number"]: r for r in ordered["pulls"]}
                self.assertFalse(by_pr[1]["ready"], f"{kind} missed")
                self.assertTrue(by_pr[2]["ready"], f"{kind} spilled to PR 2")

        # (b) 1-PR brute force: inject a journal rejection at every single external call point (0 missed).
        with TemporaryDirectory() as tmp:
            self.dir = Path(tmp)
            fx_count = SyntheticGitHub()
            write_valid_review(self.dir, pr=1)
            calls = [0]
            rep0, _, _, _ = self.run_pipeline(
                fx_count,
                json_hook=lambda _r: calls.__setitem__(0, calls[0] + 1),
                text_hook=lambda _p: calls.__setitem__(0, calls[0] + 1),
                gql_hook=lambda _n: calls.__setitem__(0, calls[0] + 1),
            )
            self.assertTrue(rep0["pulls"][0]["ready"])
            total_calls = calls[0]
        self.assertGreater(total_calls, 10)
        for target in range(1, total_calls + 1):
            with self.subTest(call_idx=target), TemporaryDirectory() as tmp:
                self.dir = Path(tmp)
                fx = SyntheticGitHub()
                write_valid_review(self.dir, pr=1)
                idx = [0]

                def maybe_inject():
                    idx[0] += 1
                    if idx[0] == target:
                        write_pr1_verdict("rej-1", "pr1-rej.md", "Google", "reject")

                _, ordered, _, _ = self.run_pipeline(
                    fx,
                    json_hook=lambda _r: maybe_inject(),
                    text_hook=lambda _p: maybe_inject(),
                    gql_hook=lambda _n: maybe_inject(),
                )
                self.assertFalse(ordered["pulls"][0]["ready"], f"missed rejection at call {target}/{total_calls}")

        # (c) Mutation of 1.jsonl during Phase 2 check_review is caught by the final journal-byte barrier.
        with TemporaryDirectory() as tmp:
            self.dir = Path(tmp)
            fx = SyntheticGitHub()
            write_valid_review(self.dir, pr=1)
            j1 = self.dir / "1.jsonl"
            orig_check = gate.check_review
            seen_checks = [0]

            def mutate_on_phase2(*args, **kwargs):
                seen_checks[0] += 1
                orig_check(*args, **kwargs)
                if seen_checks[0] == 2:
                    j1.write_bytes(j1.read_bytes() + b"\n")

            with patch.object(gate, "check_review", mutate_on_phase2):
                report, ordered, _, _ = self.run_pipeline(fx)
            self.assertEqual(seen_checks[0], 2)
            self.assertFalse(ordered["pulls"][0]["ready"])
            self.assertIn("unreadable_record", [w["kind"] for w in report["pulls"][0]["next"]])

    def test_m2_l1_l2_l3_l4_l5_l6_l7_l10_l11_regressions(self):
        # M2: --pr 1 --pr 17 where #17 GraphQL returns error (e.g. Issue number) preserves PR #1 ready_since_ms.
        fx = SyntheticGitHub()
        write_valid_review(self.dir, pr=1)
        fx.api["pulls/17"] = OSError("not a PR")
        fx.graphql_by_pr[17] = {"errors": [{"message": "Could not resolve PullRequest"}]}
        _, ordered, _, _ = self.run_pipeline(fx, numbers=[1, 17])
        by_pr = {r["number"]: r for r in ordered["pulls"]}
        self.assertTrue(by_pr[1]["ready"])
        self.assertEqual(by_pr[1]["ready_since_ms"], NOW_MS)
        self.assertFalse(by_pr[17]["ready"])

        # M2b: partial GraphQL response containing both errors and valid data still holds ONLY PR #2.
        with TemporaryDirectory() as tmp:
            self.dir = Path(tmp)
            fx = SyntheticGitHub()
            write_valid_review(self.dir, pr=1)
            self._add_pr2(fx)
            fx.graphql_by_pr[2] = {
                "errors": [{"message": "partial"}],
                "data": {"repository": {"pullRequest": {
                    "reviews": {"pageInfo": {"hasNextPage": False}, "nodes": []},
                    "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": []},
                }}},
            }
            report, ordered, _, _ = self.run_pipeline(fx)
            by_pr = {r["number"]: r for r in ordered["pulls"]}
            rep_pr = {r["pr"]: r for r in report["pulls"]}
            self.assertTrue(by_pr[1]["ready"])
            self.assertFalse(by_pr[2]["ready"])
            self.assertIn("github_reviews", [w["kind"] for w in rep_pr[2]["next"]])

        # L1: malformed PR #2 payloads (null base/head, null review node, list on 2nd pulls/2) never crash PR #1.
        for label, setup in (
            ("base_null", lambda f: f.api["pulls/2"].__setitem__("base", None)),
            ("head_null", lambda f: f.api["pulls/2"].__setitem__("head", None)),
            ("review_node_null", lambda f: f.graphql_by_pr[2]["reviews"]["nodes"].append(None)),
            ("second_pull_list", None),
        ):
            with self.subTest(l1=label), TemporaryDirectory() as tmp:
                self.dir = Path(tmp)
                fx = SyntheticGitHub()
                write_valid_review(self.dir, pr=1)
                self._add_pr2(fx)
                if label == "second_pull_list":
                    seen2 = [0]

                    def break_p2(rel):
                        if rel == "pulls/2":
                            seen2[0] += 1
                            if seen2[0] == 2:
                                fx.api["pulls/2"] = []

                    _, ordered, _, _ = self.run_pipeline(fx, json_hook=break_p2)
                else:
                    setup(fx)
                    _, ordered, _, _ = self.run_pipeline(fx)
                by_pr = {r["number"]: r for r in ordered["pulls"]}
                self.assertTrue(by_pr[1]["ready"])
                self.assertFalse(by_pr[2]["ready"])

        # L2: mid-scan base.ref, mergeable, draft, state, base.sha, merge_commit_sha changes hold PR.
        for label, mutate in (
            ("base_ref", lambda p: p["base"].__setitem__("ref", "dev")),
            ("mergeable", lambda p: p.__setitem__("mergeable", False)),
            ("draft", lambda p: p.__setitem__("draft", True)),
            ("closed", lambda p: p.__setitem__("state", "closed")),
            ("base_sha", lambda p: p["base"].__setitem__("sha", OTHER_BASE)),
            ("merge_commit_sha", lambda p: p.__setitem__("merge_commit_sha", OTHER_HEAD)),
        ):
            with self.subTest(l2=label), TemporaryDirectory() as tmp:
                self.dir = Path(tmp)
                fx = SyntheticGitHub()
                write_valid_review(self.dir, pr=1)
                seen1 = [0]

                def change_pr(rel, fn=mutate):
                    if rel == "pulls/1":
                        seen1[0] += 1
                        if seen1[0] == 2:
                            fn(fx.pr)

                _, ordered, _, _ = self.run_pipeline(fx, json_hook=change_pr)
                self.assertFalse(ordered["pulls"][0]["ready"])

        # L3: head tree read error produces NO workflow_drift and asks to re-fetch tree.
        with TemporaryDirectory() as tmp:
            self.dir = Path(tmp)
            fx = SyntheticGitHub()
            write_valid_review(self.dir, pr=1)
            fx.api[f"git/trees/{HEAD}"] = OSError("net")
            report, ordered, _, page = self.run_pipeline(fx)
            self.assertEqual(report["workflow_drift"], [])
            self.assertFalse(ordered["pulls"][0]["ready"])
            self.assertIn("ワークフロー定義のツリーを再取得", str(report["pulls"][0]["next"]))
            self.assertNotIn("照合版を更新", str(report["pulls"][0]["next"]))
            self.assertNotIn("警告: ワークフロー定義が照合済みの版と不一致", page)

        # L4 & L5: --out guards reject journal path, directory, missing parent, and write failure without leaking path.
        with TemporaryDirectory() as ext:
            ext_dir = Path(ext)
            jdir = ext_dir / "journals"
            jdir.mkdir()
            jfile = jdir / "1.jsonl"
            jfile.write_text("KEEP\n", encoding="utf-8")
            prev = ext_dir / "prev.json"
            prev.write_text('{"keep": true}\n', encoding="utf-8")
            missing_parent = ext_dir / "nope" / "r.json"

            out_dir = ext_dir / "out_dir"
            out_dir.mkdir()
            for bad_out, want_msg in (
                (jfile, "output path must be outside the review directory"),
                (ext_dir, "output path must be outside the review directory"),
                (out_dir, "cannot write report"),
                (missing_parent, "cannot write report"),
            ):
                err = StringIO()
                with patch("sys.argv", ["pr_report.py", REPO, str(jdir), "--out", str(bad_out)]), \
                        patch.object(reporter, "generate", side_effect=AssertionError("must not call generate")), \
                        redirect_stderr(err):
                    rc = reporter.main()
                self.assertEqual(rc, 1)
                self.assertIn(want_msg, err.getvalue())
                self.assertNotIn(str(ext_dir), err.getvalue())
            self.assertEqual(jfile.read_text(encoding="utf-8"), "KEEP\n")

            fx = SyntheticGitHub()
            err = StringIO()
            with patch("sys.argv", ["pr_report.py", REPO, str(jdir), "--pr", "1", "--out", str(prev)]), \
                    patch.object(reporter, "generate", return_value=reporter.generate(
                        REPO, jdir, numbers=[1], read_json=fx.read_json,
                        read_text=fx.read_text, graphql=lambda q, v: fx.graphql(q, v), clock=lambda: NOW,
                    )), patch.object(reporter, "_write_atomic", side_effect=PermissionError(str(prev))), \
                    redirect_stderr(err):
                rc = reporter.main()
            self.assertEqual(rc, 1)
            self.assertIn("hold: cannot write report (PermissionError)", err.getvalue())
            self.assertNotIn(str(prev), err.getvalue())
            self.assertEqual(prev.read_text(encoding="utf-8"), '{"keep": true}\n')

            # L6: missing or non-directory journal path exits 1 (never "missing" / unreviewed).
            f_not_dir = ext_dir / "file.txt"
            f_not_dir.write_text("x", encoding="utf-8")
            for bad_dir in (ext_dir / "missing-dir", f_not_dir):
                err = StringIO()
                with patch("sys.argv", ["pr_report.py", REPO, str(bad_dir)]), redirect_stderr(err):
                    self.assertEqual(reporter.main(), 1)
                with self.assertRaisesRegex(ValueError, "review directory"):
                    reporter.generate(REPO, bad_dir, numbers=[1])

        # L7: lowercase repo vs mixed-case response reports casing mismatch clearly.
        with TemporaryDirectory() as tmp:
            self.dir = Path(tmp)
            fx = SyntheticGitHub()
            write_valid_review(self.dir, pr=1)
            fx.pr["base"]["repo"]["full_name"] = "Example/Project"
            report, ordered, _, _ = self.run_pipeline(fx)
            self.assertFalse(ordered["pulls"][0]["ready"])
            self.assertIn("大文字・小文字を確認", str(report["pulls"][0]["next"]))

        # L10: regression log with two Node blocks whose sums cancel out MUST fail.
        bad_reg = (
            f"2027-01-02T08:56:00.000Z ##[group]Run {reporter.CHECKOUT_GROUP}\n"
            f"2027-01-02T08:56:01.000Z HEAD is now at 1234567 Merge {HEAD} into {BASE}\n"
            f"2027-01-02T08:56:02.000Z ##[group]Run {reporter.REGRESSION_LOG_GROUP}\n"
            "2027-01-02T08:57:00.000Z Ran 17 tests in 1.000s\n"
            "2027-01-02T08:57:01.000Z ℹ tests 833\n2027-01-02T08:57:01.001Z ℹ pass 832\n"
            "2027-01-02T08:57:01.002Z ℹ fail 0\n2027-01-02T08:57:01.003Z ℹ skipped 0\n"
            "2027-01-02T08:57:02.000Z ℹ tests 5\n2027-01-02T08:57:02.001Z ℹ pass 6\n"
            "2027-01-02T08:57:02.002Z ℹ fail 0\n2027-01-02T08:57:02.003Z ℹ skipped 0\n"
            "2027-01-02T08:57:03.000Z Step completed.\n"
        )
        ok, _, _ = reporter.verify_job_log("regression", bad_reg, BASE, HEAD)
        self.assertFalse(ok)

        dup_key_reg = (
            f"2027-01-02T08:56:00.000Z ##[group]Run {reporter.CHECKOUT_GROUP}\n"
            f"2027-01-02T08:56:01.000Z HEAD is now at 1234567 Merge {HEAD} into {BASE}\n"
            f"2027-01-02T08:56:02.000Z ##[group]Run {reporter.REGRESSION_LOG_GROUP}\n"
            "2027-01-02T08:57:00.000Z Ran 17 tests in 1.000s\n"
            "2027-01-02T08:57:01.000Z ℹ tests 833\n2027-01-02T08:57:01.001Z ℹ pass 832\n"
            "2027-01-02T08:57:02.000Z ℹ tests 5\n2027-01-02T08:57:02.001Z ℹ pass 5\n"
            "2027-01-02T08:57:02.002Z ℹ fail 0\n2027-01-02T08:57:02.003Z ℹ skipped 0\n"
            "2027-01-02T08:57:03.000Z Step completed.\n"
        )
        ok_dup, _, _ = reporter.verify_job_log("regression", dup_key_reg, BASE, HEAD)
        self.assertFalse(ok_dup)

        # L11: boolean True for check_suite.id, run_id, or run_attempt is rejected.
        for label, mutate in (
            ("bool_suite", lambda f: f.checks[0]["check_suite"].__setitem__("id", True)),
            ("bool_run_id", lambda f: f.api["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"][0].__setitem__("run_id", True)),
            ("bool_attempt", lambda f: f.api["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"][0].__setitem__("run_attempt", True)),
        ):
            with self.subTest(l11=label), TemporaryDirectory() as tmp:
                self.dir = Path(tmp)
                fx = SyntheticGitHub()
                write_valid_review(self.dir, pr=1)
                mutate(fx)
                _, ordered, _, _ = self.run_pipeline(fx)
                self.assertFalse(ordered["pulls"][0]["ready"])

    def test_l8_additional_guard_conditions(self):
        cases = (
            ("pr_closed", lambda f: f.pr.__setitem__("state", "closed")),
            ("runs_truncated_total", lambda f: f.api[f"actions/runs?event=pull_request&head_sha={HEAD}&per_page=100"].__setitem__("total_count", 3)),
            ("run_wrong_event", lambda f: f.runs[0].__setitem__("event", "push")),
            ("run_wrong_repo", lambda f: f.runs[0]["repository"].__setitem__("full_name", "other/repo")),
            ("run_wrong_pr_base", lambda f: f.runs[0]["pull_requests"][0]["base"].__setitem__("sha", OTHER_BASE)),
            ("check_failed_conclusion", lambda f: f.checks[0].__setitem__("conclusion", "failure")),
            ("job_wrong_run_id", lambda f: f.api["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"][0].__setitem__("run_id", 99)),
            ("job_in_progress", lambda f: f.api["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"][0].__setitem__("status", "in_progress")),
            ("step_in_progress", lambda f: f.api["actions/runs/1/attempts/1/jobs?per_page=100"]["jobs"][0]["steps"][0].__setitem__("status", "in_progress")),
            ("log_multiple_checkouts", lambda f: f.logs.__setitem__(
                f"repos/{REPO}/actions/jobs/1/logs",
                design_log().replace(
                    f"Merge {HEAD} into {BASE}",
                    f"Merge {HEAD} into {BASE}\n2027-01-02T08:56:01.100Z HEAD is now at 9999999 Merge {OTHER_HEAD} into {BASE}",
                    1,
                ),
            )),
            ("log_design_pass_lt_tests", lambda f: f.logs.__setitem__(f"repos/{REPO}/actions/jobs/1/logs", design_log(u_pass=32))),
            ("merge_parents_reversed", lambda f: f.api[f"commits/{MERGE}"].__setitem__("parents", [{"sha": HEAD}, {"sha": BASE}])),
            ("mergeable_none", lambda f: f.pr.__setitem__("mergeable", None)),
            ("compare_error", lambda f: f.api.__setitem__(f"compare/{BASE}...{HEAD}", OSError("timeout"))),
            ("thread_has_next_page", lambda f: f.graphql_by_pr[1]["reviewThreads"]["pageInfo"].__setitem__("hasNextPage", True)),
            ("gh_cr_diff_author", lambda f: f.graphql_by_pr[1]["reviews"]["nodes"].extend([
                {"state": "CHANGES_REQUESTED", "submittedAt": "2027-01-02T08:50:00Z", "author": {"login": "a"}, "commit": {"oid": HEAD}},
                {"state": "APPROVED", "submittedAt": "2027-01-02T08:59:00Z", "author": {"login": "b"}, "commit": {"oid": HEAD}},
            ])),
            ("gh_cr_wrong_head", lambda f: f.graphql_by_pr[1]["reviews"]["nodes"].extend([
                {"state": "CHANGES_REQUESTED", "submittedAt": "2027-01-02T08:50:00Z", "author": {"login": "a"}, "commit": {"oid": HEAD}},
                {"state": "APPROVED", "submittedAt": "2027-01-02T08:59:00Z", "author": {"login": "a"}, "commit": {"oid": OTHER_HEAD}},
            ])),
            ("gh_cr_earlier_approval", lambda f: f.graphql_by_pr[1]["reviews"]["nodes"].extend([
                {"state": "CHANGES_REQUESTED", "submittedAt": "2027-01-02T08:55:00Z", "author": {"login": "a"}, "commit": {"oid": HEAD}},
                {"state": "APPROVED", "submittedAt": "2027-01-02T08:50:00Z", "author": {"login": "a"}, "commit": {"oid": HEAD}},
            ])),
        )
        for label, mutate in cases:
            with self.subTest(l8=label), TemporaryDirectory() as tmp:
                self.dir = Path(tmp)
                fx = SyntheticGitHub()
                write_valid_review(self.dir, pr=1)
                mutate(fx)
                _, ordered, _, _ = self.run_pipeline(fx)
                self.assertFalse(ordered["pulls"][0]["ready"])

        multi_log = design_log().replace(
            f"Merge {HEAD} into {BASE}",
            f"Merge {HEAD} into {BASE}\n2027-01-02T08:56:01.100Z HEAD is now at 9999999 Merge {OTHER_HEAD} into {BASE}",
            1,
        )
        ok_multi, _, why_multi = reporter.verify_job_log("design", multi_log, BASE, HEAD)
        self.assertFalse(ok_multi)
        self.assertIn("合流元が複数ある", why_multi)

        # Phase 2 pulls/1 OSError -> held, tree cleared.
        with TemporaryDirectory() as tmp:
            self.dir = Path(tmp)
            fx = SyntheticGitHub()
            write_valid_review(self.dir, pr=1)
            seen1 = [0]

            def fail_second(rel):
                if rel == "pulls/1":
                    seen1[0] += 1
                    if seen1[0] == 2:
                        raise OSError("network")

            report, ordered, _, _ = self.run_pipeline(fx, json_hook=fail_second)
            self.assertFalse(ordered["pulls"][0]["ready"])
            self.assertIsNone(report["pulls"][0]["tree"])

    def test_n3_base_workflow_tree_read_error_aborts_report(self):
        orig_generate = reporter.generate
        cases = (
            ("base_root_error", lambda fx: fx.api.__setitem__(f"git/trees/{BASE}", OSError("net"))),
            ("github_tree_error", lambda fx: fx.api.__setitem__(f"git/trees/{GH_TREE}", OSError("net"))),
            ("workflows_tree_error", lambda fx: fx.api.__setitem__(f"git/trees/{WF_TREE}", OSError("net"))),
            ("workflows_truncated", lambda fx: fx.api[f"git/trees/{WF_TREE}"].__setitem__("truncated", True)),
        )
        for label, mutate in cases:
            with self.subTest(label=label), TemporaryDirectory() as tmp:
                ext = Path(tmp)
                jdir = ext / "journals"
                jdir.mkdir()
                write_valid_review(jdir, pr=1)
                out_file = ext / "r.json"
                fx_ok = SyntheticGitHub()
                # Step 0m: valid ready report written to r.json (not yet passed to intake).
                ok_report = orig_generate(
                    REPO, jdir, read_json=fx_ok.read_json, read_text=fx_ok.read_text,
                    graphql=lambda q, v: fx_ok.graphql(q, v), clock=lambda: NOW,
                )
                out_file.write_text(json.dumps(ok_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                self.assertTrue(ok_report["pulls"][0]["ready"])
                # Step 10m: add rejection to journal.
                with (jdir / "1.jsonl").open("ab") as fh:
                    fh.write(records.encode({
                        "pr": 1, "id": "rej-10m", "base": BASE, "head": HEAD, "tree": TREE,
                        "family": "Codex", "independent": True, "kind": "external",
                        "at": "2027-01-02T09:10:00Z", "source": "rej/10m",
                        "verified": True, "result": "reject", "repository": REPO,
                    }))
                # Step 30m: base workflow tree failure overwrites r.json with explicit error report.
                fx = SyntheticGitHub()
                mutate(fx)
                def run_gen(repo, d, *, numbers=None, _fx=fx):
                    return orig_generate(
                        repo, d, numbers=numbers, read_json=_fx.read_json, read_text=_fx.read_text,
                        graphql=lambda q, v: _fx.graphql(q, v), clock=lambda: NOW,
                    )
                with self.assertRaisesRegex(ValueError, "cannot read main workflow tree"):
                    run_gen(REPO, jdir)
                err = StringIO()
                with patch("sys.argv", ["pr_report.py", REPO, str(jdir), "--out", str(out_file)]), \
                        patch.object(reporter, "generate", side_effect=run_gen), \
                        redirect_stderr(err):
                    rc = reporter.main()
                self.assertEqual(rc, 1)
                self.assertIn("cannot read main workflow tree", err.getvalue())
                err_report = json.loads(out_file.read_text(encoding="utf-8"))
                self.assertEqual(err_report["status"], "error")
                self.assertEqual(err_report["pulls"], [])
                # Passing failed r.json to issue_intake must never stamp a new ready_since_ms.
                snap = {
                    "repo": REPO, "base": BASE, "issues": {},
                    "pulls": [{"number": 1, "head": HEAD, "branch": "feat/x", "owner": REPO,
                               "target": "main", "draft": False, "updated": PR_UPDATED}],
                }
                policy = {"repo": REPO, "rules": [{"number": 1, "head": HEAD, "kind": "candidate"}]}
                ordered = intake.order(snap, policy, err_report, contains=lambda a, b: False)
                self.assertFalse(ordered["pulls"][0]["ready"])
                t_empty = intake.timing(REPO, ordered, err_report, {}, NOW_MS + 1800_000)
                self.assertEqual(t_empty, {})
                self.assertEqual(ordered["pulls"][0]["ready_since_ms"], "不明")
                prior = intake.timing(REPO, intake.order(snap, policy, ok_report, contains=lambda a, b: False),
                                      ok_report, {}, NOW_MS)
                t_kept = intake.timing(REPO, ordered, err_report, prior, NOW_MS + 1800_000)
                self.assertEqual(t_kept, prior)
                self.assertEqual(ordered["timing_status"], "未確認")
                self.assertEqual(ordered["pulls"][0]["ready_since_ms"], "不明")

        # L5 / r3 L2: open PR list failure preserves specific reasons and writes explicit error report.
        with TemporaryDirectory() as tmp:
            ext = Path(tmp)
            jdir = ext / "journals"
            jdir.mkdir()
            out_file = ext / "list-err.json"
            for label, bad_val, want_reason in (
                ("os_error", OSError("down"), "cannot list open pull requests"),
                ("non_list", {"bad": 1}, "cannot list open pull requests"),
                ("too_many", [{"number": i} for i in range(1, 101)], "100 or more open pull requests; paginate explicitly"),
                ("bad_row_zero", [{"number": 0}], "invalid pull request row"),
                ("bad_row_type", ["bad"], "invalid pull request row"),
                ("duplicate", [{"number": 1}, {"number": 1}], "duplicate pull request number"),
            ):
                with self.subTest(list_err=label):
                    fx = SyntheticGitHub()
                    fx.api["pulls?state=open&sort=created&direction=asc&per_page=100"] = bad_val
                    err = StringIO()
                    with patch("sys.argv", ["pr_report.py", REPO, str(jdir), "--out", str(out_file)]), \
                            patch.object(reporter, "generate", side_effect=lambda r, d, numbers=None, _fx=fx: orig_generate(
                                r, d, numbers=numbers, read_json=_fx.read_json, read_text=_fx.read_text,
                                graphql=lambda q, v: _fx.graphql(q, v), clock=lambda: NOW,
                            )), redirect_stderr(err):
                        rc = reporter.main()
                    self.assertEqual(rc, 1)
                    self.assertIn(want_reason, err.getvalue())
                    err_json = json.loads(out_file.read_text(encoding="utf-8"))
                    self.assertEqual(err_json["status"], "error")
                    self.assertEqual(err_json["reason"], want_reason)

        # Contrast: confirmed base blob drift still returns exit 0 with workflow_drift warning.
        with TemporaryDirectory() as tmp:
            ext = Path(tmp)
            jdir = ext / "journals"
            jdir.mkdir()
            write_valid_review(jdir, pr=1)
            out_file = ext / "drift.json"
            fx = SyntheticGitHub()
            fx.api[f"git/trees/{WF_TREE}"]["tree"][0]["sha"] = "9" * 40
            err = StringIO()
            with patch("sys.argv", ["pr_report.py", REPO, str(jdir), "--out", str(out_file)]), \
                    patch.object(reporter, "generate", return_value=orig_generate(
                        REPO, jdir, read_json=fx.read_json, read_text=fx.read_text,
                        graphql=lambda q, v: fx.graphql(q, v), clock=lambda: NOW,
                    )), redirect_stderr(err):
                rc = reporter.main()
            self.assertEqual(rc, 0)
            self.assertIn("workflow drift detected", err.getvalue())
            self.assertTrue(json.loads(out_file.read_text(encoding="utf-8"))["workflow_drift"])

    def test_n2_review_fetch_failure_and_commented_not_rejected(self):
        def order_and_render(report):
            snap = {
                "repo": REPO, "base": BASE, "issues": {},
                "pulls": [{"number": 1, "head": HEAD, "branch": "feat/x", "owner": REPO,
                           "target": "main", "draft": False, "updated": PR_UPDATED}],
            }
            policy = {"repo": REPO, "rules": [{"number": 1, "head": HEAD, "kind": "candidate"}]}
            ordered = intake.order(snap, policy, report, contains=lambda a, b: False)
            page = current_state.render({"status": "ok", "integration": ordered, "timing": {"report_ms": 1000}})
            return ordered, page

        # Phase 2 transient failure and hasNextPage=True -> unavailable, no writer rejection, no redundant reviewer wait.
        for label, second_resp in (
            ("phase2_error", OSError("timeout")),
            ("phase2_has_next_page", {"data": {"repository": {"pullRequest": {
                "reviews": {"pageInfo": {"hasNextPage": True}, "nodes": []},
                "reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": []},
            }}}}),
        ):
            with self.subTest(label=label), TemporaryDirectory() as tmp:
                self.dir = Path(tmp)
                fx = SyntheticGitHub()
                write_valid_review(self.dir, pr=1)
                calls = [0]

                def gql(q, v, resp=second_resp):
                    calls[0] += 1
                    if calls[0] == 2:
                        if isinstance(resp, Exception):
                            raise resp
                        return resp
                    return fx.graphql(q, v)

                report = reporter.generate(
                    REPO, self.dir, numbers=[1], read_json=fx.read_json, read_text=fx.read_text,
                    graphql=gql, clock=lambda: NOW,
                )
                self.assertEqual(calls[0], 2)
                pr_row = report["pulls"][0]
                self.assertFalse(pr_row["ready"])
                self.assertEqual(pr_row["review"]["state"], "unavailable")
                self.assertEqual([w["kind"] for w in pr_row["next"]], ["github_reviews"])
                ordered, page = order_and_render(report)
                row = ordered["pulls"][0]
                self.assertFalse(row["ready"])
                self.assertEqual([w["who"] for w in row["next"]], ["進行役"])
                self.assertNotIn("作成側", str(row["next"]))
                self.assertNotIn("独立査読者", str(row["next"]))
                self.assertNotIn("差戻し", page)
                self.assertIn("不明", page)

        # Phase 2 benign COMMENTED review added -> held for re-check, review stays pass, no writer rejection.
        with TemporaryDirectory() as tmp:
            self.dir = Path(tmp)
            fx = SyntheticGitHub()
            write_valid_review(self.dir, pr=1)
            calls = [0]

            def gql_commented(q, v):
                calls[0] += 1
                res = fx.graphql(q, v)
                if calls[0] == 2:
                    res["data"]["repository"]["pullRequest"]["reviews"]["nodes"].append({
                        "state": "COMMENTED", "submittedAt": "2027-01-02T09:00:00Z",
                        "author": {"login": "observer"}, "commit": {"oid": HEAD},
                    })
                return res

            report = reporter.generate(
                REPO, self.dir, numbers=[1], read_json=fx.read_json, read_text=fx.read_text,
                graphql=gql_commented, clock=lambda: NOW,
            )
            pr_row = report["pulls"][0]
            self.assertFalse(pr_row["ready"])
            self.assertEqual(pr_row["review"]["state"], "pass")
            self.assertEqual(pr_row["review"]["unresolved"], [])
            self.assertEqual([w["who"] for w in pr_row["next"]], ["進行役"])
            self.assertEqual([w["kind"] for w in pr_row["next"]], ["github_reviews"])
            _, page = order_and_render(report)
            self.assertNotIn("差戻し", page)
            self.assertNotIn("作成側", page)

        # Phase 2 real CHANGES_REQUESTED or open thread -> rejected with writer wait.
        for label, mutate in (
            ("changes_requested", lambda r: r["reviews"]["nodes"].append({
                "state": "CHANGES_REQUESTED", "submittedAt": "2027-01-02T09:00:00Z",
                "author": {"login": "rev"}, "commit": {"oid": HEAD},
            })),
            ("open_thread", lambda r: r["reviewThreads"]["nodes"].append({"isResolved": False})),
        ):
            with self.subTest(label=label), TemporaryDirectory() as tmp:
                self.dir = Path(tmp)
                fx = SyntheticGitHub()
                write_valid_review(self.dir, pr=1)
                calls = [0]

                def gql_obj(q, v, fn=mutate):
                    calls[0] += 1
                    res = fx.graphql(q, v)
                    if calls[0] == 2:
                        fn(res["data"]["repository"]["pullRequest"])
                    return res

                report = reporter.generate(
                    REPO, self.dir, numbers=[1], read_json=fx.read_json, read_text=fx.read_text,
                    graphql=gql_obj, clock=lambda: NOW,
                )
                pr_row = report["pulls"][0]
                self.assertFalse(pr_row["ready"])
                self.assertEqual(pr_row["review"]["state"], "rejected")
                self.assertEqual([w["kind"] for w in pr_row["next"]], ["reject"])
                if label == "changes_requested":
                    self.assertTrue(any("変更要求" in str(f.get("text")) for f in pr_row["review"]["unresolved"]))
                else:
                    self.assertTrue(any("未解決の会話" in str(f.get("text")) for f in pr_row["review"]["unresolved"]))
                _, page = order_and_render(report)
                self.assertIn("差戻し", page)
                self.assertIn("作成側", page)

        # Phase 1 review fetch failure on valid passing journal -> unavailable, only moderator re-fetch.
        with TemporaryDirectory() as tmp:
            self.dir = Path(tmp)
            fx = SyntheticGitHub()
            write_valid_review(self.dir, pr=1)

            def gql_fail(q, v):
                raise OSError("down")

            report = reporter.generate(
                REPO, self.dir, numbers=[1], read_json=fx.read_json, read_text=fx.read_text,
                graphql=gql_fail, clock=lambda: NOW,
            )
            pr_row = report["pulls"][0]
            self.assertFalse(pr_row["ready"])
            self.assertEqual(pr_row["review"]["state"], "unavailable")
            self.assertEqual([w["kind"] for w in pr_row["next"]], ["github_reviews"])
            ordered, page = order_and_render(report)
            self.assertEqual([w["who"] for w in ordered["pulls"][0]["next"]], ["進行役"])
            self.assertNotIn("差戻し", page)

    def test_n4_windows_aliases_and_n5_surrogate_write(self):
        import os

        # Cross-platform samefile mock proves _path_within checks OS file identity beyond string prefix.
        a = Path("/alias-a/report.json")
        b = Path("/real-b")
        with patch.object(reporter.os.path, "samefile",
                          side_effect=lambda x, y: Path(x) == Path("/alias-a") and Path(y) == Path("/real-b")):
            self.assertTrue(reporter._path_within(a, b))
            self.assertFalse(reporter._path_within(b, a))
        with patch.object(reporter.os.path, "samefile", return_value=False):
            self.assertFalse(reporter._path_within(a, b))

        # L2: ancestor journal dir (work above work/repo) is allowed; inside work/repo is refused.
        # M2: --out inside repo (normal, relative, nested) is refused without modifying files.
        with TemporaryDirectory() as ext:
            work = Path(ext)
            fake_root = work / "repo"
            fake_root.mkdir()
            victim = fake_root / "victim.py"
            victim.write_text("KEEP\n", encoding="utf-8")
            nested_j = work / "journals"
            (nested_j / "sub").mkdir(parents=True)
            with patch.object(reporter, "ROOT", fake_root):
                # Ancestor journal dir is allowed (matches merge_evidence.py).
                with patch("sys.argv", ["pr_report.py", REPO, str(work), "--out", str(nested_j / "x.json")]), \
                        patch.object(reporter, "generate", side_effect=AssertionError("must stop on out-in-dir")), \
                        redirect_stderr(StringIO()):
                    self.assertEqual(reporter.main(), 1)
                with TemporaryDirectory() as out_ext:
                    with patch("sys.argv", ["pr_report.py", REPO, str(work), "--out", str(Path(out_ext) / "ok.json")]), \
                            patch.object(reporter, "generate", return_value={
                                "taken_at": "2027-01-02T09:00:00+00:00", "repository": REPO, "base": BASE,
                                "pinned_workflows": {}, "workflow_drift": [], "pulls": [],
                            }), redirect_stderr(StringIO()):
                        self.assertEqual(reporter.main(), 0)
                    self.assertTrue((Path(out_ext) / "ok.json").is_file())
                # Nested --out inside journal dir & ancestor --out both refused (L4).
                for bad_j_out in (nested_j / "sub" / "new.json", work):
                    err = StringIO()
                    with patch("sys.argv", ["pr_report.py", REPO, str(nested_j), "--out", str(bad_j_out)]), \
                            patch.object(reporter, "generate", side_effect=AssertionError("must not run")), \
                            redirect_stderr(err):
                        self.assertEqual(reporter.main(), 1)
                    self.assertIn("output path must be outside the review directory", err.getvalue())
                # --out inside fake_root refused (M2).
                bad_outs = [str(victim), str(fake_root / "report.json")]
                if os.name == "nt":
                    r_str = str(fake_root.resolve())
                    rd, rr = r_str[0], r_str[2:]
                    bad_outs += [rf"\\?\{r_str}\victim.py", rf"\\localhost\{rd}${rr}\victim.py"]
                for bad_repo_out in bad_outs:
                    err = StringIO()
                    with patch("sys.argv", ["pr_report.py", REPO, str(nested_j), "--out", bad_repo_out]), \
                            patch.object(reporter, "generate", side_effect=AssertionError("must not run")), \
                            redirect_stderr(err):
                        self.assertEqual(reporter.main(), 1)
                    self.assertIn("output path must be outside the repository", err.getvalue())
                self.assertEqual(victim.read_text(encoding="utf-8"), "KEEP\n")
                # Journal dir inside fake_root refused (L2 boundary).
                err = StringIO()
                with patch("sys.argv", ["pr_report.py", REPO, str(fake_root)]), \
                        patch.object(reporter, "generate", side_effect=AssertionError("must not run")), \
                        redirect_stderr(err):
                    self.assertEqual(reporter.main(), 1)
                self.assertIn("use a separate review directory", err.getvalue())

        # L4: Phase 2 harmless journal append (still valid for check_review) caught by expected_bytes.
        with TemporaryDirectory() as tmp:
            self.dir = Path(tmp)
            fx = SyntheticGitHub()
            write_valid_review(self.dir, pr=1)
            jpath = self.dir / "1.jsonl"
            orig_main = gate.main_head
            appended = [False]

            def append_on_second_main(get):
                sha = orig_main(get)
                if not appended[0]:
                    appended[0] = True
                else:
                    with jpath.open("ab") as fh:
                        fh.write(records.encode({
                            "pr": 1, "id": "chk-harmless", "kind": "check",
                            "base": BASE, "head": HEAD, "tree": TREE,
                            "family": "Codex", "independent": True,
                            "at": "2027-01-02T08:59:00Z", "source": "chk/1",
                            "verified": True, "result": "pass", "repository": REPO,
                        }))
                return sha

            with patch.object(gate, "main_head", side_effect=append_on_second_main):
                report = reporter.generate(
                    REPO, self.dir, numbers=[1], read_json=fx.read_json, read_text=fx.read_text,
                    graphql=lambda q, v: fx.graphql(q, v), clock=lambda: NOW,
                )
            self.assertFalse(report["pulls"][0]["ready"])
            self.assertIn("unreadable_record", [w["kind"] for w in report["pulls"][0]["next"]])

        if os.name == "nt":
            with TemporaryDirectory() as ext:
                jdir = Path(ext) / "journals"
                jdir.mkdir()
                jfile = jdir / "1.jsonl"
                jfile.write_text("KEEP\n", encoding="utf-8")
                j_str = str(jdir.resolve())
                drive, rest = j_str[0], j_str[2:]
                root_str = str(reporter.ROOT.resolve())
                aliases = (
                    ("ext_existing", rf"\\?\{j_str}\1.jsonl"),
                    ("ext_new", rf"\\?\{j_str}\new.json"),
                    ("unc_existing", rf"\\localhost\{drive}${rest}\1.jsonl"),
                    ("unc_new", rf"\\localhost\{drive}${rest}\new.json"),
                    ("ext_unc_existing", rf"\\?\UNC\localhost\{drive}${rest}\1.jsonl"),
                )
                for label, bad_out in aliases:
                    with self.subTest(alias=label):
                        err = StringIO()
                        with patch("sys.argv", ["pr_report.py", REPO, str(jdir), "--out", bad_out]), \
                                patch.object(reporter, "generate", side_effect=AssertionError("must not run")), \
                                redirect_stderr(err):
                            rc = reporter.main()
                        self.assertEqual(rc, 1)
                        self.assertIn("output path must be outside the review directory", err.getvalue())
                self.assertEqual(jfile.read_text(encoding="utf-8"), "KEEP\n")

                err = StringIO()
                with patch("sys.argv", ["pr_report.py", REPO, rf"\\?\{root_str}\tools"]), \
                        patch.object(reporter, "generate", side_effect=AssertionError("must not run")), \
                        redirect_stderr(err):
                    rc = reporter.main()
                self.assertEqual(rc, 1)
                self.assertIn("use a separate review directory", err.getvalue())

        # N5 / r3 M1: lone surrogate fails cleanly with UnicodeEncodeError, no temp file left,
        # and the pre-collection error marker remains instead of the stale report.
        with TemporaryDirectory() as ext:
            ext_dir = Path(ext)
            jdir = ext_dir / "journals"
            jdir.mkdir()
            out_file = ext_dir / "report.json"
            out_file.write_text('{"keep": true}\n', encoding="utf-8")
            bad_report = {
                "taken_at": "2027-01-02T09:00:00+00:00", "repository": REPO, "base": BASE,
                "pinned_workflows": {}, "workflow_drift": [],
                "pulls": [{"pr": 1, "ref": "bad-\ud800"}],
            }
            err = StringIO()
            with patch("sys.argv", ["pr_report.py", REPO, str(jdir), "--out", str(out_file)]), \
                    patch.object(reporter, "generate", return_value=bad_report), \
                    redirect_stderr(err):
                rc = reporter.main()
            self.assertEqual(rc, 1)
            self.assertIn("hold: cannot write report (UnicodeEncodeError)", err.getvalue())
            self.assertEqual(json.loads(out_file.read_text(encoding="utf-8")), {
                "status": "error", "repository": REPO,
                "reason": "report collection in progress or interrupted", "pulls": [],
            })
            self.assertEqual(list(ext_dir.glob(".pr-report-*.tmp")), [])

            out_buf = StringIO()
            err = StringIO()
            with patch("sys.argv", ["pr_report.py", REPO, str(jdir)]), \
                    patch.object(reporter, "generate", return_value=bad_report), \
                    patch("sys.stdout", out_buf), redirect_stderr(err):
                rc = reporter.main()
            self.assertEqual(rc, 1)
            self.assertIn("hold: cannot write report (UnicodeEncodeError)", err.getvalue())
            self.assertEqual(out_buf.getvalue(), "")

    def test_r3_m1_precollection_marker_l2_l3_l4(self):
        orig_generate = reporter.generate
        orig_write = reporter._write_atomic
        snap = {
            "repo": REPO, "base": BASE, "issues": {},
            "pulls": [{"number": 1, "head": HEAD, "branch": "feat/x", "owner": REPO,
                       "target": "main", "draft": False, "updated": PR_UPDATED}],
        }
        policy = {"repo": REPO, "rules": [{"number": 1, "head": HEAD, "kind": "candidate"}]}

        def make_ready(jdir):
            write_valid_review(jdir, pr=1)
            fx_ok = SyntheticGitHub()
            return orig_generate(
                REPO, jdir, read_json=fx_ok.read_json, read_text=fx_ok.read_text,
                graphql=lambda q, v: fx_ok.graphql(q, v), clock=lambda: NOW,
            )

        def add_reject(jdir):
            with (jdir / "1.jsonl").open("ab") as fh:
                fh.write(records.encode({
                    "pr": 1, "id": "rej-r3", "base": BASE, "head": HEAD, "tree": TREE,
                    "family": "Codex", "independent": True, "kind": "external",
                    "at": "2027-01-02T09:10:00Z", "source": "rej/r3",
                    "verified": True, "result": "reject", "repository": REPO,
                }))

        # L3: invalid CLI arguments leave existing --out untouched and do not create absent --out.
        with TemporaryDirectory() as tmp:
            ext = Path(tmp)
            jdir = ext / "journals"
            jdir.mkdir()
            ok_report = make_ready(jdir)
            out_existing = ext / "existing.json"
            raw_ok = json.dumps(ok_report, ensure_ascii=False, indent=2) + "\n"
            out_existing.write_text(raw_ok, encoding="utf-8")
            out_absent = ext / "absent.json"
            for label, argv_tail in (
                ("pr_zero", [REPO, str(jdir), "--pr", "0"]),
                ("pr_neg", [REPO, str(jdir), "--pr", "-1"]),
                ("pr_dup", [REPO, str(jdir), "--pr", "1", "--pr", "1"]),
                ("bad_repo", ["bad repo", str(jdir)]),
                ("missing_dir", [REPO, str(ext / "missing")]),
            ):
                for out_path in (out_existing, out_absent):
                    with self.subTest(l3=label, exists=(out_path == out_existing)):
                        err = StringIO()
                        with patch("sys.argv", ["pr_report.py", *argv_tail, "--out", str(out_path)]), \
                                patch.object(reporter, "generate", side_effect=AssertionError("must not call generate")), \
                                patch.object(reporter, "_write_atomic", side_effect=AssertionError("must not write")), \
                                redirect_stderr(err):
                            rc = reporter.main()
                        self.assertEqual(rc, 1)
                        self.assertIn("hold:", err.getvalue())
            self.assertEqual(out_existing.read_text(encoding="utf-8"), raw_ok)
            self.assertFalse(out_absent.exists())

        # M1 pre-start unwritable: exits 1 before generate() and does not leak path.
        with TemporaryDirectory() as tmp:
            ext = Path(tmp)
            jdir = ext / "journals"
            jdir.mkdir()
            ok_report = make_ready(jdir)
            out_file = ext / "r.json"
            raw_ok = json.dumps(ok_report, ensure_ascii=False, indent=2) + "\n"
            out_file.write_text(raw_ok, encoding="utf-8")
            err = StringIO()
            with patch("sys.argv", ["pr_report.py", REPO, str(jdir), "--out", str(out_file)]), \
                    patch.object(reporter, "_write_atomic", side_effect=PermissionError(str(out_file))), \
                    patch.object(reporter, "generate", side_effect=AssertionError("must not call generate")), \
                    redirect_stderr(err):
                rc = reporter.main()
            self.assertEqual(rc, 1)
            self.assertIn("hold: cannot write report (PermissionError)", err.getvalue())
            self.assertNotIn(str(out_file), err.getvalue())
            self.assertEqual(out_file.read_text(encoding="utf-8"), raw_ok)

        # M1 mid-fetch crash: pre-collection error marker replaces old ready report.
        for exc_cls in (RuntimeError, KeyboardInterrupt):
            with self.subTest(mid_fetch=exc_cls.__name__), TemporaryDirectory() as tmp:
                ext = Path(tmp)
                jdir = ext / "journals"
                jdir.mkdir()
                ok_report = make_ready(jdir)
                out_file = ext / "r.json"
                out_file.write_text(json.dumps(ok_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                add_reject(jdir)
                with patch("sys.argv", ["pr_report.py", REPO, str(jdir), "--out", str(out_file)]), \
                        patch.object(reporter, "generate", side_effect=exc_cls("killed")), \
                        self.assertRaises(exc_cls):
                    reporter.main()
                marker = json.loads(out_file.read_text(encoding="utf-8"))
                self.assertEqual(marker, {
                    "status": "error", "repository": REPO,
                    "reason": "report collection in progress or interrupted", "pulls": [],
                })
                ordered = intake.order(snap, policy, marker, contains=lambda a, b: False)
                self.assertFalse(ordered["pulls"][0]["ready"])
                self.assertEqual(intake.timing(REPO, ordered, marker, {}, NOW_MS + 1800_000), {})
                self.assertEqual(ordered["pulls"][0]["ready_since_ms"], "不明")

        # M1 common-read failure + post-fetch write failure (r2 L4 write-error catch).
        with TemporaryDirectory() as tmp:
            ext = Path(tmp)
            jdir = ext / "journals"
            jdir.mkdir()
            ok_report = make_ready(jdir)
            out_file = ext / "r.json"
            out_file.write_text(json.dumps(ok_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            add_reject(jdir)
            calls = [0]

            def fail_second_write(path, payload):
                calls[0] += 1
                if calls[0] == 2:
                    raise PermissionError(str(path))
                return orig_write(path, payload)

            err = StringIO()
            with patch("sys.argv", ["pr_report.py", REPO, str(jdir), "--out", str(out_file)]), \
                    patch.object(reporter, "_write_atomic", side_effect=fail_second_write), \
                    patch.object(reporter, "generate", side_effect=ValueError("cannot read main workflow tree: .github/ci.py")), \
                    redirect_stderr(err):
                rc = reporter.main()
            self.assertEqual(rc, 1)
            self.assertEqual(calls[0], 2)
            self.assertIn("hold: cannot read main workflow tree: .github/ci.py", err.getvalue())
            self.assertIn("hold: cannot write report (PermissionError)", err.getvalue())
            self.assertNotIn(str(out_file), err.getvalue())
            marker = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(marker["status"], "error")
            self.assertEqual(marker["reason"], "report collection in progress or interrupted")
            ordered = intake.order(snap, policy, marker, contains=lambda a, b: False)
            self.assertFalse(ordered["pulls"][0]["ready"])
            self.assertEqual(intake.timing(REPO, ordered, marker, {}, NOW_MS + 1800_000), {})
            self.assertEqual(ordered["pulls"][0]["ready_since_ms"], "不明")

        # M1 final write failure (disk full / OSError) leaves pre-collection error marker, zero .tmp.
        with TemporaryDirectory() as tmp:
            ext = Path(tmp)
            jdir = ext / "journals"
            jdir.mkdir()
            ok_report = make_ready(jdir)
            out_file = ext / "r.json"
            out_file.write_text(json.dumps(ok_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            calls = [0]

            def fail_final_write(path, payload):
                calls[0] += 1
                if calls[0] == 2:
                    raise OSError("disk full")
                return orig_write(path, payload)

            err = StringIO()
            with patch("sys.argv", ["pr_report.py", REPO, str(jdir), "--out", str(out_file)]), \
                    patch.object(reporter, "_write_atomic", side_effect=fail_final_write), \
                    patch.object(reporter, "generate", return_value=ok_report), \
                    redirect_stderr(err):
                rc = reporter.main()
            self.assertEqual(rc, 1)
            self.assertEqual(calls[0], 2)
            self.assertIn("hold: cannot write report (OSError)", err.getvalue())
            self.assertEqual(list(ext.glob(".pr-report-*.tmp")), [])
            marker = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(marker["status"], "error")
            ordered = intake.order(snap, policy, marker, contains=lambda a, b: False)
            self.assertFalse(ordered["pulls"][0]["ready"])
            self.assertEqual(intake.timing(REPO, ordered, marker, {}, NOW_MS + 1800_000), {})

        # M1 + L1 integration: detailed error reason preserved and intake/current_state emit moderator wait only.
        with TemporaryDirectory() as tmp:
            ext = Path(tmp)
            jdir = ext / "journals"
            jdir.mkdir()
            write_valid_review(jdir, pr=1)
            out_file = ext / "err.json"
            fx_fail = SyntheticGitHub()
            fx_fail.api[f"git/trees/{BASE}"] = OSError("net")
            err = StringIO()
            with patch("sys.argv", ["pr_report.py", REPO, str(jdir), "--out", str(out_file)]), \
                    patch.object(reporter, "generate", side_effect=lambda r, d, numbers=None: orig_generate(
                        r, d, numbers=numbers, read_json=fx_fail.read_json, read_text=fx_fail.read_text,
                        graphql=lambda q, v: fx_fail.graphql(q, v), clock=lambda: NOW,
                    )), redirect_stderr(err):
                rc = reporter.main()
            self.assertEqual(rc, 1)
            err_report = json.loads(out_file.read_text(encoding="utf-8"))
            want_reason = "cannot read main workflow tree: .github/ci.py、.github/workflows/design.yml、.github/workflows/pr-regression.yml"
            self.assertEqual(err_report["reason"], want_reason)
            ordered = intake.order(snap, policy, err_report, contains=lambda a, b: False)
            row = ordered["pulls"][0]
            self.assertFalse(row["ready"])
            self.assertEqual(row["review"], "未確認")
            self.assertEqual(row["ci"], "未確認")
            self.assertEqual(row["next"], [
                {"who": "進行役", "resume": f"共通の照合報告を再取得（{want_reason}）"},
            ])
            page = current_state.render({"status": "ok", "integration": ordered, "timing": {"report_ms": NOW_MS}})
            self.assertIn(f"共通の照合報告を再取得（{want_reason}）", page)
            self.assertNotIn("独立査読者", page)
            self.assertNotIn("検査担当", page)

    def test_old_head_writers_declaration_reports_writers_unknown(self):
        old_head = "0" * 40
        writers = {
            "at": "2027-01-02T08:00:00Z", "complete": True, "families": ["Antigravity"],
            "head": old_head, "id": f"writers-{old_head}", "kind": "writers", "pr": 1,
            "source": "writers/old", "verified": True,
        }
        (self.dir / "1.jsonl").write_bytes(records.encode(writers))
        review, nxt, _ = reporter.evaluate_review(
            self.dir, REPO, 1, BASE, HEAD, TREE,
            {"reviews": [], "open_threads": 0}, NOW,
        )
        self.assertEqual(review["state"], "writers_unknown")
        self.assertFalse(review["writers_complete"])
        self.assertIn("関与した系列を確定", str(nxt))

    def test_pr300_l4_deep_path_fsync_unlink_99prs_and_unreadable_main(self):
        import os
        # 1. _path_within: deep multi-level alias path (ancestor > 1 level up) must be detected.
        deep_alias = Path("/alias-a/nested/deeper/report.json")
        real_parent = Path("/real-b")
        with patch.object(reporter.os.path, "samefile",
                          side_effect=lambda x, y: Path(x) == Path("/alias-a") and Path(y) == real_parent):
            self.assertTrue(reporter._path_within(deep_alias, real_parent))
            self.assertFalse(reporter._path_within(real_parent, deep_alias))
        if os.name == "nt":
            with TemporaryDirectory() as ext:
                jdir = Path(ext) / "journals"
                jdir.mkdir()
                j_str = str(jdir.resolve())
                deep_win = Path(rf"\\?\{j_str}\sub1\sub2\new.json")
                self.assertTrue(reporter._path_within(deep_win, jdir.resolve()))

        # 2. _write_atomic: calls os.fsync before os.replace.
        with TemporaryDirectory() as ext:
            out_file = Path(ext) / "out.json"
            events = []
            orig_fsync = os.fsync
            orig_replace = os.replace

            def spy_fsync(fd):
                events.append("fsync")
                return orig_fsync(fd)

            def spy_replace(src, dst):
                events.append("replace")
                return orig_replace(src, dst)

            with patch.object(reporter.os, "fsync", side_effect=spy_fsync), \
                    patch.object(reporter.os, "replace", side_effect=spy_replace):
                reporter._write_atomic(out_file, '{"ok": true}\n')
            self.assertEqual(events, ["fsync", "replace"])
            self.assertEqual(out_file.read_text(encoding="utf-8"), '{"ok": true}\n')

        # 3. _write_atomic: unlinks temp file on os.replace / os.fsync OSError.
        for fail_op in ("replace", "fsync"):
            with self.subTest(fail_op=fail_op), TemporaryDirectory() as ext:
                ext_dir = Path(ext)
                out_file = ext_dir / "out.json"
                out_file.write_text('{"old": true}\n', encoding="utf-8")
                with patch.object(reporter.os, fail_op, side_effect=OSError("simulated failure")), \
                        self.assertRaises(OSError):
                    reporter._write_atomic(out_file, '{"new": true}\n')
                self.assertEqual(list(ext_dir.glob(".pr-report-*.tmp")), [])
                self.assertEqual(out_file.read_text(encoding="utf-8"), '{"old": true}\n')

        # 4. _list_open_pr_numbers: accepts 99 open PRs and rejects 100.
        rows_99 = [{"number": i} for i in range(1, 100)]
        self.assertEqual(reporter._list_open_pr_numbers(lambda _: rows_99), list(range(1, 100)))
        rows_100 = [{"number": i} for i in range(1, 101)]
        with self.assertRaisesRegex(ValueError, "100 or more open pull requests"):
            reporter._list_open_pr_numbers(lambda _: rows_100)

        # 5. main(): catches every UNREADABLE exception type from generate() and writes error report.
        unreadable_cases = (
            (OSError("network down"), "missing or unreadable evidence"),
            (KeyError("missing"), "missing or unreadable evidence"),
            (IndexError("empty"), "missing or unreadable evidence"),
            (TypeError("bad type"), "missing or unreadable evidence"),
            (ValueError("bad value"), "bad value"),
            (AttributeError("no attr"), "missing or unreadable evidence"),
            (reporter.subprocess.SubprocessError("gh failed"), "missing or unreadable evidence"),
        )
        self.assertEqual({type(exc) for exc, _ in unreadable_cases}, set(reporter.UNREADABLE))
        for exc, expected_reason in unreadable_cases:
            with self.subTest(exc=type(exc).__name__), TemporaryDirectory() as ext:
                ext_dir = Path(ext)
                jdir = ext_dir / "journals"
                jdir.mkdir()
                out_file = ext_dir / "report.json"
                out_file.write_text('{"ready": true}\n', encoding="utf-8")
                err = StringIO()
                with patch("sys.argv", ["pr_report.py", REPO, str(jdir), "--out", str(out_file)]), \
                        patch.object(reporter, "generate", side_effect=exc), \
                        redirect_stderr(err):
                    rc = reporter.main()
                self.assertEqual(rc, 1)
                self.assertIn(f"hold: {expected_reason}", err.getvalue())
                self.assertEqual(json.loads(out_file.read_text(encoding="utf-8")), {
                    "status": "error", "repository": REPO,
                    "reason": expected_reason, "pulls": [],
                })


if __name__ == "__main__":
    unittest.main()
