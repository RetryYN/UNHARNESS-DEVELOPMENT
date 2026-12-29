import { deepStrictEqual as same, equal, notEqual, throws } from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { replay, type Scenario } from "./pr_replay.ts";

const a = { id: "A", author: "codex", path: "src/a.ts", before: "1", after: "2" };
const b = { ...a, id: "B", author: "claude", path: "src/b.ts" };
const c = { ...a, id: "C", path: "src/c.ts" };
const batch: Scenario = { mode: "batch", prs: [a, b] };
const prefetch: Scenario = { mode: "prefetch", spare: 2, prs: [a, b, c] };

test("AT-03: single-family work continues without independent approval, two can review separately", () => {
  const solo = replay({ families: ["codex", "CODEX"] });
  same(solo.accepted, []);
  equal(solo.trials.length, 3);
  for (const trial of solo.trials) {
    same(trial.eligible, []);
    equal(trial.reviewer, null);
    equal(trial.verdict, "pending");
    equal(trial.resume, "independent-family-required");
    equal(trial.checks.length, 3);
  }
  const pair = replay({ ...batch, families: ["codex", "claude"] });
  same(pair.deferred, [{ ids: ["A", "B"], reason: "no-independent-family" }]);
  same(pair.trials.map(t => t.reviewer), ["claude", "codex"]);
  same(pair.trials.map(t => t.members), [["A"], ["B"]]);
  equal(pair.trials[1].base, pair.trials[0].tree);
  const trio = replay(batch);
  equal(trio.trials.length, 1);
  same(trio.trials[0].eligible, ["gemini"]);
  same(trio.trials[0].excluded, { codex: "contributor", claude: "contributor" });
  same(trio.accepted, ["A", "B"]);
});

test("AT-03/46: delegated edits, integrators, shared verdicts and limits are rechecked", () => {
  const child = replay({ prs: [{ ...a, children: ["Claude"], coauthors: ["gemini"] }] });
  same(child.trials[0].eligible, []);
  equal(child.trials[0].verdict, "pending");
  const joint = replay({ ...batch, integrators: ["gemini"] });
  equal(joint.deferred[0].reason, "no-independent-family");
  same(joint.trials.map(t => t.members), [["A"], ["B"]]);
  const blind = replay({ ...batch, hidden: false }).trials[0];
  equal(blind.verdict, "pending");
  equal(blind.reason, "reviewer-not-independent");
  const stopped = replay({ prs: [a, b], unavailable: ["claude", "gemini"] });
  same(stopped.trials.map(t => t.verdict), ["pending", "pass"]);
  equal(stopped.trials[0].excluded.claude, "unavailable");
  same(stopped.accepted, ["B"]);
});

test("AT-07/08: verify previous revision against the precise order, base, diff, tree and required IDs", () => {
  const original = replay(batch).trials[0];
  const previous = original.revision;
  equal(replay({ ...batch, previous, checks: original.required.toReversed() }).trials[0].previousMatches, true);
  const changes: Scenario[] = [
    { base: "next" }, { prs: [b, a] }, { prs: [a, { ...b, after: "3" }] },
    { checks: ["other", "tools", "unharness"] }, { prs: [a] },
  ];
  for (const change of changes) {
    const next = replay({ ...batch, previous, ...change }).trials[0];
    equal(next.previousMatches, false);
    notEqual(next.revision, original.revision);
  }
  const inherited = replay({ ...batch, previous: replay({ prs: [a] }).trials[0].revision });
  equal(inherited.trials[0].previousMatches, false);
});

test("AT-03/45: actual permission change and same-file conflict prevent optimistic grouping", () => {
  const typo = { ...a, path: "guide.md", label: "typo", before: "teh", after: "the" };
  equal(replay({ ...batch, prs: [typo, b] }).trials.length, 1);
  const high = replay({ ...batch, prs: [{ ...typo, after: "permission=admin" }, b] });
  equal(high.deferred[0].reason, "high-impact");
  equal(high.trials[0].impact, "high");
  same(high.trials.map(t => t.members), [["A"], ["B"]]);
  const sameFile = replay({ ...prefetch, prs: [a, { ...b, path: a.path }] });
  equal(sameFile.deferred[0].reason, "same-file");
  equal(sameFile.trials.some(t => t.speculative), false);
});

test("AT-45: aliases of one Windows file cannot be batched or prefetched", () => {
  for (const path of ["src/A.ts", "./src/a.ts", "src\\a.ts", "lib/../src/a.ts"]) {
    for (const scenario of [batch, prefetch]) {
      const result = replay({ ...scenario, prs: [a, { ...b, path, before: a.after, after: "3" }] });
      equal(result.deferred[0]?.reason, "same-file", path);
      same(result.trials.map(t => t.members), [["A"], ["B"]]);
      equal(result.trials.some(t => t.speculative), false);
      same(result.accepted, ["A", "B"]);
    }
  }
});

