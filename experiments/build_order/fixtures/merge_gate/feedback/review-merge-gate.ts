// 循環依存の比較に使う合成の門。実際の合流許可には使わない。
export { runPrMerge } from "./run-pr-merge.ts";

export type Request = { id: string; pr: number; head: string; revision: string; authorFamily: string };
export type Receipt = { id: string; pr: number; head: string; revision: string; reviewerFamily: string; verdict: string };
export type Facts = { pr: number; head: string; evaluatedHead: string; state: string; checksGreen: boolean; author: string | null };

export function evaluateMergeGate(facts: Facts, requests: Request[], receipts: Receipt[]): string[] {
  const reasons: string[] = [];
  if (facts.state !== "OPEN") reasons.push(`state:${facts.state}`);
  if (!facts.checksGreen) reasons.push("checks_not_green");
  if (facts.head !== facts.evaluatedHead) reasons.push("head_mismatch");
  if (!facts.author) reasons.push("author_unresolved");
  const current = requests.filter((r) => r.pr === facts.pr && r.head === facts.head);
  if (!current.length) return [...reasons, "no_request_for_current_head"];
  for (const request of current) {
    const found = receipts.filter((r) => r.id === request.id && r.pr === request.pr &&
      r.head === request.head && r.revision === request.revision);
    const verdicts = new Set(found.map((r) => r.verdict));
    if (!found.length) reasons.push("verdict_missing");
    else if (verdicts.size > 1) reasons.push("duplicate_receipt_conflict");
    else if (!verdicts.has("PASS")) reasons.push("not_passed");
    if (found.some((r) => r.reviewerFamily === request.authorFamily)) reasons.push("same_family_reviewer");
  }
  return reasons;
}
