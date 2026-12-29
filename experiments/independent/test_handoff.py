"""Independent observations and failure cases for the isolated handoff."""
from dataclasses import replace
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from handoff_trial import HERE, IDENTITY, PROFILE, dispatch, h, issue, journal, rt, trial


class Host(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "host.db"

    def start(self):
        t = issue(self.db, "one")
        record = dispatch(self.db, t)
        self.assertEqual((record["state"], record["code"]), ("finished", 0))
        count, checks = journal(self.db, t)
        self.assertEqual(count, 1)
        view = h.collect(self.db, t, checks, [])
        row = view["attempt_ms"]
        events = [dict(plan=t.plan, run=t.run, step=t.step, id=t.operation,
                       received_version=row["delivered_version"], received=row["delivered"], recipient=who)
                  for who in PROFILE.recipients]
        return t, checks, events

    def test_verifier_unavailable_during_collection_does_not_accept(self):
        t, checks, events = self.start()
        self.assertEqual(h.collect(self.db, t, checks, events, verify=lambda: None)["state"], "reconcile")
        self.assertEqual(h.collect(self.db, t, checks, events, verify=lambda: "other")["state"], "historical")
        self.assertEqual(h.collect(self.db, t, checks, events, verify=rt.baseline)["state"], "received")

    def test_registration_and_observation_are_separate(self):
        for i, change in enumerate([dict(product="different"), dict(repository="another"),
                                    dict(root="component"), dict(dependency="stdlib-2"),
                                    dict(python="3.0"), dict(command=("wrong",)),
                                    dict(recipients=("review",)), None]):
            with self.subTest(change=change):
                t = issue(self.db, "op"+str(i), publish=False)
                if change:
                    h.observe(self.db, t, replace(PROFILE, **change), 1)
                receiver = rt.Receiver(self.db, *IDENTITY)
                self.assertEqual(receiver.dispatch(t.operation), dict(state="held", reason="target_changed"))
                self.assertEqual(receiver.status(t.operation), dict(state="not_found"))

    def test_invalid_inventory_and_rollback(self):
        for change in [dict(root="../outside"), dict(root="C:/bad"), dict(python="unknown"),
                       dict(recipients=("a", "a")), dict(recipients=()), dict(command=())]:
            with self.assertRaises(ValueError):
                replace(PROFILE, **change).encode()
        t, checks, events = self.start()
        h.observe(self.db, t, replace(PROFILE, root="different"), 2)
        with self.assertRaises(ValueError):
            h.observe(self.db, t, PROFILE, 1)
        h.observe(self.db, t, PROFILE, 3)
        self.assertEqual(h.collect(self.db, t, checks, events)["state"], "historical")

    def test_missing_extra_changed_check_and_revocation(self):
        t, checks, events = self.start()
        for actual in ([], checks*2, [dict(checks[0], command=["other"])],
                       [dict(checks[0], code=False)], [dict(checks[0], ticket="old")]):
            self.assertEqual(h.collect(self.db, t, actual, events)["state"], "check_mismatch")
        self.assertEqual(h.collect(self.db, replace(t, assignment="other"), checks, events)["state"], "unbound")
        rt.Control(self.db).revoke(t)
        self.assertEqual(h.collect(self.db, t, checks, events)["state"], "historical")

    def test_replay_and_invalid_receipts(self):
        t, checks, events = self.start()
        a, b = events
        wrong = [{k: v for k, v in b.items() if k != field} for field in b]
        wrong.extend(dict(b, **{k: "other"}) for k in b)
        wrong.extend(dict(b, received=x) for x in (True, a["received"]-1, rt.now_ms()+60000))
        half = h.collect(self.db, t, checks, [a, a, *wrong])
        self.assertEqual(half["rejected"], len(wrong))
        self.assertEqual(half["attempt_ms"]["pending_recipients"], ["monitor"])
        self.assertEqual(len(half["attempt_ms"]["receipts"]), 1)
        with patch.object(rt, "now_ms", return_value=b["received"]+1):
            conflict = h.collect(self.db, t, checks, [a, b, dict(b, received=b["received"]+1)])
            self.assertEqual(conflict["state"], "reconcile")
        rt.Control(self.db).publish(t, self.plan(t), half["snapshot"])
        self.assertEqual(h.collect(self.db, t, checks, [b])["state"], "historical")
        self.assertEqual(h.collect(self.db, t, checks, [b, a])["state"], "received")
        with rt.transaction(self.db) as db:
            self.assertTrue(h.recorded(db, t, rt.existing(db, (t.namespace, t.actor, t.operation))))

    def plan(self, t):
        with rt.transaction(self.db) as db:
            return h._context(db, t)[0]

    def test_late_prerequisite_and_clock(self):
        t, checks, events = self.start()
        result = h.collect(self.db, t, checks, events)
        snap = result["snapshot"]
        plan = self.plan(t)
        ctl = rt.Control(self.db)
        with self.assertRaises(ValueError):
            ctl.publish(t, plan, dict(snap, origin_ms=0))
        attempt = snap["attempts"].pop()
        build = next(a for a in snap["attempts"] if a["step"] == "build")
        build["received"] = attempt["start"] + 1
        # The job itself may take longer than a second. Never observe it before it finished.
        snap["as_of"] = max(build["received"], attempt["delivered"] + 1)
        # Advance only the simulated clock used for this correction.
        with patch.object(rt, "now_ms", return_value=snap["origin_ms"]+1000*snap["as_of"]):
            ctl.publish(t, plan, snap)
            self.assertEqual(h.collect(self.db, t, checks, events)["state"], "historical")

    def test_stops_resume_and_optional_reader(self):
        summary, series = trial(self.db.parent)
        self.assertEqual([s["children"] for s in summary["stops"]], [0, 1, 1])
        self.assertEqual([s["receipt"] for s in summary["stops"]], ["claimed", "claimed", "running"])
        for row in summary["stops"]:
            self.assertEqual((row["extra"], row["handoff"]), (0, "reconcile"))
        self.assertEqual((summary["children"], summary["records"], summary["applied"]), (1, 2, "received"))
        self.assertEqual(summary["pending"], [["review", "monitor"], ["monitor"], []])
        self.assertEqual(summary["independent_recovery"], 0)
        if not shutil.which("node"):
            return
        script = 'import {receiptSummary as f} from "./insight_pilot.mjs";' \
                 'import {readFileSync} from "node:fs";' \
                 'console.log(JSON.stringify(JSON.parse(readFileSync(0)).map(f)))'
        output = subprocess.check_output(["node", "--input-type=module", "-e", script], cwd=HERE,
                                         text=True, input=json.dumps([*series, sum(series, [])]))
        summaries = json.loads(output)
        self.assertEqual([s["pending"] for s in summaries], [2, 1, 0, 0])
        self.assertEqual([s["received"] for s in summaries], [0, 1, 2, 2])
        self.assertEqual(summaries[-1]["duplicates"], 2)
        self.assertEqual(summaries[-1]["conflicts"], 0)
