import { equal } from "node:assert/strict";
import { test } from "node:test";
import { assessFeedback, assessRuleCandidate } from "./autonomy.ts";

const context = { projectId: "app", taskId: "issue-1", revision: "r1", feedbackId: "note-1" };
const targets = ["title", "sidebar"];
const grant = { ...context, expiresAtMs: 100, readTargets: targets,
  editTargets: targets, feedbackTargets: ["title"] };
const edit = { ...context, targetId: "title", effect: "edit" } as const;

test("AT-24: a local correction allows wider observation within delegated reads only", () => {
  equal(assessFeedback([grant], edit, 1), "edit");
  const adjacent = { ...edit, targetId: "sidebar" };
  equal(assessFeedback([grant], { ...adjacent, effect: "inspect" }, 1), "inspect");
  equal(assessFeedback([grant], adjacent, 1), "hold");
  equal(assessFeedback([grant], { ...edit, targetId: "outside", effect: "inspect" }, 1), "hold");
  for (const effect of ["persistent-rule", "required-ci"] as const)
    equal(assessFeedback([grant], { ...edit, effect }, 1), "propose-only");
});

test("AT-12/24: a child cannot extend the parent's delegation or replay stale feedback", () => {
  const child = { ...grant, feedbackTargets: targets, expiresAtMs: 200 };
  equal(assessFeedback([grant, child], edit, 99), "edit");
  equal(assessFeedback([grant, child], edit, 100), "hold");
  equal(assessFeedback([grant, child], { ...edit, targetId: "sidebar" }, 1), "hold");
  equal(assessFeedback([grant, { ...child, editTargets: [] }], edit, 1), "hold");
  equal(assessFeedback([], edit, 1), "hold");
  for (const key of Object.keys(context))
    equal(assessFeedback([grant], { ...edit, [key]: "other" }, 1), "hold");
});

const target = { scopeId: "app/review", baseline: "v1", candidate: "v2" };
const decision = { ...target, actor: "human", approved: true } as const;
const allowed = { edit: true, check: true, approve: true, merge: true, stop: true, restore: true };
const prerequisites = { merge: ["check", "approve"], approve: ["check"], check: ["edit"],
  edit: [], stop: [], restore: ["stop"] };
const proof = { ...target, evaluatedBy: "v1", allowed, forbiddenBlocked: true, prerequisites };

test("AT-01: a rule requires a human decision and baseline evidence for this exact change", () => {
  equal(assessRuleCandidate(target, decision, proof), "eligible");
  equal(assessRuleCandidate(target, undefined, proof), "keep-baseline");
  equal(assessRuleCandidate(target, decision), "keep-baseline");
  equal(assessRuleCandidate(target, { ...decision, actor: "agent" }, proof), "keep-baseline");
  equal(assessRuleCandidate(target, { ...decision, approved: false }, proof), "keep-baseline");
  for (const key of Object.keys(target)) {
    equal(assessRuleCandidate(target, { ...decision, [key]: "other" }, proof), "keep-baseline");
    equal(assessRuleCandidate(target, decision, { ...proof, [key]: "other" }), "keep-baseline");
  }
});

test("AT-01/02: reject self-locking or permissive candidates without blocking current work", () => {
  for (const change of [{ allowed: {} }, { evaluatedBy: "v2" }, { forbiddenBlocked: false },
    ...Object.keys(allowed).map(key => ({ allowed: { ...allowed, [key]: false } }))])
    equal(assessRuleCandidate(target, decision, { ...proof, ...change }), "keep-baseline");
  equal(assessFeedback([grant], edit, 1), "edit");
});

test("AT-01: detect combined prerequisites that individually look permissible", () => {
  const patches: Record<string, string[]>[] = [
    { edit: ["edit"] }, { edit: ["check"] }, { check: ["unobserved"] },
    { edit: ["new-rule"], "new-rule": ["merge"] }, { stop: ["restore"] },
  ];
  for (const patch of patches) {
    const observations = { ...proof, prerequisites: { ...prerequisites, ...patch } };
    equal(assessRuleCandidate(target, decision, observations), "keep-baseline");
  }
  equal(assessRuleCandidate(target, decision, { ...proof, prerequisites: {} }), "keep-baseline");
});

test("AT-24: an explicit wider request can apply within delegated scope", () => {
  const wider = { ...grant, feedbackTargets: targets, feedbackId: "note-2" };
  const change = { ...edit, targetId: "sidebar", feedbackId: wider.feedbackId };
  equal(assessFeedback([wider], change, 1), "edit");
  equal(assessFeedback([grant], change, 1), "hold");
  equal(assessFeedback([wider], { ...change, targetId: "unrelated" }, 1), "hold");
});
