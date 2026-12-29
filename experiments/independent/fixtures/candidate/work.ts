// 通知、引継ぎ、失敗の連続、作業先の状態、待ち行列に関する合成の候補。
export type Notice = { id: string; operation: string; producer: string; kind: "status" | "action" };

/** 進捗は作業ごとに最新だけを残す。依頼は進捗にまとめない。 */
export function collapse(notices: Notice[]) {
  const latest = new Map<string, string>();
  for (const n of notices) if (n.kind === "status") latest.set(JSON.stringify([n.producer, n.operation]), n.id);
  return notices.filter((n) => n.kind === "action" || [...latest.values()].includes(n.id)).map((n) => n.id);
}

export const handoverId = (from: string, to: string, at: string, summary: string) =>
  JSON.stringify([from, to, at, summary]);

export type Attempt = { subject: string; ok: boolean };
export function streak(attempts: Attempt[], subject: string) {
  let count = 0;
  for (const a of attempts) if (a.subject === subject) count = a.ok ? 0 : count + 1;
  return count;
}

export type State = { revision: number; attempt: number; reasons: string[] };
type Event = { revision: number; attempt: number; terminal?: boolean; reasons?: string[] };
/** 終了の証拠が後から届いたときは、その不足だけを解消する。未保存の変更は残す。 */
export function reduce(state: State, event: Event): State {
  if (event.revision !== state.revision + 1) throw new Error("stale_revision");
  if (event.attempt !== state.attempt) throw new Error("attempt_mismatch");
  const reasons = [...new Set([...state.reasons, ...event.reasons ?? []])];
  return { ...event, reasons: event.terminal ? reasons.filter((r) => r !== "terminal_missing") : reasons };
}

type Queue = { waited: number; limit: number; holder: string | null; ahead: string[] };
/** 空いていれば期限ちょうどでも取得を試す。前に待つ相手が残れば期限で終える。 */
export const lockStep = ({ waited, limit, holder, ahead }: Queue) =>
  !holder && !ahead.length ? "attempt" : waited >= limit ? "give_up" : "wait";
