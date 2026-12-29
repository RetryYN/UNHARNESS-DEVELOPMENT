/** Bridge the existing synthetic CI replay to the disposable independent issuer. */
import { readFileSync } from "node:fs";
import { apply, contribute, issue, plan, read, type Input } from "../issuer/trial.ts";
import { reviewRevision } from "../../unharness/review.ts";

const trial = JSON.parse(readFileSync(0, "utf8"));
const file = process.argv[2];
// Keep family identities consistent across the PR replay and issuer fixtures.
const actors = new Map([["codex", "a"], ["claude", "b"], ["gemini", "c"]]);
const reviewer = actors.get(trial.reviewer);
if (!reviewer || !trial.writers.length) throw Error("missing lineage");
const current: Input["current"] = {
  tenantId:"trial", projectId:"rollback", contractId:"local", requestId:trial.members[0],
  operation:"check", contracts:[], requiredChecks:trial.required,
  repositories:[{name:"fixture/app", base:trial.base, head:trial.head, mergeTree:trial.tree}],
  inputDigest:trial.head, policyDigest:"1".repeat(64), packDigest:"2".repeat(64),
  allowedDiffDigest:trial.tree, scopeDigest:trial.revision.split("/").at(-1),
};
const run = { revision:reviewRevision(current), runId:trial.runId, workerId:"fixture",
  controlEpoch:1, assignmentEpoch:1 };
const input: Input = {current, run, machine:{...run, state:"completed", checks:trial.checks}};
for (const [i, family] of trial.writers.entries()) {
  const writer = actors.get(family);
  if (!writer) throw Error("unknown family");
  contribute(file, input, i === 0 ? "author" : "coauthor", writer);
}
if (!plan(file, input, [reviewer]).eligible.length) throw Error("review unavailable");
const snapshot = read(file, input);
if (!snapshot) throw Error("issuer unavailable");
const head = snapshot.head;
const decision = head?.run.runId === trial.runId && head.run.revision === run.revision
  && head.actor === reviewer && head.result === "pass"
  ? head : issue(file, input, trial.runId, reviewer, "pass", {previous:head?.id});
const result = apply(file, input);
if (result.verdict !== "pass" || !("id" in result) || result.id !== decision.id)
  throw Error("review not current");
console.log(result.id);
