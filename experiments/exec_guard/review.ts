/** Trusted local fixture only. The issuer reads on a second SQLite connection. */
import {readFileSync} from "node:fs";
import {apply, contribute, issue} from "../issuer/trial.ts";
import {reviewRevision} from "../../unharness/review.ts";
import type {Evidence} from "../execute/receive.ts";

const req = JSON.parse(readFileSync(0, "utf8"));
const {file, assignment, action, evidence} = req;
const {operation, worker, generation, target} = assignment;

function prepare(): Evidence {
  const current = {
    tenantId:"fixture", projectId:"guard", contractId:"local", requestId:operation, operation:"check" as const,
    inputDigest:"1".repeat(64), policyDigest:"2".repeat(64), packDigest:"3".repeat(64),
    allowedDiffDigest:"4".repeat(64), scopeDigest:"5".repeat(64), contracts:[],
    requiredChecks:["fixture"], repositories:[{name:"fixture/repo", base:req.base, head:target, mergeTree:req.tree}],
  };
  const revision = reviewRevision(current);
  const run = {revision, workerId:worker, runId:operation + generation, controlEpoch:1, assignmentEpoch:generation};
  const input = {current, run, machine:{...run, state:"completed" as const, checks:req.checks}};
  contribute(file, input, "author", "a");
  const decision = issue(file, input, run.runId, "b", "pass").id;
  if (!decision) throw Error("missing decision");
  const grant = {operation, actor:worker, generation, revision, decision, action:"merge" as const,
    revoked:false, expires:req.expires};
  return {input, grant, review:{id:decision, revoked:false, openFindings:0}};
}

function step() {
  if (action === "prepare") return prepare();
  const {input, grant, review}: Evidence = evidence;
  if (action === "contribute") {
    contribute(file, input, req.role, req.actor);
    return true;
  }
  if (action === "followup") {
    return issue(file, input, "later", "c", req.result, {previous:review.id}).id;
  }
  if (action !== "check") throw Error("unsupported action");
  const decision = apply(file, input);
  return decision.verdict === "pass" && "id" in decision && decision.id === review.id &&
    review.revoked === false && review.openFindings === 0 && review.id === grant.decision &&
    grant.action === "merge" && grant.revoked === false && grant.revision === reviewRevision(input.current) &&
    input.run.assignmentEpoch === generation && grant.expires > Date.now();
}
console.log(JSON.stringify(step()));
