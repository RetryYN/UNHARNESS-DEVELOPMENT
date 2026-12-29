/** Optional composition rehearsal. Local Git observations, synthetic declarations and receipts.
 * This does not issue approvals, perform a merge or authenticate an auditor. */
import { deepStrictEqual, equal, notEqual, ok } from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { fileURLToPath } from "node:url";
import { test } from "node:test";
import { checkMembership } from "../../unharness/membership.ts";
import { assessReview, reviewRevision } from "../../unharness/review.ts";
import { admissionRevision, assessAdmission, type AdmissionTarget } from "../../unharness/admission.ts";
import { assessFeedback, assessRuleCandidate } from "../../unharness/autonomy.ts";

// The AT-06 fixture runs reviewRevision and checkContractUpdate against two disposable repositories.
const script = fileURLToPath(new URL("../contracts/observe.mjs", import.meta.url));
const [meta, ...trials] = execFileSync(process.execPath, [script], { encoding: "utf8" })
  .trim().split("\n").map(line => JSON.parse(line));
const first = trials[0].result, refreshed = trials[8].result;
const home = first.pin.owner, client = first.consumer;
const members = [home, client];
const declarations = members.map(repository => ({
  repository, project: { schema_version: "unharness.project/v1", repository_identity: repository },
  product: { schema_version: "unharness.product/v1", product_name: "demo", home, members, contracts: {}, pins: {} },
}));

test("AT-04/06: valid participation does not clear an unmerged consumer reference", () => {
  deepStrictEqual(checkMembership(home, declarations), { ok: true });
  deepStrictEqual(checkMembership(home, declarations.slice(0, 1)),
    { ok: false, repository: client, reason: "unverified-member" });
  equal(first.matchedCommit, meta.provider);
  ok(first.byteLength > 1024 * 1024);
  deepStrictEqual(trials.map(t => t.result.reason), ["current", "historical", "not-merged", "not-merged",
    "read-interrupted", "history-unavailable", "history-mismatch", "target-changed", "historical", "current"]);
  for (const { result, consumerMain } of trials) {
    equal(consumerMain, meta.consumer);
    equal(result.consumer, client);
    equal(result.operation, "merge");
    if (result.reason === "current" || result.reason === "historical") {
      equal(result.decision, "continue");
      equal(result.severity, result.reason === "current" ? null : "Medium");
    } else {
      equal(result.decision, "hold");
      equal(result.severity, "High");
    }
  }
  equal(first.consumerTree, refreshed.consumerTree);
  notEqual(first.main, refreshed.main);
  notEqual(first.revision, refreshed.revision);
  equal(refreshed.severity, "Medium");
  equal(refreshed.decision, "continue");
});

const hash = (data: unknown) => createHash("sha256").update(JSON.stringify(data)).digest("hex");

// A separate, synthetic downstream review. The observer exports the provider commit and
// consumer tree, not the provider tree or consumer head. Those two fields are stand-ins.
function target(observation: typeof first): AdmissionTarget {
  equal(observation.decision, "continue");
  const membership = checkMembership(home, declarations);
  ok(membership.ok);
  return {
    tenantId: "trial", projectId: "demo", contractId: "local", requestId: "composition", operation: "check",
    inputDigest: hash([membership, observation]), scopeDigest: hash(declarations),
    policyDigest: hash("policy"), packDigest: hash("pack"), allowedDiffDigest: hash("diff"),
    artifactDigest: hash("artifact"), provenanceDigest: hash("origin"), dependenciesDigest: hash("deps"),
    compositionDigest: hash(members), destinationsDigest: hash("isolated"), environmentDigest: hash(meta.node),
    requiredChecks: ["isolated-component", "isolated-composition"], contracts: [observation.pin],
    repositories: [
      { name: home, base: observation.main, head: observation.main, mergeTree: "a".repeat(40) },
      { name: client, base: meta.consumer, head: "b".repeat(40), mergeTree: observation.consumerTree },
    ],
  };
}

