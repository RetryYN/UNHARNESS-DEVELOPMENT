/** F-003 / F-007 / F-010. Deterministic checks on records supplied by trusted adapters.
 * No I/O, history updates, authentication, approval issuance or merge operations. */
import { createHash } from "node:crypto";

type Repository = Readonly<{ name: string; base: string; head: string; mergeTree: string }>;
type Contract = Readonly<{ owner: string; path: string; digest: string }>;

export interface ReviewTarget {
  tenantId: string;
  projectId: string;
  contractId: string;
  requestId: string;
  operation: "check";
  inputDigest: string;
  policyDigest: string;
  packDigest: string;
  allowedDiffDigest: string;
  scopeDigest: string;
  repositories: readonly Repository[];
  contracts: readonly Contract[];
  requiredChecks: readonly string[];
}

const digest = /^[a-f0-9]{64}$/;
const gitId = /^[a-f0-9]{40}(?:[a-f0-9]{24})?$/;
const validId = (s: unknown): s is string =>
  typeof s === "string" && s.length > 0 && s === s.trim() && !/[\x00-\x1f\x7f]/.test(s);
const known = (s: unknown) => validId(s) && !/^(?:unknown|unavailable|n\/a|null|undefined|不明)$/i.test(s);
const validHash = (v: unknown, pattern = digest) =>
  typeof v === "string" && pattern.test(v) && !/^0+$/.test(v);

function requireInput(ok: unknown): asserts ok {
  if (!ok) throw new TypeError("invalid review target");
}

function sortedUnique<T>(values: readonly T[], key: (v: T) => string) {
  const byId = new Map<string, T>();
  for (const value of values) {
    const id = key(value);
    requireInput(!byId.has(id));
    byId.set(id, value);
  }
  return [...byId.keys()].sort().map(id => byId.get(id)!);
}

// Project explicitly: transport, timestamps and local checkout paths do not identify a review.
export function reviewRevision(target: ReviewTarget): string {
  const ids = [target.tenantId, target.projectId, target.contractId, target.requestId];
  const inputs = [target.inputDigest, target.policyDigest, target.packDigest,
                  target.allowedDiffDigest, target.scopeDigest];
  requireInput(target.operation === "check" && ids.every(known) && inputs.every(v => validHash(v)));
  requireInput(Array.isArray(target.repositories) && target.repositories.length > 0);
  requireInput(Array.isArray(target.contracts));
  requireInput(Array.isArray(target.requiredChecks) && target.requiredChecks.length > 0);

  const repos = sortedUnique<Repository>(target.repositories, r => {
    requireInput(validId(r.name) && /^[a-z0-9]+(?:-[a-z0-9]+)*\/(?!\.{1,2}$)[a-z0-9_.-]+$/i.test(r.name));
    requireInput([r.base, r.head, r.mergeTree].every(s => validHash(s, gitId) && s.length === r.head.length));
    return r.name.toLowerCase();
  }).map(r => [r.name.toLowerCase(), r.base, r.head, r.mergeTree]);

  const contracts = sortedUnique<Contract>(target.contracts, c => {
    requireInput(validId(c.owner) && repos.some(([name]) => name === c.owner.toLowerCase()));
    requireInput(validId(c.path) && !/[\\:]/.test(c.path) &&
      c.path.split("/").every(part => part && part !== "." && part !== ".."));
    requireInput(validHash(c.digest));
    return JSON.stringify([c.owner.toLowerCase(), c.path]);
  }).map(c => [c.owner.toLowerCase(), c.path, c.digest]);

  const checks = sortedUnique<string>(target.requiredChecks, check => {
    requireInput(known(check));
    return check;
  });
  const fields = [ids, target.operation, inputs, repos, contracts, checks];
  return "review/v1/" + createHash("sha256").update(JSON.stringify(fields)).digest("hex");
}

export function matchesCurrent(accepted: string, current: ReviewTarget): boolean {
  try {
    return reviewRevision(current) === accepted;
  } catch {
    return false;
  }
}

export type Run = Readonly<{
  revision: string;
  runId: string;
  workerId: string;
  controlEpoch: number;
  assignmentEpoch: number;
}>;
type Mark = "pass" | "fail";
type Receipt = Run & { evidenceId: string; result: Mark };
export type MachineReport = Run & {
  state: "completed" | "failed";
  // The adapter reports exactly the pinned mandatory checks here. Diagnostics stay separate.
  checks: readonly { name: string; result: Mark; evidenceId: string }[];
};
type Actor = { actorId: string; family: string };
export type IndependentReport = Receipt & Actor & { priorVerdictsHidden: boolean };
// The recorder must include all authors, editors and their delegated work, even after selection.
export type Contributors = Run & { complete: boolean; writers: readonly Actor[] };
export interface ReviewInput {
  run: Run;
  current: ReviewTarget;
  machine?: MachineReport;
  independent?: IndependentReport;
  contributors?: Contributors;
}

function sameRun(a: Run, b: Run) {
  return a.revision === b.revision && a.runId === b.runId && a.workerId === b.workerId &&
    a.controlEpoch === b.controlEpoch && a.assignmentEpoch === b.assignmentEpoch;
}
const validActor = (a: Actor) => a && known(a.actorId) && known(a.family);
const validMark = (value: unknown) => value === "pass" || value === "fail";
const pending = (reason: string) => ({ verdict: "pending", reason } as const);

// Call again with fresh records immediately before use. The result is not an access token.
export function assessReview(input: ReviewInput) {
  const { run, current, machine, independent: review, contributors } = input;
  if (!run || !known(run.runId) || !known(run.workerId) ||
      ![run.controlEpoch, run.assignmentEpoch].every(n => Number.isSafeInteger(n) && n >= 0))
    return pending("invalid-run");
  if (!matchesCurrent(run.revision, current)) return pending("target-changed");
  if (!machine || !sameRun(run, machine)) return pending("machine-not-current");
  if (machine.state !== "completed") return pending("execution-failed");

  const missing = new Set(current.requiredChecks);
  let defect = false;
  if (!Array.isArray(machine.checks)) return pending("missing-checks");
  for (const c of machine.checks) {
    if (!c || !missing.delete(c.name) || !known(c.evidenceId) || !validMark(c.result))
      return pending("invalid-check");
    if (c.result === "fail") defect = true;
  }
  if (missing.size) return pending("missing-checks");
  if (defect) return { verdict: "fail", reason: "defect" } as const;
  if (!review || !sameRun(run, review) || !validActor(review) ||
      !validMark(review.result) || !known(review.evidenceId) ||
      machine.checks.some(c => c.evidenceId === review.evidenceId))
    return pending("independent-evidence-missing");
  if (!contributors || !sameRun(run, contributors) || contributors.complete !== true ||
      !Array.isArray(contributors.writers) || !contributors.writers.length ||
      !Array.from(contributors.writers).every(validActor)) return pending("unknown-lineage");
  if (review.priorVerdictsHidden !== true || contributors.writers.some(w =>
      w.actorId.toLowerCase() === review.actorId.toLowerCase() ||
      w.family.toLowerCase() === review.family.toLowerCase()))
    return pending("reviewer-not-independent");
  return { verdict: review.result, reason: "reviewed" } as const;
}
