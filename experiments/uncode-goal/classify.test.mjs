import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {acceptance, classify} from "./classify.mjs";

const record = () => JSON.parse(readFileSync(new URL("./record.json", import.meta.url), "utf8"));
const state = (id, patch = {}, r = record()) => classify({...r.works.find(w => w.id === id), ...patch}, r).state;
const proof = {evidence: "E4"};

test("The five kinds of standstill are not confused with each other", () => {
  assert.deepEqual(record().works.map(w => state(w.id)),
    ["waiting", "human", "recovering", "unstarted", "unobserved", "unobserved"]);
});

test("Mixed facts resolve in one fixed order", () => {
  const r = record(), {question} = r.works[1].facts;
  const facts = {ready: {candidate: "実装D", ...proof}, started: proof};
  assert.equal(state("W1", {facts}), "running");
  facts.returned = proof;
  assert.equal(state("W1", {facts}), "returned");
  facts.waiting_on = {what: "依存先", ...proof};
  assert.equal(state("W1", {facts}), "waiting");
  facts.recovery = {by: "実装A", action: "再試行", ...proof};
  assert.equal(state("W1", {facts}), "recovering");
  assert.equal(state("W1", {facts: {...facts, question}}), "human");
  assert.equal(state("W1", {facts: {...facts, question: {open: false, ...proof}}}), "recovering");
});

test("Missing proof, field or observation is unobserved, never a calmer state", () => {
  const cases = [
    {facts: {started: proof, waiting_on: {what: "CI"}}},
    {facts: {started: proof, waiting_on: {what: "CI", evidence: "E99"}}},
    {facts: {started: proof, waiting_on: {what: "CI", evidence: "toString"}}},
    {facts: {started: proof, question: {text: "版がありません", ...proof}}},
    {facts: {ready: {...proof}}},
    {facts: {}},
    {observed_at: null},
    {observed_at: "2026-12-29T02:00:00Z"},
    {observed_at: "2026-12-29T04:00:00Z"},
  ];
  for (const patch of cases) assert.equal(state("W1", patch), "unobserved", JSON.stringify(patch));
});

test("An older goal version is neither a current state nor a current acceptance", () => {
  const r = record();
  assert.match(classify(r.works[4], r).reason, /版2の記録.*版3では未確認/);
  assert.equal(state("W5", {goal_version: 3}), "running");
  assert.deepEqual(r.conditions.map(c => acceptance(c, r).done), [true, true, false, false, false]);
  assert.match(acceptance(r.conditions[3], r).note, /版2の検収/);
  r.goal.version = 4;
  assert.ok(r.conditions.every(c => !acceptance(c, r).done));
  assert.ok(r.works.every(w => classify(w, r).state === "unobserved"));
});

test("Acceptance without resolvable proof stays open", () => {
  const r = record();
  delete r.evidence.E1;
  assert.equal(acceptance(r.conditions[0], r).done, false);
});

test("Missing or malformed goal versions never match each other", () => {
  for (const version of [undefined, null, "3", 0]) {
    const r = record();
    r.goal.version = r.works[0].goal_version = r.conditions[0].accepted.goal_version = version;
    assert.equal(classify(r.works[0], r).state, "unobserved", String(version));
    assert.equal(acceptance(r.conditions[0], r).done, false, String(version));
  }
});

test("Without a usable staleness limit an old observation is not current", () => {
  for (const limit of [undefined, null, NaN, Infinity, -1, "900"]) {
    const r = record();
    r.stale_after_seconds = limit;
    assert.equal(state("W1", {observed_at: "2000-01-01T00:00:00Z"}, r), "unobserved", String(limit));
  }
});

test("Broken facts or evidence make work unobserved instead of throwing", () => {
  for (const facts of [{started: null}, {started: "yes"}, null, {started: proof, question: {open: false}},
    {started: proof, question: {open: false, evidence: "E99"}}])
    assert.equal(state("W1", {facts}), "unobserved", JSON.stringify(facts));
  for (const evidence of [null, undefined]) {
    const r = {...record(), evidence};
    assert.equal(state("W1", {}, r), "unobserved");
    assert.equal(acceptance(r.conditions[0], r).done, false);
  }
  assert.equal(state("W1", {}, {...record(), goal: undefined}), "unobserved");
  const r = record();
  r.evidence.undefined = r.evidence.E4;
  assert.equal(state("W1", {facts: {started: {}}}, r), "unobserved");
});

test("Proof from the future or against an unreadable clock proves nothing", () => {
  const future = record();
  future.evidence.E1.observed_at = future.evidence.E4.observed_at = "2027-01-01T00:00:00Z";
  assert.equal(acceptance(future.conditions[0], future).done, false);
  assert.equal(state("W1", {}, future), "unobserved");
  for (const now of [undefined, "soon", "2026-12-29T03:00:00"]) {
    const r = {...record(), now};
    assert.equal(acceptance(r.conditions[0], r).done, false, String(now));
    assert.equal(state("W1", {}, r), "unobserved", String(now));
  }
});

test("A misspelled or unknown fact never falls through to a known state", () => {
  for (const name of ["waitting_on", "blocked", "constructor"]) {
    const result = classify({...record().works[0], facts: {started: proof, [name]: proof}}, record());
    assert.equal(result.state, "unobserved", name);
    assert.deepEqual(result.unrecognized, [name]);
  }
});
