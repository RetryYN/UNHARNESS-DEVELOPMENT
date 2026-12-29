import { deepStrictEqual, equal, throws } from "node:assert/strict";
import { test } from "node:test";
import { assessReview, matchesCurrent, reviewRevision, type ReviewInput, type ReviewTarget } from "./review.ts";

const app = { name: "example/app", base: "1".repeat(40), head: "2".repeat(40), mergeTree: "3".repeat(40) };
const api = { name: "example/api", base: "4".repeat(40), head: "5".repeat(40), mergeTree: "6".repeat(40) };
const spec = { owner: api.name, path: "spec/input.json", digest: "f".repeat(64) };
const current: ReviewTarget = {
  tenantId: "sample", projectId: "example", contractId: "c1", requestId: "request-1",
  operation: "check", inputDigest: "a".repeat(64), policyDigest: "b".repeat(64),
  packDigest: "c".repeat(64), allowedDiffDigest: "d".repeat(64), scopeDigest: "e".repeat(64),
  repositories: [app, api], contracts: [spec], requiredChecks: ["unit", "contract"],
};
const run = { revision: reviewRevision(current), runId: "r1", workerId: "pc1", controlEpoch: 1, assignmentEpoch: 3 };
const writer = { actorId: "writer", family: "alpha" };
const contributors = { ...run, complete: true, writers: [writer] };
const unit = { name: "unit", result: "pass", evidenceId: "unit-result" } as const;
const contract = { name: "contract", result: "pass", evidenceId: "contract-result" } as const;
const machine = { ...run, state: "completed", checks: [unit, contract] } as const;
const independent = { ...run, actorId: "reader", family: "beta", result: "pass",
  evidenceId: "review", priorVerdictsHidden: true } as const;
const ok: ReviewInput = { current, run, contributors, machine, independent };

test("AT-07: CLI and MCP agree even if checkout, time and enumeration order differ", () => {
  const cli = { ...current, transport: "cli", checkout: "/tmp/a", timestamp: 1 };
  const mcp = { ...current, transport: "mcp", checkout: "C:/other", timestamp: 2,
    repositories: [api, { ...app, name: "Example/App" }], requiredChecks: ["contract", "unit"] };
  equal(reviewRevision(cli), reviewRevision(mcp));
  equal(assessReview({ ...ok, current: mcp }).verdict, "pass");
});

test("AT-07/08: any single change to a pinned input invalidates a previous pass", () => {
  const other = "9".repeat(64);
  const changes: Partial<ReviewTarget>[] = [
    { policyDigest: other }, { packDigest: other }, { inputDigest: other },
    { scopeDigest: other }, { allowedDiffDigest: other }, { requiredChecks: ["unit"] },
    { tenantId: "t2" }, { projectId: "p2" }, { requestId: "r2" }, { contractId: "c2" },
    { contracts: [{ ...spec, digest: other }] }, { contracts: [{ ...spec, owner: app.name }] },
    { contracts: [{ ...spec, path: "spec/other.json" }] },
    ...["head", "base", "mergeTree"].map(key => ({ repositories: [app, { ...api, [key]: "7".repeat(40) }] })),
  ];
  for (const change of changes) {
    const next = { ...current, ...change };
    equal(matchesCurrent(run.revision, next), false, JSON.stringify(change));
    deepStrictEqual(assessReview({ ...ok, current: next }), { verdict: "pending", reason: "target-changed" });
  }
  equal(assessReview(ok).verdict, "pass");
});

test("AT-08: after a rule change both reports must be renewed", () => {
  const next = { ...current, policyDigest: "8".repeat(64) };
  const updated = { ...run, revision: reviewRevision(next), runId: "r2" };
  const fresh = { ...ok, current: next, run: updated, contributors: { ...contributors, ...updated },
    machine: { ...machine, ...updated }, independent: { ...independent, ...updated } };
  equal(assessReview({ ...fresh, machine }).verdict, "pending");
  equal(assessReview({ ...fresh, independent }).verdict, "pending");
  equal(assessReview(fresh).verdict, "pass");
});

