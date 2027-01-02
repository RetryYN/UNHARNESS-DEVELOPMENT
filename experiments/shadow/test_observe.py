"""Synthetic pull requests and turns only. No recorded PR, version or provider usage is included."""
from copy import deepcopy
import json
import subprocess
import unittest

import observe as s
from providers import calls_report


class Observation(unittest.TestCase):
    def setUp(self):
        self.start = s.read("start.json")
        self.samples = s.read("samples.json")
        self.assertTrue(all(x["synthetic"] is True for x in (self.start, *self.samples)))

    def test_current_shadow(self):
        data = s.report(self.start, self.samples)
        self.assertEqual(len(data["forecast"]), 9)
        self.assertEqual(data["forecast"][0]["n"], 121)
        self.assertEqual(data["forecast"][0]["eta"], "2030-01-01T04:20:00Z")
        self.assertTrue(all(p["decision"] == "check" for p in data["forecast"]))
        for r in data["observations"]:
            self.assertEqual(sum(len(r[k]) for k in ("merged", "pending", "withdrawn",
                                                       "no_match", "revision_or_draft_changed")), 9)
            self.assertIsNone(r["causal_speed_gain"])
            self.assertIsNone(r["autonomous_gain"])

    def test_no_evidence_of_an_earlier_merge_by_advancing_pr_creation(self):
        x = s.overlap(self.start, s.read("tips.json"), s.read("parents.json"))
        self.assertEqual([x["created"], x["merged"], x["comparable"], x["excluded_newer_head"]], [22,12,11,[113]])
        self.assertEqual(x["median_commit_to_open_s"], 120)
        self.assertEqual((x["masked"], x["any_advance"]), (11, 0))
        with self.assertRaises(ValueError):
            s.overlap(self.start, s.read("tips.json")[1:], s.read("parents.json"))

    def test_confirmed_parent_and_conditional_upper_bound(self):
        parents = s.read("parents.json")
        result = s.wait_sensitivity(self.start, parents)
        self.assertEqual(result["previous"], 119)
        self.assertEqual(result["wait_s"], 145 * 60)
        self.assertEqual(result["overlap_adjusted_s"], 300)
        self.assertIsNone(result["actual_speed_gain"])
        with self.assertRaises(ValueError):
            s.first_parents([r for r in parents if r["n"] != 119])

    def test_only_start_moves_and_wait_is_never_counted_twice(self):
        parents = s.read("parents.json")
        original = deepcopy(self.start)
        for answer, gain in (("03:59:59", 0), ("04:00:00", 0), ("04:00:01", 1), ("04:05:00", 300)):
            trial = deepcopy(original)
            trial["episode"]["waited_until"] = "2030-01-01T" + answer + "Z"
            x = s.wait_sensitivity(trial, parents)
            self.assertEqual(x["overlap_adjusted_s"], gain)
            self.assertEqual(x["before_previous_merge_s"] + gain, x["wait_s"])
            self.assertEqual(s.sec(x["gate_start"]) - s.sec(x["shifted_start"]), gain)
            self.assertEqual(s.sec(x["shifted_merge"]) - s.sec(x["shifted_start"]), x["fixed_service_s"])
            self.assertEqual(s.sec(parents[-1]["merged"]) - s.sec(x["shifted_merge"]), gain)
            self.assertIsNone(x["actual_speed_gain"])
        self.assertEqual(self.start, original)

    def test_gate_after_previous_merge_and_wait_limits(self):
        parents = s.read("parents.json")
        episode = self.start["episode"]
        for begin, end, gain in (("04:02:00", "04:05:00", 180), ("01:26:00", "04:10:00", 600),
                                 ("01:25:59", "04:05:00", None), ("04:00:00", "04:10:01", None),
                                 ("04:05:00", "04:05:00", None), ("04:05:01", "04:05:00", None)):
            with self.subTest(begin=begin, end=end):
                episode.update(waited_from="2030-01-01T" + begin + "Z", waited_until="2030-01-01T" + end + "Z")
                if gain is None:
                    with self.assertRaises(ValueError):
                        s.wait_sensitivity(self.start, parents)
                else:
                    result = s.wait_sensitivity(self.start, parents)
                    self.assertEqual(result["overlap_adjusted_s"], gain)
                    self.assertEqual(s.sec(result["shifted_merge"]), s.sec(parents[-1]["merged"]) - gain)

    def test_parent_identity_and_equivalent_times(self):
        parents = s.read("parents.json")
        expected = s.wait_sensitivity(self.start, parents)
        for bad in (True, False, 0, -1):
            changed = deepcopy(parents)
            changed[0]["n"] = bad
            with self.assertRaisesRegex(ValueError, "invalid or duplicate parent"):
                s.wait_sensitivity(self.start, changed)
        for field in ("previous", "n"):
            trial = deepcopy(self.start)
            trial["episode"][field] = float(trial["episode"][field])
            with self.assertRaises(ValueError):
                s.wait_sensitivity(trial, parents)
        for row in parents[-2:]:
            row["created"] = row["created"].replace("Z", "+00:00")
            row["merged"] = row["merged"].replace("T04:", "T13:").replace("Z", "+09:00")
        self.assertEqual(s.wait_sensitivity(self.start, parents), expected)

    def test_reject_other_gate_records(self):
        parents = s.read("parents.json")
        for bad in (None, "", [], True, 0, {"acceptance": "AT-43"}):
            for field in ("n", "previous"):
                trial = deepcopy(self.start)
                trial["episode"][field] = bad
                with self.assertRaises(ValueError):
                    s.wait_sensitivity(trial, parents)
            changed = deepcopy(parents)
            changed[-1]["n"] = bad
            with self.assertRaises(ValueError):
                s.wait_sensitivity(self.start, changed)

    def test_parent_dates_and_episode_must_match(self):
        for pos in (-1, -2):
            for key in ("created", "merged"):
                parents = s.read("parents.json")
                parents[pos][key] = s.iso(s.sec(parents[pos][key]) + 1)
                with self.assertRaisesRegex(ValueError, "parent time"):
                    s.wait_sensitivity(self.start, parents)
        parents = s.read("parents.json")
        parents[0]["n"] = parents[-1]["n"]
        with self.assertRaisesRegex(ValueError, "duplicate parent"):
            s.wait_sensitivity(self.start, parents)

    def test_prospective_sample(self):
        x = s.report(self.start, self.samples)["observations"]
        self.assertEqual(x[0]["merged"], [])
        actual = next(o for o in x if o["merged"])
        self.assertTrue(actual["first_ok"])
        self.assertEqual(actual["merged"][0]["error_s"], -120)
        self.assertEqual(len(actual["pending"]), 8)
        # A changed version and a withdrawal stay visible, and the order is no longer scored.
        self.assertEqual((x[2]["revision_or_draft_changed"], x[2]["withdrawn"], x[2]["first_ok"]), ([122], [123], None))

    def test_roll_forward_and_sensitivity(self):
        x = s.retrospective(self.start)
        self.assertEqual((x["next_trials"], x["first_correct"], x["next_median_abs_error_s"]), (8,7,60))
        a,b = x["windows"]
        self.assertEqual((a["merged"],b["merged"]), (9,11))
        self.assertEqual((a["median_open_to_merge_s"], b["median_open_to_merge_s"]), (4440,8160))
        self.assertEqual((a["without_incident_count"], b["without_incident_count"]), (8,10))

    def test_unavailable_or_changed_is_not_a_verified_merge(self):
        snap = deepcopy(self.samples[0])
        r = next(x for x in self.start["rows"] if x["n"] == 121)
        at = snap["begin"]
        snap["rows"] = [dict(r, updated=at, closed=at, merged=at, head="changed")]
        snap["total_open"] -= 1
        snap["total_closed"] += 1
        out = s.compare(self.start, snap)
        self.assertEqual(out["revision_or_draft_changed"], [121])
        self.assertFalse(out["merged"])
        snap["rows"][0]["head"] = r["head"]
        self.assertTrue(s.compare(self.start, snap)["first_ok"])
        with self.assertRaises(ValueError):
            s.report(self.start, [snap, self.samples[1]])

    def test_unknown_coverage_never_silently_passes(self):
        for mutation in (dict(total_open=1), dict(total_closed=1), dict(begin=self.start["begin"]),
                         dict(seen=self.samples[0]["seen"] + [121])):
            with self.assertRaises(ValueError):
                s.compare(self.start, dict(self.samples[0], **mutation))
        with self.assertRaises(ValueError):
            s.report(self.start, list(reversed(self.samples)))


