// 門の判定と、差し替え可能な合流の呼出しをつなぐ合成の実行側。
import { evaluateMergeGate } from "./review-merge-gate.ts";
import type { Facts, Receipt, Request } from "./review-merge-gate.ts";

export type Ports = { facts: () => Facts; merge: (pr: number, head: string) => void };

export function runPrMerge(ports: Ports, requests: Request[], receipts: Receipt[]) {
  const facts = ports.facts();
  const reasons = evaluateMergeGate(facts, requests, receipts);
  if (!reasons.length) ports.merge(facts.pr, facts.head);
  return { ok: !reasons.length, reasons };
}
