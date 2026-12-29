/** Offline F-009/024/037 trial. Inputs come from the baseline and an independent
 * observer. A candidate still needs its own admission checks and live authority. */
import { createHash } from "node:crypto";
import { admissionRevision, type AdmissionTarget } from "../../unharness/admission.ts";

type Binding = {
  target: string;                 // admissionRevision of the original target
  route: string;                  // pinned worker, adapter build, model and skill set
  assignment: number;             // generation in this task
  expiresAtMs: number;
};
type Flow = readonly [purpose: string, destination: string, dataClass: string];
export type Delegation = Binding & {
  revoked: boolean;
  required: readonly string[];
  allowed: readonly string[];     // closed list of operations on scoped resources
  transfers: readonly Flow[];
  budget: { unit: string; total: number; used: number } | null;
};
export type Observation = Binding & {
  observedAtMs: number;
  verifiedComplete: boolean;      // effective end-to-end limits, including child calls
  enforcement: "native" | "supervisor";
  tools: readonly string[];
  transfers: readonly Flow[];
  cap?: { unit: string; window: string; amount: number };
};

const hold = (reason: string) => ({ state: "hold", reason } as const);
const count = (n: number) => Number.isSafeInteger(n) && n >= 0;
const name = (s: string) => typeof s === "string" && s.trim() === s && s.length > 0 &&
  !/[\x00-\x1f\x7f]/.test(s) && !/^(?:unknown|unavailable|null|undefined|不明)$/i.test(s);
const valid = (list: readonly string[]) => Array.isArray(list) && Array.from(list).every(name);
const flows = (list: readonly Flow[]) => Array.isArray(list) &&
  Array.from(list).every(row => valid(row) && row.length === 3);
const keys = (list: readonly Flow[]) => list.map(row => JSON.stringify(row)).sort();
const digest = (fields: unknown[]) => createHash("sha256").update(JSON.stringify(fields)).digest("hex");

export function compareRoute(base: AdmissionTarget, grant: Delegation, seen: Observation, nowMs: number) {
  let original: string;
  try { original = admissionRevision(base); } catch { return hold("invalid-target"); }
  if (!grant || !count(nowMs) || !count(grant.expiresAtMs) || nowMs >= grant.expiresAtMs ||
      grant.revoked !== false || original !== grant.target || !name(grant.route) || !count(grant.assignment))
    return hold("delegation-not-current");
  if (!seen || seen.target !== original || seen.route !== grant.route || seen.assignment !== grant.assignment ||
      !count(seen.observedAtMs) || !count(seen.expiresAtMs) ||
      seen.observedAtMs > nowMs || nowMs >= seen.expiresAtMs)
    return hold("observation-not-current");
  if (seen.verifiedComplete !== true || !["native", "supervisor"].includes(seen.enforcement))
    return hold("unverified-controls");

  if (!valid(grant.required) || !valid(grant.allowed) || !valid(seen.tools) ||
      !grant.required.every(tool => seen.tools.includes(tool)) ||
      !seen.tools.every(tool => grant.allowed.includes(tool))) return hold("operation-scope");

  if (!flows(grant.transfers) || !flows(seen.transfers)) return hold("unknown-transfers");
  const permitted = keys(grant.transfers), effective = keys(seen.transfers);
  if (!effective.every(flow => permitted.includes(flow))) return hold("transfer-scope");

  const { budget } = grant;
  let limits = null;
  if (budget !== null) {
    const cap = seen.cap;
    if (!budget || !name(budget.unit) || !count(budget.total) || !count(budget.used) ||
        !cap || cap.unit !== budget.unit || cap.window !== "remaining-task" ||
        !count(cap.amount) || cap.amount === 0 || cap.amount > budget.total - budget.used)
      return hold("remaining-budget");
    limits = [budget.unit, budget.total, budget.used, cap.window, cap.amount];
  }

  // Extend the existing fingerprints. Never replace the baseline's restrictions.
  const current = {
    ...base,
    compositionDigest: digest([base.compositionDigest, grant.route, seen.enforcement]),
    scopeDigest: digest([base.scopeDigest, grant.assignment, [...grant.required].sort(),
                         [...grant.allowed].sort(), [...seen.tools].sort(), limits]),
    destinationsDigest: digest([base.destinationsDigest, permitted, effective]),
  };
  return { state: "candidate", current, revision: admissionRevision(current) } as const;
}
