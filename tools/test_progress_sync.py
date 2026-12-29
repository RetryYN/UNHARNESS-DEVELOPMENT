"""Host PR reconciliation across missed notifications, partial reads and revised plans."""
from copy import deepcopy
from hashlib import sha256
import json
import unittest
from unittest.mock import patch

import current_state
import progress_sync as sync
from test_development import batch
import test_merge_evidence as api_fixture
from test_merge_evidence import BASE, HEAD, MERGE, REPO
from test_next_work import task


class Progress(unittest.TestCase):
    def setUp(self):
        api = api_fixture.Gate()
        api.setUp()
        self.addCleanup(api.doCleanups)
        self.pr, self.api = api.pr, api.api
        self.pr["updated_at"] = "2026-12-29T00:00:00Z"
        for key in ("base", "head"):
            self.pr[key]["repo"] = dict(full_name=REPO)
        self.host = batch("A", ".", BASE)
        self.host["live"]["A"]["accepted_head"] = HEAD
        self.tasks = self.host["board"]["tasks"]
        self.tasks.extend([task("B", owners=["ag"], needs=["A"]), task("C", owners=["ag"])])
        self.link = dict(repo=REPO, number=1, head=HEAD, recipient="owner",
                         run=self.host["live"]["A"]["snapshot"]["run"])
        self.links = {"A": self.link, "B": None, "C": None}
        self.snapshot = dict(repo=REPO, base=BASE, pulls=[dict(number=1, head=HEAD, updated=self.pr["updated_at"])],
                             invalid_pulls=[], missing_pulls=[])

    def read(self, path):
        return self.api[path.removeprefix(f"repos/{REPO}/")]

    def project(self):
        return sync.rebuild(self.host, self.snapshot, self.links, self.read)

    def decide(self, kind):
        self.link["decision"] = dict(repo=REPO, number=1, head=HEAD, base=BASE, run=self.link["run"],
                                     kind=kind, verified=True, ref="original", commit=MERGE,
                                     recipient="owner", valid=True)

    def merge(self):
        self.snapshot.update(pulls=[], base=MERGE)
        self.pr.update(state="closed", merged=True)

    def test_full_refresh_without_notification_and_no_duplicate_assignment(self):
        self.tasks[0]["state"] = "done"
        original = deepcopy(self.host)
        self.assertEqual(self.project()["states"]["A"], "check_independent_review")
        self.decide("reviewed")
        self.assertEqual(self.project()["states"]["A"], "merge")
        self.decide("rejected")
        self.assertEqual(self.project()["states"]["A"], "rejected")
        self.link.pop("decision")
        self.merge()
        before = self.project()
        self.assertEqual(before["states"]["A"], "receive")
        self.assertEqual(before["roadmap"]["assigned"], {"ag": "C"})
        self.decide("received")
        after = self.project()
        self.assertEqual(after, self.project())
        self.assertEqual(after["remaining"], ["B", "C"])
        self.assertEqual(after["roadmap"]["assigned"], {"ag": "B"})
        self.assertEqual(original, self.host)
        self.assertIn("Open PR 0 件", after["block"])
        self.assertIn("#1 受領済み", after["block"])
        self.assertIn("ボードの残作業 2 件", after["block"])
        self.assertIn(f"未計画機能 {len(after['roadmap']['unplanned'])} 件", after["block"])
        self.host["orders"]["A"]["run"] = "revised"
        self.assertEqual(self.project()["states"]["A"], "refresh")
        self.assertIn("A", self.project()["remaining"])

    def test_no_acceptance_on_mismatched_receipts_or_unmerged_close(self):
        self.merge()
        for field, bad in (("number", 2), ("repo", "other/owner"), ("commit", BASE), ("base", HEAD),
                           ("run", "old"), ("head", BASE), ("recipient", "other"), ("verified", False)):
            self.decide("received")
            self.link["decision"][field] = bad
            with self.subTest(field=field):
                self.assertIn("A", self.project()["remaining"])
        self.decide("received")
        self.pr["merged"] = False
        self.assertEqual(self.project()["states"]["A"], "closed")

    def test_changed_pr_base_requires_a_matching_plan_even_after_receipt(self):
        self.merge()
        self.decide("received")
        self.pr["base"]["sha"] = self.link["decision"]["base"] = "f"*40
        held = self.project()
        self.assertEqual(held["states"]["A"], "refresh")
        self.assertEqual(held["roadmap"]["assigned"], {"ag": "C"})

    def test_drift_and_partial_records_do_not_block_independent_work(self):
        self.snapshot["pulls"].append(dict(number=2))
        self.assertEqual(self.project()["pulls"][2], "unbound")
        self.pr["head"]["sha"] = BASE
        self.assertEqual(self.project()["states"]["A"], "refresh")
        self.api.clear()
        held = self.project()
        self.assertEqual(held["states"]["A"], "unavailable")
        self.assertEqual(held["roadmap"]["assigned"], {"ag": "C"})
        self.snapshot["missing_pulls"] = [3]
        with self.assertRaises(ValueError):
            self.project()

    def test_public_preview_is_bounded_and_idempotent(self):
        self.pr["draft"] = True
        block = self.project()["block"]
        self.assertIn("#1 作成者", block)
        self.assertNotIn(self.link["run"], block)
        body = "## Header\n" + current_state.BEGIN + "\nold\n" + current_state.END + "\nkeep"
        first = current_state.place(body, block)
        self.assertEqual(current_state.place(first, block), first)
        self.assertTrue(first.endswith("keep"))

    def test_refresh_preserves_text_and_refuses_a_moving_inventory(self):
        issue = dict(title="progress", comments=0, user={"login": "owner"},
                     updated_at=self.pr["updated_at"], html_url=f"https://github.com/{REPO}/issues/1",
                     body=current_state.BEGIN + "\nold\n" + current_state.END + "\nkeep")
        self.api["issues/1"] = issue
        digest = sha256(json.dumps(["progress", issue["body"], 0, "owner"]).encode()).hexdigest()
        self.snapshot["issues"] = {"1": dict(updated=issue["updated_at"], url=issue["html_url"], digest=digest)}

        def refresh():
            return sync.refresh(self.host, REPO, self.links, lambda path, _: self.read(path))

        with patch.object(sync.intake, "collect", return_value=self.snapshot):
            result = refresh()
            self.assertTrue(result["preview"].endswith("keep"))
            self.assertIn("進行役が独立判定を確認", result["preview"])
            self.assertEqual(result["issue_digest"], digest)
            with patch.dict(self.api, {"pulls/1": None}):
                held = refresh()
                self.assertIsNone(held["preview"])
                self.assertEqual(held["roadmap"]["assigned"], {"ag": "C"})
        with patch.object(sync.intake, "collect", side_effect=[self.snapshot, dict(self.snapshot, base=MERGE)]):
            with self.assertRaisesRegex(ValueError, "during projection"):
                refresh()
        with patch.object(sync.intake, "collect", return_value=self.snapshot):
            issue["body"] += " same-second edit"
            with self.assertRaises(ValueError):
                refresh()

    def test_missing_link_never_confirms_or_reassigns_a_task(self):
        self.links.pop("A")
        for state in ("open", "done"):
            self.tasks[0]["state"] = state
            result = self.project()
            self.assertIn("A", result["remaining"])
            self.assertEqual(result["roadmap"]["assigned"], {"ag": "C"})
            self.assertEqual(result["pulls"], {1: "unbound"})

    def test_closed_pr_receipt_must_still_be_in_main(self):
        self.merge()
        self.decide("received")
        self.host["live"]["A"].update(enabled=False, expires=0)
        self.assertEqual(self.project()["states"]["A"], "received")
        main = self.snapshot["base"] = "e"*40
        info = self.api[f"compare/{MERGE}...{main}"] = {}
        for behind in (1, False, None, "0"):
            info["behind_by"] = behind
            self.assertIn("A", self.project()["remaining"])
        info["behind_by"] = 0
        self.assertNotIn("A", self.project()["remaining"])
        self.decide("rejected")
        self.link["decision"]["base"] = HEAD
        self.assertNotEqual(self.project()["states"]["A"], "rejected")

    def test_unknown_pr_is_not_published_under_a_wrong_number(self):
        self.link.update(number=91, repo="another/owner")
        result = self.project()
        self.assertNotIn("#91", result["block"])
        self.assertIn("A", result["remaining"])

    def test_invalid_and_ambiguous_links_are_not_evidence(self):
        self.merge()
        self.decide("received")
        for n in (True, False, "1", 0, -1, [], 91):
            with self.subTest(number=n), patch.dict(self.link, number=n):
                result = self.project()
                self.assertEqual(result["pulls"], {})
                self.assertIn("A", result["remaining"])
        self.links["B"] = self.link
        result = self.project()
        self.assertEqual(result["pulls"], {})
        self.assertEqual(result["roadmap"]["assigned"], {"ag": "C"})

    def test_only_current_decisions_and_sources_apply(self):
        self.decide("rejected")
        self.link["decision"]["base"] = HEAD
        self.assertEqual(self.project()["states"]["A"], "check_independent_review")
        self.decide("reviewed")
        self.link["decision"]["valid"] = False
        self.assertEqual(self.project()["states"]["A"], "check_independent_review")
        self.merge()
        self.decide("received")
        self.host["board"]["observed"]["issue-1"]["version"] = "v2"
        self.assertEqual(self.project()["states"]["A"], "refresh")