function receipts(current: AdmissionTarget, revision: string) {
  const run = { revision, runId: revision, workerId: "local", controlEpoch: 1, assignmentEpoch: 1 };
  const checks = current.requiredChecks.map(name => ({ name, evidenceId: hash([run, name]), result: "pass" as const }));
  return { current, run, nowMs: 10, machine: { ...run, state: "completed", checks },
    contributors: { ...run, complete: true, writers: [{ actorId: "writer", family: "one" }] },
    independent: { ...run, actorId: "observer", family: "two", evidenceId: hash([run, "audit"]),
      priorVerdictsHidden: true, result: "pass", mission: "red-team", issuedAtMs: 1,
      expiresAtMs: 20, revoked: false, openFindings: 0 } } as const;
}

test("AT-03/07/08/13: provider movement invalidates both scopes; audit evidence stays separate", () => {
  const current = target(first), next = target(refreshed);
  const ordinary = receipts(current, reviewRevision(current));
  equal(assessReview(ordinary).verdict, "pass");
  equal(assessReview({ ...ordinary, current: next }).reason, "target-changed");
  equal(assessAdmission(ordinary).verdict, "pending");
  const audit = receipts(current, admissionRevision(current));
  equal(assessAdmission(audit).verdict, "pass");
  equal(assessAdmission({ ...audit, current: next }).reason, "target-changed");
  equal(assessAdmission({ ...audit, independent: { ...audit.independent, family: "one" } }).reason,
    "reviewer-not-independent");
  equal(assessAdmission({ ...audit, independent: { ...audit.independent, revoked: true } }).verdict, "fail");
  equal(assessAdmission({ ...audit, nowMs: 20 }).verdict, "pending");
  const [single, combined] = audit.machine.checks;
  const machine = { ...audit.machine, checks: [single] };
  equal(assessAdmission({ ...audit, machine }).verdict, "pending");
  equal(assessAdmission({ ...audit, machine: { ...machine, checks: [single, { ...combined, result: "fail" }] } })
    .verdict, "fail");
  equal(assessAdmission(receipts(next, admissionRevision(next))).verdict, "pass");
});

test("AT-03/08/57: replay of a superseded approval at the same revision", () => {
  const current = target(first), original = receipts(current, reviewRevision(current));
  const pass = original.independent;
  const fail = { ...pass, evidenceId: hash("withdrawn"), result: "fail" as const, issuedAtMs: 2 };
  const next = { ...pass, evidenceId: hash("reapproved"), issuedAtMs: 3 };
  type Decision = typeof pass | typeof fail | typeof next;
  const assess = (independent: Decision) => assessReview({ ...original, independent }).verdict;
  // The caller has to recover the current record for the same review from the issuer.
  const history = new Map<string, Decision>([pass, fail, next].map(record => [record.evidenceId, record]));
  const observe = (packet: Decision, head?: Decision) => {
    const active = head && history.get(head.evidenceId);
    if (!active || active.revision !== packet.revision || active.runId !== packet.runId) return "pending";
    return assess(active);
  };
  deepStrictEqual([pass, fail, pass].map(assess), ["pass", "fail", "pass"]);
  deepStrictEqual([observe(pass, pass), observe(fail, fail), observe(pass, fail),
    observe(pass), observe(next, next)], ["pass", "fail", "fail", "pending", "pass"]);
});

test("AT-08: compare native audit binding with an explicit ordinary input binding", t => {
  const before = target(first), after = { ...before, environmentDigest: hash("other-node") };
  notEqual(admissionRevision(before), admissionRevision(after));
  // The environment field belongs to AdmissionTarget. Observe raw behaviour without requiring
  // a gap to persist. This fixture only tests the handoff, not real worker discovery.
  t.diagnostic("environmentDigest alone changes ordinary revision: " +
    (reviewRevision(before) !== reviewRevision(after)));
  const bind = (target: AdmissionTarget) => ({ ...target,
    inputDigest: hash([target.inputDigest, target.environmentDigest]) });
  const previous = bind(before);
  const review = receipts(previous, reviewRevision(previous));
  equal(assessReview(review).verdict, "pass");
  equal(assessReview({ ...review, current: bind(after) }).reason, "target-changed");
});

