import { equal, throws } from "node:assert/strict";
import { test } from "node:test";
import { admissionRevision, assessAdmission, type AdmissionTarget } from "./admission.ts";
import { reviewRevision } from "./review.ts";

const current: AdmissionTarget = {
  tenantId: "example", projectId: "p", contractId: "c", requestId: "q", operation: "check",
  inputDigest: "1".repeat(64), policyDigest: "2".repeat(64), packDigest: "3".repeat(64),
  allowedDiffDigest: "4".repeat(64), scopeDigest: "5".repeat(64),
  artifactDigest: "6".repeat(64), provenanceDigest: "7".repeat(64), dependenciesDigest: "8".repeat(64),
  compositionDigest: "9".repeat(64), destinationsDigest: "a".repeat(64), environmentDigest: "b".repeat(64),
  repositories: [{ name: "example/app", base: "c".repeat(40), head: "d".repeat(40), mergeTree: "e".repeat(40) }],
  contracts: [], requiredChecks: ["isolated-component", "isolated-composition"],
};
const run = { revision: admissionRevision(current), runId: "run", workerId: "test", controlEpoch: 1, assignmentEpoch: 1 };
const single = { name: "isolated-component", evidenceId: "single", result: "pass" } as const;
const combined = { name: "isolated-composition", evidenceId: "combined", result: "pass" } as const;
const machine = { ...run, state: "completed", checks: [single, combined] } as const;
const contributors = { ...run, complete: true, writers: [{ actorId: "author", family: "alpha" }] };
const reviewer = { ...run, actorId: "reader", family: "beta", evidenceId: "independent",
  priorVerdictsHidden: true, result: "pass" } as const;
const mandate = { mission: "red-team", issuedAtMs: 100, expiresAtMs: 200 } as const;
const independent = { ...reviewer, ...mandate, revoked: false, openFindings: 0 };
const ok = { current, run, machine, contributors, independent, nowMs: 150 };

test("admission requires current independent red-team evidence, even with all checks passing", () => {
  equal(assessAdmission(ok).verdict, "pass");
  equal(assessAdmission({ current, run, machine, contributors, nowMs: 150 }).verdict, "pending");
  equal(assessAdmission({ ...ok, independent: reviewer }).verdict, "pending");
  for (const change of [{ actorId: "author" }, { family: "alpha" }, { priorVerdictsHidden: false },
    { runId: "old" }, { revision: reviewRevision(current) }]) {
    equal(assessAdmission({ ...ok, independent: { ...independent, ...change } }).verdict, "pending");
  }
  equal(assessAdmission({ ...ok, independent: { ...independent, result: "fail" } }).verdict, "fail");
});

test("individual success cannot substitute for an isolated composition check", () => {
  equal(assessAdmission({ ...ok, machine: { ...machine, checks: [single, { ...combined, result: "fail" }] } }).verdict, "fail");
  for (const checks of [[single], [combined], [single, { ...combined, evidenceId: single.evidenceId }]]) {
    equal(assessAdmission({ ...ok, machine: { ...machine, checks } }).verdict, "pending");
  }
  for (const requiredChecks of [[single.name], [combined.name]]) {
    throws(() => admissionRevision({ ...current, requiredChecks }), TypeError);
  }
});

test("admission expires on any change to candidate, context, permissions or policy", () => {
  for (const key of ["artifactDigest", "provenanceDigest", "dependenciesDigest", "compositionDigest",
    "destinationsDigest", "environmentDigest", "scopeDigest", "policyDigest", "inputDigest"]) {
    for (const value of ["f".repeat(64), "", "0".repeat(64)]) {
      equal(assessAdmission({ ...ok, current: { ...current, [key]: value } }).verdict, "pending", key);
    }
  }
});

test("a changed destination requires a new audit even after the new machine checks pass", () => {
  const next = { ...current, destinationsDigest: "f".repeat(64) };
  const nextRun = { ...run, revision: admissionRevision(next), runId: "next-run" };
  const updated = { ...ok, current: next, run: nextRun, contributors: { ...contributors, ...nextRun },
    machine: { ...machine, ...nextRun, checks: [
      { ...single, evidenceId: "next-single" }, { ...combined, evidenceId: "next-combined" },
    ] } };
  equal(assessAdmission(updated).verdict, "pending");
  const renewed = { ...updated, independent: { ...independent, ...nextRun, evidenceId: "next-audit" } };
  equal(assessAdmission({ ...renewed, machine }).verdict, "pending");
  equal(assessAdmission(renewed).verdict, "pass");
});

test("admission rechecks validity, revocation and unresolved findings at use time", () => {
  equal(assessAdmission({ ...ok, nowMs: 100 }).verdict, "pass");
  for (const nowMs of [99, 200, 201, NaN]) equal(assessAdmission({ ...ok, nowMs }).verdict, "pending");
  for (const status of [{ revoked: true }, { openFindings: 1 }]) {
    equal(assessAdmission({ ...ok, independent: { ...independent, ...status } }).verdict, "fail");
  }
  for (const status of [{ revoked: false }, { openFindings: 0 }, { revoked: false, openFindings: -1 }]) {
    equal(assessAdmission({ ...ok, independent: { ...reviewer, ...mandate, ...status } }).verdict, "pending");
  }
});
