import { equal } from "node:assert/strict";
import { createHash } from "node:crypto";
import { test } from "node:test";
import { checkContractUpdate, type ContractHistory } from "./contract.ts";
import { reviewRevision, type ReviewTarget } from "./review.ts";

const id = (digit: string) => digit.repeat(40);
const main = id("1"), older = id("2"), side = id("3");
const consumer = "example/web", owner = "example/api", path = "spec/data.bin";
const blob = (last: number) => {
  const bytes = Buffer.alloc(1024 * 1024 + 1);
  bytes[bytes.length - 1] = last;
  return { size: bytes.length, bytes };
};
const latest = blob(1), previous = blob(2), branch = blob(3);
function update(file = latest) {
  const pin = { owner, path, digest: createHash("sha256").update(file.bytes).digest("hex") };
  const current: ReviewTarget = {
    tenantId: "sample", projectId: "demo", contractId: "c", requestId: "r", operation: "check",
    inputDigest: "a".repeat(64), policyDigest: "b".repeat(64), packDigest: "c".repeat(64),
    allowedDiffDigest: "d".repeat(64), scopeDigest: "e".repeat(64), requiredChecks: ["contract"],
    repositories: [
      { name: owner, base: main, head: id("4"), mergeTree: id("5") },
      { name: consumer, base: id("6"), head: id("7"), mergeTree: id("8") },
    ],
    contracts: [pin],
  };
  return { current, revision: reviewRevision(current), consumer, consumerTree: id("8"), pin, main };
}

const history: ContractHistory = {
  owner, path, ref: "refs/heads/main", tip: main,
  read(sha) {
    if (sha === main) return { sha, parents: [older, side], file: latest };
    if (sha === older) return { sha, parents: [], file: previous };
    if (sha === side) return { sha, parents: [older], file: branch };
  },
};

test("AT-06: compare all bytes, stop at the first match and report its evidence", () => {
  const result = checkContractUpdate(update(), {
    ...history, read: sha => sha === main ? history.read(sha) : undefined,
  });
  equal(result.decision, "continue");
  equal(result.severity, null);
  equal(result.reason, "current");
  equal(result.matchedCommit, main);
  equal(result.byteLength, 1048577);
});

test("AT-06: a first-parent match stays Medium even on repeated checks", () => {
  const old = update(previous);
  for (let i = 0; i < 3; i++) {
    const result = checkContractUpdate(old, history);
    equal(result.decision, "continue");
    equal(result.severity, "Medium");
    equal(result.matchedCommit, older);
  }
});

test("AT-06: a second parent alone and a never-merged version hold only the consumer merge", () => {
  const seen = new Set<string>();
  for (const file of [branch, blob(4)]) {
    const result = checkContractUpdate(update(file), {
      ...history, read(sha) { seen.add(sha); return history.read(sha); },
    });
    equal(result.decision, "hold");
    equal(result.severity, "High");
    equal(result.reason, "not-merged");
    equal(result.consumer, consumer);
    equal(result.operation, "merge");
    equal(result.resume, "verify-first-parent-match");
  }
  equal(seen.has(side), false);
});

test("AT-06: a lost connection, incomplete ancestry and a partial file are distinct from no match", () => {
  const old = update(previous);
  for (const read of [
    () => { throw new Error("offline"); },
    (sha: string) => sha === main ? history.read(sha) : undefined,
    (sha: string) => ({ sha, parents: [main], file: latest }),
    () => history.read(older),
  ]) {
    const result = checkContractUpdate(old, { ...history, read });
    equal(result.reason, "history-unavailable");
    equal(result.severity, "High");
  }
  const partial = { ...latest, bytes: latest.bytes.subarray(0, -1) };
  // Even an exact digest match for the prefix cannot establish a complete read.
  const result = checkContractUpdate(update(partial), {
    ...history, read: sha => ({ sha, parents: [], file: partial }),
  });
  equal(result.decision, "hold");
  equal(result.reason, "read-interrupted");
  equal(result.resume, "read-complete-file");
});

test("AT-06: a confirmed absent path differs from an unreadable file", () => {
  const old = update(previous);
  const missing = { ...history, read: (sha: string) => sha === main
    ? { sha, parents: [older], file: null } : history.read(sha) };
  equal(checkContractUpdate(old, missing).severity, "Medium");
  equal(checkContractUpdate(update(), missing).reason, "not-merged");
  equal(checkContractUpdate(old, undefined).reason, "history-unavailable");
});

test("AT-06/08: refuse unrelated, malformed or stale evidence before reading bytes", () => {
  const request = update();
  let reads = 0;
  const observed = { ...history, read(sha: string) { reads++; return history.read(sha); } };
  for (const change of [
    { owner: consumer }, { path: "spec/Data.bin" }, { ref: "refs/heads/feature" }, { tip: older },
  ]) {
    equal(checkContractUpdate(request, { ...observed, ...change }).decision, "hold");
  }
  for (const change of [
    { consumer: "example/other" }, { pin: update(previous).pin }, { current: update(previous).current },
    { revision: "" }, { main: "HEAD" }, { pin: { ...request.pin, path: "../spec/data.bin" } },
  ]) {
    equal(checkContractUpdate({ ...request, ...change }, observed).decision, "hold");
  }
  equal(reads, 0);
});

test("AT-06: the reference belongs to the intended consumer's proposed tree", () => {
  const request = update();
  const other = { name: "example/other", base: id("a"), head: id("b"), mergeTree: id("c") };
  const current = { ...request.current, repositories: [...request.current.repositories, other] };
  const bound = { ...request, current, revision: reviewRevision(current) };
  equal(checkContractUpdate(bound, history).decision, "continue");
  for (const change of [
    { consumer: owner.toUpperCase(), consumerTree: id("5") },
    { consumer: other.name }, { consumerTree: other.mergeTree },
  ]) {
    equal(checkContractUpdate({ ...bound, ...change }, history).decision, "hold");
  }
});

test("ST-002: after the provider updates, require fresh history and a matching revision", () => {
  const before = update(branch);
  const next = id("9");
  const current = { ...before.current, repositories: before.current.repositories.map(
    repo => repo.name === owner ? { ...repo, base: next } : repo) };
  const after = { ...before, current, main: next };
  const fresh = { ...history, tip: next, read: (sha: string) => sha === next
    ? { sha, parents: [main], file: branch } : history.read(sha) };
  equal(checkContractUpdate(before, history).decision, "hold");
  equal(checkContractUpdate(after, fresh).reason, "target-changed");
  const retry = { ...after, revision: reviewRevision(current) };
  equal(checkContractUpdate(retry, history).decision, "hold");
  equal(checkContractUpdate(retry, fresh).reason, "current");
});