test("AT-03: Windows separators do not hide permission changes", () => {
  for (const path of ["auth\\login.ts", ".\\AUTH\\login.ts", "src\\auth\\login.ts"]) {
    const result = replay({ ...batch, prs: [{ ...a, path, label: "typo" }, b] });
    equal(result.trials[0].impact, "high");
    equal(result.deferred[0]?.reason, "high-impact");
  }
});

test("AT-03: integration work excludes its family in serial and speculative reviews", () => {
  const input = { prs: [a, b], families: ["gemini", "codex", "claude"], integrators: ["GEMINI"] };
  const serial = replay(input).trials[1];
  const ahead = replay({ ...prefetch, ...input }).trials[1];
  equal(ahead.speculative, true);
  equal(ahead.base, serial.base);
  equal(ahead.revision, serial.revision);
  for (const t of [serial, ahead]) {
    equal(t.excluded.gemini, "contributor");
    same(t.eligible, ["codex"]);
    equal(t.reviewer, "codex");
  }
  const shortage = replay({ ...prefetch, ...input, unavailable: ["codex"] });
  same(shortage.accepted, ["A"]);
  equal(shortage.trials[1].verdict, "pending");
});

test("AT-45: a stale preimage cannot overwrite a previous change or block an unrelated PR", () => {
  for (const mode of ["individual", "batch", "prefetch"] as const) {
    const stale = { ...b, path: a.path, after: "3" };
    const result = replay({ mode, spare: 2, prs: [a, stale, c] });
    same(result.accepted, ["A", "C"]);
    equal(result.deferred.some(d => d.ids.join("") === "B" && d.reason === "stale-before"), true);
    equal(result.trials.some(t => t.ids.includes("B")), false);
    const revised = { ...stale, before: a.after };
    same(replay({ mode, prs: [a, revised] }).accepted, ["A", "B"]);
    same(replay({ mode, prs: [a, revised], drop: "A" }).accepted, []);
  }
});

test("AT-45: a nonexistent fault injection cannot silently pass", () => {
  throws(() => replay({ ...batch, fail: [["A", "missing"]] }), TypeError);
});

test("AT-45: a combined defect survives isolated passes while unrelated work proceeds", () => {
  const result = replay({ ...batch, prs: [a, b, c], fail: [["A", "B"]] });
  same(result.trials.map(t => t.ids), [["A", "B"], ["A"], ["B"], ["C"]]);
  same(result.trials.map(t => t.verdict), ["fail", "pass", "pass", "pass"]);
  same(result.trials.map(t => t.discarded), [false, true, true, false]);
  equal(result.trials[0].checks[0].result, "fail");
  same(result.accepted, ["C"]);
});

test("AT-07/45: speculative B targets post-A base exactly like serial B, never batch AB", () => {
  const serial = replay({ prs: [a, b, c] }).trials;
  const combined = replay(batch).trials[0];
  const ahead = replay({ ...prefetch, previous: combined.revision }).trials;
  same(ahead.map(t => t.speculative), [false, true, true]);
  for (const [i, t] of ahead.entries()) {
    const plan = serial[i];
    same([t.base, t.tree, t.revision, t.ids, t.members, t.writers, t.eligible, t.reviewer],
         [plan.base, plan.tree, plan.revision, plan.ids, plan.members, plan.writers, plan.eligible, plan.reviewer]);
  }
  equal(ahead[1].base, ahead[0].tree);
  equal(ahead[1].tree, combined.tree);
  notEqual(ahead[1].base, combined.base);
  equal(ahead[1].previousMatches, false);
  const failing = replay({ ...prefetch, fail: [["A", "B"]] });
  same(failing.trials.map(t => t.verdict), ["pass", "fail", "pending", "pass"]);
  same(failing.trials.map(t => t.ids.join("")), ["A", "AB", "ABC", "AC"]);
  equal(failing.trials[2].discarded, true);
  same(failing.accepted, ["A", "C"]);
});

test("AT-45: losing A invalidates only its descendants, preserving wasted checks", () => {
  const result = replay({ ...prefetch, drop: "A" });
  same(result.trials.map(t => t.ids.join("")), ["A", "AB", "ABC", "B", "BC"]);
  same(result.trials.map(t => t.speculative), [false, true, true, false, true]);
  same(result.trials.map(t => t.discarded), [true, true, true, false, false]);
  for (const t of result.trials.slice(0, 3)) {
    equal(t.verdict, "pending");
    equal(t.reason, "target-changed");
    same(t.checks.map(c => c.name), t.required);
  }
  same(result.accepted, ["B", "C"]);
  equal(new Set(result.trials.map(t => t.runId)).size, result.trials.length);
  const afterA = replay({ ...prefetch, drop: "B" });
  same(afterA.accepted, ["A", "C"]);
  same(afterA.trials.map(t => t.discarded), [false, true, true, false]);
  same(afterA.trials.at(-1)!.ids, ["A", "C"]);
});

