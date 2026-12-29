/** Pre-integration policy over records verified outside the candidate.
 * A pass is evidence for the admission decision, never an execution or deployment grant.
 */
import { createHash } from "node:crypto";
import { assessReview, reviewRevision, type IndependentReport, type ReviewInput, type ReviewTarget } from "./review.ts";

export type AdmissionTarget = ReviewTarget & {
  artifactDigest: string;
  provenanceDigest: string;
  dependenciesDigest: string; // Full resolved graph, including transitive dependencies.
  compositionDigest: string;
  destinationsDigest: string;
  environmentDigest: string;
};

export type AdmissionInput = ReviewInput & {
  current: AdmissionTarget;
  nowMs: number;
  // A trusted adapter supplies the auditor's mandate and current status for this evidence ID.
  independent?: IndependentReport & Partial<{
    mission: "red-team";
    issuedAtMs: number;
    expiresAtMs: number;
    revoked: boolean;
    openFindings: number;
  }>;
};

function pinned(target: AdmissionTarget): ReviewTarget {
  const parts = [target.artifactDigest, target.provenanceDigest, target.dependenciesDigest,
    target.compositionDigest, target.destinationsDigest, target.environmentDigest];
  if (!parts.every(d => typeof d === "string" && /^[a-f0-9]{64}$/.test(d) && !/^0+$/.test(d)) ||
      !target.requiredChecks.includes("isolated-component") ||
      !target.requiredChecks.includes("isolated-composition")) throw new TypeError("invalid admission target");
  const fields = ["component-admission/v1", reviewRevision(target), ...parts];
  return { ...target, inputDigest: createHash("sha256").update(JSON.stringify(fields)).digest("hex") };
}

export function admissionRevision(target: AdmissionTarget) {
  return reviewRevision(pinned(target));
}

const pending = (reason: string) => ({ verdict: "pending", reason } as const);
const count = (n: unknown): n is number => typeof n === "number" && Number.isSafeInteger(n) && n >= 0;

export function assessAdmission(input: AdmissionInput) {
  let current: ReviewTarget;
  try {
    current = pinned(input.current);
  } catch {
    return pending("invalid-admission-target");
  }
  const review = assessReview({ ...input, current });
  if (review.verdict === "pending" || review.reason === "defect") return review;
  const audit = input.independent;
  if (audit?.mission !== "red-team") return pending("red-team-audit-required");
  if (audit.revoked === true) return { verdict: "fail", reason: "audit-revoked" } as const;
  if (audit.revoked !== false || !count(audit.openFindings) || !count(input.nowMs) ||
      !count(audit.issuedAtMs) || !count(audit.expiresAtMs) ||
      audit.issuedAtMs > input.nowMs || input.nowMs >= audit.expiresAtMs)
    return pending("audit-not-current");
  if (audit.openFindings > 0) return { verdict: "fail", reason: "open-findings" } as const;
  const checks = input.machine?.checks;
  const single = checks?.find(c => c.name === "isolated-component");
  const combined = checks?.find(c => c.name === "isolated-composition");
  if (!single || !combined || single.evidenceId === combined.evidenceId)
    return pending("missing-distinct-evidence");
  return review;
}