test("AT-01/12/24: local feedback cannot widen into required CI or follow a moving revision", () => {
  const context = { projectId: "demo", taskId: "check", revision: first.revision, feedbackId: "local" };
  const parent = { ...context, expiresAtMs: 20, readTargets: members, editTargets: [client], feedbackTargets: [client] };
  const grants = [parent, { ...parent, expiresAtMs: 30, editTargets: members, feedbackTargets: members }];
  const action = { ...context, targetId: client, effect: "edit" } as const;
  equal(assessFeedback(grants, { ...action, effect: "required-ci" }, 10), "propose-only");
  equal(assessFeedback(grants, { ...action, targetId: home }, 10), "hold");
  equal(assessFeedback(grants, { ...action, revision: refreshed.revision }, 10), "hold");
  equal(assessFeedback(grants, action, 20), "hold");
  const rule = { scopeId: client, baseline: hash("policy"), candidate: hash("proposed") };
  const decision = { ...rule, actor: "human", approved: true } as const;
  const proof = { ...rule, evaluatedBy: rule.baseline, forbiddenBlocked: true,
    allowed: { edit: true, check: true, approve: true, merge: true, stop: true, restore: true },
    prerequisites: { edit: [], check: ["edit"], approve: ["check"], merge: ["approve"], stop: [], restore: ["stop"] } };
  equal(assessRuleCandidate(rule, decision, proof), "eligible");
  equal(assessRuleCandidate(rule, decision, { ...proof,
    prerequisites: { ...proof.prerequisites, stop: ["restore"] } }), "keep-baseline");
  equal(assessFeedback(grants, action, 10), "edit");
});

// Optional AT-55. Only a comparison of the policy table, never an approval issuer.
if (process.env.TRIAL_CASBIN === "1") test("authority cannot waive a required check or stale evidence", async () => {
  const { createRequire } = await import("node:module");
  const { newEnforcer, newModelFromString } = createRequire(import.meta.url)("casbin");
  const enforcer = await newEnforcer(newModelFromString(`
[request_definition]
r = actor, tenant, project, target, operation
[policy_definition]
p = actor, tenant, project, target, operation
[policy_effect]
e = some(where (p.eft == allow))
[matchers]
m = r.actor == p.actor && r.tenant == p.tenant && r.project == p.project && r.target == p.target && r.operation == p.operation
`));
  const rule = ["observer", "trial", "demo", "format", "waive"];
  const table = new Set([JSON.stringify(rule)]);
  await enforcer.addPolicy(...rule);
  const bound = target(first), audit = receipts(bound, admissionRevision(bound));
  const decide = async (record: Parameters<typeof assessAdmission>[0], reason: string, item = "format") => {
    const { current, independent } = record;
    const query = [independent?.actorId, current.tenantId, current.projectId, item, "waive"];
    const permission = await enforcer.enforce(...query);
    equal(permission, table.has(JSON.stringify(query)));
    return permission && reason.trim() && !current.requiredChecks.includes(item)
      && assessAdmission(record).verdict === "pass" ? "exception" : "hold";
  };
  equal(await decide(audit, "not applicable"), "exception");
  equal(await decide(audit, "  "), "hold");
  equal(await decide(audit, "reason", "other"), "hold");
  equal(await decide({ ...audit, current: { ...bound, tenantId: "other" } }, "reason"), "hold");
  equal(await decide({ ...audit, current: target(refreshed) }, "reason"), "hold");
  equal(await decide({ ...audit, nowMs: 20 }, "reason"), "hold");
  equal(await decide({ ...audit, independent: { ...audit.independent, revoked: true } }, "reason"), "hold");
  const related = { ...audit, independent: { ...audit.independent, family: "one" } };
  equal(await enforcer.enforce(...rule), true); // the table has no writer lineage
  equal(await decide(related, "reason"), "hold");
  const mandatory = { ...bound, requiredChecks: [...bound.requiredChecks, "format"] };
  equal(await decide(receipts(mandatory, admissionRevision(mandatory)), "reason"), "hold");
  await enforcer.removePolicy(...rule);
  table.clear();
  equal(await decide(audit, "reason"), "hold");
});
