// Only the trusted fixture publishes. A delivery carries the original order.
import {readFileSync} from "node:fs";
import {reviewRevision} from "../../unharness/review.ts";
import {contribute, issue, read} from "../issuer/trial.ts";
import {publish, receive} from "./receive.ts";

const {file, action, assignment, expires, version, order, evidence} =
  JSON.parse(readFileSync(0, "utf8"));
const {operation, target, worker, generation} = assignment;

function step() {
  if (action === "receive") return receive(file, order, worker);
  if (action === "publish") return publish(file, evidence, version);
  if (action === "deny")
    return issue(file,evidence.input,"denial","b","fail",{previous:evidence.review.id});
  if (action !== "prepare") throw Error("unknown step");
  const current = {
    tenantId:"tenant", projectId:"project", contractId:"contract", requestId:operation, operation:"check",
    inputDigest:"1".repeat(64), policyDigest:"2".repeat(64), packDigest:"3".repeat(64),
    allowedDiffDigest:"4".repeat(64), scopeDigest:"5".repeat(64), contracts:[], requiredChecks:["flow"],
    repositories:[{name:"fixture/repo",base:"a".repeat(40),head:target,mergeTree:"c".repeat(40)}],
  };
  const revision = reviewRevision(current);
  const run = {revision, workerId:worker, runId:operation + generation, controlEpoch:1, assignmentEpoch:generation};
  const input = {current,run,machine:{...run,state:"completed",
    checks:[{name:"flow",result:"pass",evidenceId:"check-"+run.runId}]}};
  contribute(file,input,"author",worker);
  const head = read(file,input)?.head;
  const decision = head?.run.runId === run.runId && head.run.revision === revision && head.result === "pass" && head.actor === "b"
    ? head.id
    : issue(file,input,run.runId,"b","pass",{previous:head?.id}).id;
  if (!decision) throw Error("unconfirmed decision");
  const request = {operation,actor:worker,generation,revision,decision,action:"merge"};
  const grant = {...request,expires,revoked:false};
  return {order:request, evidence:{input,grant,history:{...grant},review:{id:decision,revoked:false,openFindings:0}}};
}
console.log(JSON.stringify(step()));