class T3ThroughReport(unittest.TestCase):
    def test_three_providers_on_three_stages(self):
        # No service or CLI invocation. Feed the adapter the same synthetic case through three bindings.
        js = """
import {callRows} from "./t3.mjs";
let rows = [];
for(const driver of ["codex","claude","antigravity"]){
  for(const stage of ["research","implementation","review"]){
    const h = {driver,stage,threadId:"thread",environmentId:"lab",runId:stage,
               providerInstanceId:driver,providerThreadId:"pt",runAttemptId:"one",nodeId:"root"};
    const event = {kind:"event",sequence:7,event:{id:"update",threadId:"thread",
      occurredAt:"2026-12-24T00:00:10Z",type:"provider-turn.updated",payload:{
      id:"turn",providerThreadId:"pt",runAttemptId:"one",nodeId:"root",ordinal:1,
      startedAt:"2026-12-24T00:00:00Z",completedAt:"2026-12-24T00:00:10Z",
      status:stage==="review"?"failed":"completed",model:"observed",
      turnTokenUsage:{usageStatus:driver==="codex"?"partial":"complete",usageScope:"main_agent",
      hasSubagents:true,otherUsage:{inputTokens:30,outputTokens:10},inputTokens:100,
      cachedInputTokens:70,outputTokens:20,reasoningTokens:5}}}};
    rows.push(...callRows(h,[event,event],{case:"demo",revision:"v1",requested_model:"requested",matched:true}));
  }
}
console.log(JSON.stringify(rows));
"""
        raw = subprocess.check_output(["node", "--input-type=module", "-e", js], cwd=s.HERE, text=True)
        rows = json.loads(raw)
        result = calls_report(rows + rows)
        self.assertEqual(len(result), 9)
        self.assertEqual({g["unit"] for g in result}, {"turn"})
        self.assertEqual(sum(g["calls"] for g in result), 9)
        self.assertEqual(sum(g["checked"] for g in result), 0)
        self.assertTrue(all(g["actual_model"] == "observed" for g in result))
        for stage in ("research", "implementation", "review"):
            measured = [g["measured"]["call_tokens"] for g in result if g["stage"] == stage]
            self.assertEqual(sum(v["measured"] for v in measured), 2)
            self.assertEqual(sum(v["known_sum"] or 0 for v in measured), 240)