test("AT-07: reject ambiguous targets and malformed pins before running", () => {
  const changes: Partial<ReviewTarget>[] = [
    { repositories: [] }, { repositories: [api, { ...api, name: "Example/API" }] },
    { repositories: [{ ...api, base: "0".repeat(40) }] }, { repositories: [{ ...api, head: "HEAD" }] },
    { contracts: [{ ...spec, path: "../outside.json" }] }, { contracts: [spec, spec] },
    { contracts: [{ ...spec, owner: "elsewhere/other" }] }, { policyDigest: "" },
    { requiredChecks: [] }, { requiredChecks: ["unit", "unit"] },
  ];
  for (const change of changes) {
    const next = { ...current, ...change };
    throws(() => reviewRevision(next), TypeError);
    equal(assessReview({ ...ok, current: next }).verdict, "pending");
  }
});

test("AT-03: recheck authors and child contributors when applying the review", () => {
  const later = { actorId: "child", family: "BETA" };
  for (const writers of [[], new Array<typeof writer>(1), [writer, later], [{ ...writer, actorId: "Reader" }],
    [{ ...writer, family: "unknown" }], [{ ...writer, family: "不明" }], [{ ...writer, actorId: "" }]]) {
    equal(assessReview({ ...ok, contributors: { ...contributors, writers } }).verdict, "pending");
  }
  equal(assessReview({ ...ok, contributors: { ...contributors, complete: false } }).verdict, "pending");
  for (const patch of [{ priorVerdictsHidden: false }, { family: "UNKNOWN" }, { evidenceId: unit.evidenceId }]) {
    equal(assessReview({ ...ok, independent: { ...independent, ...patch } }).verdict, "pending");
  }
  equal(assessReview({ run, current, machine, contributors }).verdict, "pending");
});

test("AT-03/08: no mixing of retries, detached workers, control or assignment generations", () => {
  for (const patch of [{ runId: "r0" }, { workerId: "pc2" }, { assignmentEpoch: 2 }, { controlEpoch: 0 }]) {
    for (const key of ["machine", "independent", "contributors"] as const) {
      equal(assessReview({ ...ok, [key]: { ...ok[key], ...patch } }).verdict, "pending");
    }
  }
  equal(assessReview({ ...ok, run: { ...run, controlEpoch: -1 } }).verdict, "pending");
});

test("AT-13: defects differ from checker failures, unexecuted checks and incomplete evidence", () => {
  const defect = { ...unit, result: "fail" } as const;
  equal(assessReview({ ...ok, machine: { ...machine, checks: [defect, contract] } }).verdict, "fail");
  equal(assessReview({ ...ok, independent: { ...independent, result: "fail" } }).verdict, "fail");
  equal(assessReview({ ...ok, machine: { ...machine, state: "failed" } }).verdict, "pending");
  equal(assessReview({ current, run, independent, contributors }).verdict, "pending");
  for (const checks of [[], [unit], [unit, unit], [defect], [unit, contract, unit],
    [unit, { ...contract, evidenceId: "" }], [unit, { ...contract, name: "unexpected" }]]) {
    equal(assessReview({ ...ok, machine: { ...machine, checks } }).verdict, "pending");
  }
});

test("AT-46: switching model names cannot make a contributor an independent reviewer", () => {
  // Reconstruct the overlap of contributors in the CMS migration. Identities are synthetic.
  const writers = [{ actorId: "writer-A", family: "codex" }, { actorId: "neon", family: "AG" }];
  for (const [actorId, family, expected] of [
    ["carbon", "ag", "pending"], ["other-worker", "codex", "pending"],
    ["neon", "claude", "pending"], ["independent", "claude", "pass"],
  ] as const) {
    const input = { ...ok, contributors: { ...contributors, writers },
      independent: { ...independent, actorId, family } };
    equal(assessReview(input).verdict, expected);
    equal(assessReview({ ...input, independent: undefined }).verdict, "pending");
  }
});

test("AT-03: a reviewer who later contributed via a different client loses independence on the same revision", () => {
  const first = { ...ok, independent: { ...independent, actorId: "ag-review", family: "family-c" } };
  equal(assessReview(first).verdict, "pass");
  const changed = { ...contributors, writers: [writer, { actorId: "child-on-another-route", family: "Family-C" }] };
  deepStrictEqual(assessReview({ ...first, contributors: changed }),
    { verdict: "pending", reason: "reviewer-not-independent" });
  equal(assessReview({ ...first, contributors: changed, independent }).verdict, "pass");
});