test("AT-45: no speculative capacity and explicit dependencies", () => {
  const noSpare = replay({ ...prefetch, spare: 0, drop: "A" });
  equal(noSpare.trials.length, 3);
  equal(noSpare.trials.some(t => t.speculative), false);
  const result = replay({ ...prefetch, prs: [a, { ...b, depends: ["A"] }, c], fail: [["A"]] });
  same(result.trials.map(t => t.ids), [["A"], ["C"]]);
  same(result.accepted, ["C"]);
  equal(result.deferred.some(d => d.ids.join("") === "B" && d.reason === "dependency"), true);
});

test("AT-07: same tree cannot identify distinct scenarios, reviewers or attempts", () => {
  const first = replay({ prs: [a], attempt: "1" }).trials[0];
  for (const other of [
    replay({ prs: [a], attempt: "2" }),
    replay({ prs: [a], attempt: "1", unavailable: ["claude"] }),
    replay({ prs: [{ ...a, id: "D" }], attempt: "1" }),
  ]) {
    equal(other.trials[0].tree, first.tree);
    notEqual(other.trials[0].runId, first.runId);
  }
});

test("AT-07: ambiguous fixture and missing mandatory checks are not approvals", () => {
  for (const input of [{ checks: [] }, { checks: ["x", "x"] }, { prs: [a, a] },
    { prs: [{ ...a, children: ["unknown"] }] }, { spare: -1 }]) {
    throws(() => replay(input), TypeError);
  }
});

test("JSON entry accepts a BOM-prefixed batch and returns only synthetic evidence", () => {
  const path = fileURLToPath(new URL("./pr_replay.ts", import.meta.url));
  const inputs = [batch, prefetch];
  const r = spawnSync(process.execPath, [path], { input: "\uFEFF" + JSON.stringify(inputs), encoding: "utf8" });
  equal(r.status, 0, r.stderr);
  same(JSON.parse(r.stdout), inputs.map(replay));
  equal(JSON.parse(r.stdout)[0].simulated, true);
});

test("AT-45: a retained prefix reconstructs the base without issuing a new receipt", () => {
  const input = { prs: [a, { ...c, depends: ["A"] }], integrators: ["claude"] };
  const [prior, current] = replay(input).trials;
  const retained = { ids: ["A"], tree: prior.tree };
  const result = replay({ ...input, retained });
  same(result.submitted, ["C"]);
  same(result.accepted, ["C"]);
  equal(result.trials.length, 1);
  const [retry] = result.trials;
  equal(retry.base, prior.tree);
  equal(retry.revision, current.revision);
  same(retry.writers, ["claude", "codex"]);
  same(retry.eligible, ["gemini"]);
  notEqual(retry.runId, current.runId);
  throws(() => replay({ ...input, retained: { ...retained, tree: "other" } }), /tree/);
  throws(() => replay({ ...input, retained: { ...retained, ids: ["C"] } }), /prefix/);
  throws(() => replay({ ...input, retained, drop: "C" }), /prefix/);
  throws(() => replay({ prs: [{ ...a, depends: ["C"] }, c], retained }), /prefix/);
});

test("AT-45: admit lookahead before choosing the first layout and keep its own reports", () => {
  const checks = ["first", "second", "last"];
  const layout = [["first", "second"], ["last"]];
  const firstLayouts = [[["first"], ["second"], ["last"]], layout, [checks]];
  const spec = [["last", "first", "second"]];
  const input = { ...prefetch, layout, checks, firstLayouts, speculativeLayout: spec };
  const result = replay({ ...input, prs: [a, b, { ...c, depends: ["B"] }] });
  same(result.trials.map(t => t.layout), [layout, spec, layout]);
  same(result.trials[1].checks.map(c => c.name), spec[0]);
  same(replay(input).trials[0].layout, [checks]);
  same(replay({ ...input, prs: [a] }).trials[0].layout, firstLayouts[0]);
  throws(() => replay({ ...input, firstLayouts: [] }), /assignment/);
  throws(() => replay({ ...input, speculativeLayout: [["first"]] }), /coverage/);
});

test("AT-45: replay only the assigned lanes under a fresh attempt", () => {
  const initial = { prs: [a], checks: ["first", "other", "last"], attempt: "after" };
  const layout = [["last"], ["other", "first"]];
  const [retry] = replay({ ...initial, layout }).trials;
  const [original] = replay(initial).trials;
  equal(retry.revision, original.revision);
  notEqual(retry.runId, original.runId);
  same(retry.checks.map(c => [c.name, c.lane]), [["last", 0], ["other", 1], ["first", 1]]);
  const [fault] = replay({ ...initial, layout, fail: [["A"]] }).trials;
  equal(fault.verdict, "fail");
  same(fault.checks.filter(c => c.result === "fail").map(c => c.name), ["first"]);
  throws(() => replay({ ...initial, layout: [["last", "other"]] }), /coverage/);
});
