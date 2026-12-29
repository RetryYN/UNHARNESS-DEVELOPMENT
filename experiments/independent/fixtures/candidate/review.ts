// 査読と停止に関する合成の候補。比較の入力であり、実際の割当てや許可には使わない。
import { appendFileSync } from "node:fs";

export type Work = { author: string; coauthors?: string[] };
export const FAMILIES = ["x", "y", "z"];

export const reviewers = ({ author, coauthors = [] }: Work) =>
  FAMILIES.filter((family) => family !== author && !coauthors.includes(family));

/** 実行画面の名前ではなく、記録に残ったモデルの接頭辞から系列を決める。 */
export function observedFamily(record: { editor: string; model?: string }) {
  return FAMILIES.find((family) => record.model?.startsWith(family + "-"));
}

type Request = { id: string; head: string };
type Receipt = { id: string; head: string; kind: "acknowledged" | "verdict" };
export function diagnose(requests: Request[], receipts: Receipt[], state: string) {
  const same = (a: Request, b: Request) => a.id === b.id && a.head === b.head;
  const found = receipts.some((r) => !requests.some((q) => same(q, r))) ? ["orphan_receipt"] : [];
  for (const request of requests) {
    const own = receipts.filter((r) => same(request, r));
    if (own.some((r) => r.kind === "verdict")) continue;
    found.push(state === "MERGED" ? "merged_without_verdict" : own.length ? "acknowledged" : "unanswered");
  }
  return found;
}

/** 開始の記録に失敗しても作業は妨げない。記録の欠落は呼出し側へ返す。 */
export function onStart(line: string, append: (line: string) => void = (text) => appendFileSync("session.log", text)) {
  try { append(line); } catch { return { code: 0, recorded: false }; }
  return { code: 0, recorded: true };
}

export const dangling = (events: { type: string }[]) => events.length > 0 && events.at(-1)!.type !== "session_end";
