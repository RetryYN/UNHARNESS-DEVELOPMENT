import { test } from "node:test";
import assert from "node:assert/strict";
import { admissionRevision, assessAdmission } from "../../unharness/admission.ts";
import { compareRoute } from "./adapter.ts";

// All authorities and observations are synthetic and local. No actual delegation.
const base = {
  tenantId: "example", projectId: "app", contractId: "local", requestId: "trial", operation: "check",
  repositories: [{name: "demo/app", base: "a".repeat(40), head: "b".repeat(40), mergeTree: "c".repeat(40)}],
  contracts: [], requiredChecks: ["isolated-component", "isolated-composition"],
  ...Object.fromEntries(["inputDigest", "packDigest", "policyDigest", "scopeDigest", "allowedDiffDigest",
    "artifactDigest", "provenanceDigest", "dependenciesDigest", "compositionDigest",
    "destinationsDigest", "environmentDigest"].map((k,i) => [k, (i+1).toString(16).repeat(64)]))
};
const now = 105, binding = { target: admissionRevision(base), assignment: 2,
  route: "worker-b/adapter-revision-2/model-a/skill-revision-5", expiresAtMs: 110 };
const grant = { ...binding, revoked: false, required: ["app:test"], allowed: ["app:read","app:test"],
  transfers: [], budget: {unit: "turn", total: 5, used: 3} };
const seen = { ...binding, observedAtMs: 100, verifiedComplete: true, enforcement: "native",
  tools: ["app:test"], transfers: [], cap: {unit: "turn", window: "remaining-task", amount: 2} };
const check = (observation, mandate) =>
  compareRoute(base, {...grant, ...mandate}, {...seen, ...observation}, now);
function held(result, reason) { assert.deepEqual(result, {state:"hold", reason}); }

test("AT-12/46: a fresh supervisor can enforce the same or narrower scope", () => {
  const supervisor = {enforcement:"supervisor", cap:{...seen.cap, amount:1}};
  assert.equal(check().state,"candidate");
  assert.equal(check(supervisor).state,"candidate");
  for (const enforcement of ["native","supervisor"]) {
    held(check({enforcement,verifiedComplete:false}),"unverified-controls");
    for (const tools of [[], ["app:test","app:write"], ["other:test"], undefined])
      held(check({enforcement,tools}),"operation-scope");
  }
  held(check({enforcement:"declared"}),"unverified-controls");
});

test("AT-31: stale observations and other tenants cannot qualify a replacement", () => {
  for (const patch of [{target:"earlier"}, {route:"worker-b/adapter-revision-1/model-a/skill-revision-5"},
                       {assignment:1}, {observedAtMs:106}, {expiresAtMs:105}, {expiresAtMs:NaN}])
    held(check(patch),"observation-not-current");
  for (const patch of [{revoked:true}, {revoked:undefined}, {expiresAtMs:105}, {assignment:-1}])
    held(check({},patch),"delegation-not-current");
  held(compareRoute({...base,tenantId:"other"}, grant, seen, now),"delegation-not-current");
  held(compareRoute({...base,scopeDigest:""}, grant, seen, now),"invalid-target");
});

test("AT-46: spent budget is not reset or converted from steps or per-child limits", () => {
  for (const patch of [{unit:"step"}, {window:"per-child"}, {amount:3}, {amount:0},
                       {amount:-2}, {amount:1.1}, {amount:Infinity}])
    held(check({cap:{...seen.cap,...patch}}),"remaining-budget");
  for (const used of [-1,4,5,6,null]) held(check({}, {budget:{...grant.budget,used}}),"remaining-budget");
  held(check({cap:undefined}),"remaining-budget");
  held(check({}, {budget:undefined}),"remaining-budget");
});

test("AT-37: one expressly allowed transfer leaves all other purposes, destinations and data out", () => {
  const counters = ["telemetry","ops","counts"];
  const mandate = {transfers:[counters]};
  held(check({transfers:[counters]}),"transfer-scope");
  assert.equal(check({transfers:[counters]},mandate).state,"candidate");
  assert.equal(check({transfers:[]},mandate).state,"candidate");
  for (const extra of [["dependency-lookup","ops","counts"],["telemetry","other","counts"],
                       ["telemetry","ops","content"],["model-api","provider","prompt"]])
    held(check({transfers:[counters,extra]},mandate),"transfer-scope");
  for (const transfers of [null,undefined,[["telemetry","ops"]],[["telemetry","unknown","counts"]]])
    held(check({transfers},mandate),"unknown-transfers");
});

test("AT-31: hold only the unsupported route and leave independent work eligible for comparison", () => {
  const other = {...base,requestId:"other"};
  const independent = {target:admissionRevision(other),route:"local/reader-revision-1"};
  const results = [check({cap:undefined}),
    check({route:"worker-c/adapter-revision-1",enforcement:"supervisor"},{route:"worker-c/adapter-revision-1"}),
    compareRoute(other,{...grant,...independent,budget:null},{...seen,...independent,cap:undefined},now)];
  assert.deepEqual(results.map(x => x.state),["hold","candidate","candidate"]);
});

// The pre-existing gate still needs current, separate machine and reviewer evidence.
test("AT-39/46: changing the observed route invalidates prior admission evidence", () => {
  const {revision,current} = check();
  const run = {revision,runId:"run",workerId:"worker-b",controlEpoch:1,assignmentEpoch:2};
  const machine = {...run,state:"completed",checks:base.requiredChecks.map(name =>
    ({name,result:"pass",evidenceId:name}))};
  const independent = {...run,actorId:"reviewer",family:"b",priorVerdictsHidden:true,mission:"red-team",
    issuedAtMs:100,expiresAtMs:110,revoked:false,openFindings:0,evidenceId:"review",result:"pass"};
  const contributors = {...run,complete:true,writers:[{actorId:"writer",family:"a"}]};
  const proof = {current,run,machine,contributors,independent,nowMs:now};
  assert.equal(assessAdmission(proof).verdict,"pass");
  assert.equal(assessAdmission({...proof,independent:undefined}).verdict,"pending");
  for (const next of [check({enforcement:"supervisor"}),check({cap:{...seen.cap,amount:1}}),
                      check({route:"worker-b/adapter-revision-2/model-b/skill-revision-5"},{route:"worker-b/adapter-revision-2/model-b/skill-revision-5"}),
                      check({assignment:3},{assignment:3}),
                      check({transfers:[["telemetry","ops","counts"]]}, {transfers:[["telemetry","ops","counts"]]})]) {
    assert.equal(next.state,"candidate");
    assert.deepEqual(assessAdmission({...proof,current:next.current}),{verdict:"pending",reason:"target-changed"});
  }
  assert.equal(check({observedAtMs:104},{allowed:[...grant.allowed].reverse()}).revision,revision);
});
