import { deepStrictEqual as same, equal, notEqual, throws } from "node:assert/strict";
import { createHash } from "node:crypto";
import { existsSync, mkdtempSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test, type TestContext } from "node:test";
import { reviewRevision, type ReviewTarget } from "../../unharness/review.ts";
import { apply, contribute, issue, plan, read, recordResolution, type Input } from "./trial.ts";

const hash = (value: string) => createHash("sha256").update(value).digest("hex");
function fixture(t: TestContext) {
  const dir = mkdtempSync(join(tmpdir(), "issuer-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return join(dir, "issuer.sqlite");
}

function change(requestId: string, content = "v1"): Input {
  const current: ReviewTarget = {
    tenantId: "trial", projectId: "app", contractId: "local", requestId, operation: "check",
    inputDigest: hash(content), policyDigest: hash("policy"), packDigest: hash("pack"),
    allowedDiffDigest: hash("diff"), scopeDigest: hash("scope"),
    repositories: [{ name: "fixture/app", base: hash("base"), head: hash(content), mergeTree: hash(content) }],
    contracts: [], requiredChecks: ["test"],
  };
  const run = { revision: reviewRevision(current), runId: "run-" + requestId,
    workerId: "local", controlEpoch: 1, assignmentEpoch: 1 };
  return { current, run, machine: { ...run, state: "completed",
    checks: [{ name: "test", result: "pass", evidenceId: "machine" }] } };
}

test("1: committed receipt survives a dropped response, conflicting replay cannot replace it", t => {
  const db = fixture(t), input = change("A");
  contribute(db, input, "author", "a");
  equal(issue(db, input, "op", "b", "pass", { drop: true }), undefined);
  const first = read(db, input)!.head!.id;
  same(issue(db, input, "op", "b", "pass"), { id: first });
  const { workerId, ...rest } = input.run;
  const reordered = { ...input, run: { workerId, ...rest } };
  same(issue(db, reordered, "op", "b", "pass"), { id: first });
  const reassigned = { ...input, run: { ...input.run, assignmentEpoch: 2 } };
  same(issue(db, reassigned, "op", "b", "pass"), { error: "operation-conflict" });
  same(issue(db, input, "op", "b", "fail"), { error: "operation-conflict" });
  same(issue(db, input, "op", "c", "pass"), { error: "operation-conflict" });
  equal(read(db, input)!.count, 1);
  same(apply(db, input), { verdict: "pass", reason: "reviewed", id: first });
});

test("2: replay returns the old ID but only a new decision supersedes denial", t => {
  const db = fixture(t), input = change("A");
  contribute(db, input, "author", "a");
  const first = issue(db, input, "1", "b", "pass");
  equal(apply(db, input).verdict, "pass");
  const denied = issue(db, input, "2", "b", "fail", { previous: first.id });
  same(issue(db, input, "1", "b", "pass"), first);
  same(apply(db, input), { verdict: "fail", reason: "reviewed", id: denied.id });
  equal(read(db, input)!.count, 2);
  same(recordResolution(db, input, denied.id, "fix"), { recorded: true });
  const next = issue(db, input, "3", "b", "pass", { previous: denied.id, resolution: "fix" });
  notEqual(next.id, first.id);
  notEqual(next.id, denied.id);
  same(apply(db, input), { verdict: "pass", reason: "reviewed", id: next.id });
});

test("2: first delivery of a stale approval cannot displace a denial", t => {
  const db = fixture(t), input = change("A");
  contribute(db, input, "author", "a");
  const delayed = () => issue(db, input, "old", "b", "pass");
  const denial = issue(db, input, "deny", "b", "fail");
  same(delayed(), { error: "stale-head" });
  same(apply(db, input), { verdict: "fail", reason: "reviewed", id: denial.id });
});

test("2: neither another reviewer nor the author can erase an unresolved denial", t => {
  const db = fixture(t), input = change("A");
  contribute(db, input, "author", "a");
  const denial = issue(db, input, "deny", "c", "fail");
  const basis = { previous: denial.id, resolution: "evidence" };
  same(issue(db, input, "other", "b", "pass", basis), { error: "unresolved-denial" });
  same(apply(db, input), { verdict: "fail", reason: "reviewed", id: denial.id });
  same(recordResolution(db, input, denial.id, "evidence"), { recorded: true });
  same(issue(db, input, "self", "a", "pass", basis), { error: "ineligible-review" });
  equal(read(db, input)!.head!.id, denial.id);
  same(issue(db, input, "wrong", "b", "pass", { ...basis, resolution: "wrong" }),
    { error: "unresolved-denial" });
  issue(db, input, "valid", "b", "pass", basis);
  equal(apply(db, input).verdict, "pass");
});

test("4/5: earlier coauthor stays excluded on a revision with incomplete attribution", t => {
  const db = fixture(t), before = change("A"), after = change("A", "v2");
  contribute(db, before, "author", "a");
  contribute(db, before, "coauthor", "b");
  contribute(db, after, "author", "a");
  const excluded = issue(db, after, "1", "b", "pass");
  equal(apply(db, after).reason, "reviewer-not-independent");
  same(plan(db, after, ["a", "b", "b-alt", "c"]).eligible, ["gamma"]);
  issue(db, after, "2", "c", "pass", { previous: excluded.id });
  equal(apply(db, after).verdict, "pass");
});

test("3: unavailable issuer blocks only its decision; edit and another review proceed", t => {
  const db = fixture(t), other = fixture(t), input = change("A"), separate = change("B");
  contribute(db, input, "author", "a");
  issue(db, input, "1", "b", "pass");
  equal(apply(db, input).verdict, "pass");
  renameSync(db, db + ".offline");
  same(apply(db, input), { verdict: "pending", reason: "issuer-unavailable" });
  equal(existsSync(db), false);
  const draft = db + ".draft";
  writeFileSync(draft, "corrected");
  const revised = change("A", readFileSync(draft, "utf8"));
  notEqual(revised.run.revision, input.run.revision);
  contribute(other, separate, "author", "b");
  issue(other, separate, "1", "a", "pass");
  equal(apply(other, separate).verdict, "pass");
  renameSync(db + ".offline", db);
  equal(apply(db, input).verdict, "pass");
  equal(apply(db, revised).verdict, "pending");
});

for (const role of ["coauthor", "child"] as const) {
  test("4: same diff, new " + role + " from an alias of the reviewer", t => {
    const db = fixture(t), input = change("A");
    contribute(db, input, "author", "a");
    const earlier = issue(db, input, "1", "b", "pass");
    equal(apply(db, input).verdict, "pass");
    contribute(db, input, role, "b-alt");
    equal(apply(db, input).reason, "reviewer-not-independent");
    same(plan(db, input, ["a", "b", "b-alt", "c"]).eligible, ["gamma"]);
    issue(db, input, "2", "c", "pass", { previous: earlier.id });
    equal(apply(db, input).verdict, "pass");
  });
}

test("4: missing authors, direct self-review and unresolved child identity cannot pass", t => {
  const db = fixture(t), input = change("A");
  const self = issue(db, input, "1", "a", "pass");
  equal(apply(db, input).reason, "unknown-lineage");
  contribute(db, input, "author", "a");
  equal(apply(db, input).reason, "reviewer-not-independent");
  issue(db, input, "2", "b", "pass", { previous: self.id });
  equal(apply(db, input).verdict, "pass");
  contribute(db, input, "child", "unmapped");
  equal(apply(db, input).reason, "unknown-lineage");
  equal(plan(db, input, ["c"]).alternative, "verify-lineage");
  throws(() => issue(db, input, "3", "unmapped", "pass"), /unknown reviewer/);
});

test("5: changed target needs fresh lineage, machine check and review", t => {
  const db = fixture(t), before = change("A"), after = change("A", "v2");
  contribute(db, before, "author", "a");
  const prior = issue(db, before, "1", "b", "pass");
  equal(apply(db, before).verdict, "pass");
  equal(apply(db, { ...before, current: after.current }).reason, "target-changed");
  contribute(db, after, "author", "a");
  equal(apply(db, after).verdict, "pending");
  same(issue(db, after, "1", "b", "pass"), { error: "operation-conflict" });
  issue(db, after, "2", "b", "pass", { previous: prior.id });
  equal(apply(db, { ...after, machine: before.machine }).reason, "machine-not-current");
  equal(apply(db, after).verdict, "pass");
});

test("6: split assignments retain independent reviewers; joint work needs a third family", t => {
  const db = fixture(t), joint = change("joint"), left = change("A"), right = change("B");
  const pair = ["a", "b"];
  contribute(db, joint, "author", "a");
  contribute(db, joint, "coauthor", "b");
  same(plan(db, joint, pair), { eligible: [], alternative: "split-change-or-reassign" });
  const disallowed = issue(db, joint, "1", "b", "pass");
  equal(apply(db, joint).verdict, "pending");
  contribute(db, left, "author", "a");
  contribute(db, right, "author", "b");
  same(plan(db, left, pair).eligible, ["beta"]);
  same(plan(db, right, pair).eligible, ["alpha"]);
  issue(db, left, "1", "b", "pass");
  issue(db, right, "1", "a", "pass");
  equal(apply(db, left).verdict, "pass");
  equal(apply(db, right).verdict, "pass");
  same(plan(db, joint, [...pair, "c"]), { eligible: ["gamma"], alternative: null });
  issue(db, joint, "2", "c", "pass", { previous: disallowed.id });
  equal(apply(db, joint).verdict, "pass");
});
