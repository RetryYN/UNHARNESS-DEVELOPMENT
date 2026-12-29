// 影響調査、変更の締め、次の作業、停滞、途中失敗からの復旧に関する合成の候補。外部の操作は行わない。

/** 索引から、上流・下流・直接の試験を取り出す。空の索引や不明な起点を影響なしにしない。 */
export function traceImpact(db, id) {
  if (!db.prepare("SELECT 1 FROM defs LIMIT 1").get()) return { ok: false, reason: "empty_index" };
  if (!db.prepare("SELECT 1 FROM defs WHERE id=?").get(id)) return { ok: false, reason: "unknown_root" };
  const walk = (from, to) => db.prepare(`WITH RECURSIVE reached(id) AS (
      SELECT ${to} FROM relations WHERE ${from}=? AND kind='requires' AND active=1
      UNION SELECT r.${to} FROM relations r JOIN reached ON r.${from}=reached.id WHERE r.kind='requires' AND r.active=1)
    SELECT id FROM reached WHERE id<>? ORDER BY id`).all(id, id).map((r) => r.id);
  const tests = db.prepare("SELECT target FROM relations WHERE source=? AND kind='tests' AND active=1 ORDER BY target")
    .all(id).map((r) => r.target);
  return { ok: true, upstream: walk("source", "target"), downstream: walk("target", "source"), tests };
}

export const affected = (view) => [...view.upstream, ...view.downstream, ...view.tests];

/** expected は索引とは別に正本から作る。例外は同じ版で、作成者以外が理由を付けた項目だけに使う。 */
export function closure({ expected, items, revision, author }) {
  const open = [];
  for (const id of expected) {
    const item = items.find((i) => i.id === id);
    if (!item) open.push(`${id}:missing`);
    else if (item.state === "waived") {
      if (!item.reason || !item.approver || item.approver === author || item.revision !== revision) open.push(`${id}:invalid_waiver`);
    } else if (item.state !== "done" || item.revision !== revision) open.push(`${id}:open`);
  }
  return { ok: expected.length > 0 && !open.length, open };
}

/** 依存と開始状態が確認できた作業だけから、優先度と番号で一つ選ぶ。 */
export function selectNext(tasks) {
  const excluded = [], ready = [];
  for (const t of tasks) {
    const reason = t.dependencies !== "met" ? "dependency_unresolved" : t.start !== "free" ? `start_${t.start}` : null;
    if (reason) excluded.push({ id: t.id, reason });
    else ready.push(t);
  }
  ready.sort((a, b) => a.priority - b.priority || a.id - b.id);
  return { selected: ready[0]?.id ?? null, excluded: excluded.sort((a, b) => a.id - b.id) };
}

/** 現在の版に結び付いた記録だけで停滞を分ける。検査の完了時刻が無ければ経過時間を作らない。 */
export function findStall({ head, readyAt, checksAt }, requests, receipts, now) {
  if (!requests.length) return { kind: "no_request", waited: now - readyAt };
  const request = requests.find((r) => r.head === head);
  if (!request) return { kind: "other_head", waited: now - readyAt };
  const receipt = receipts.find((r) => r.id === request.id && r.head === head);
  if (!receipt) return { kind: "unanswered", waited: now - request.at };
  if (checksAt === null) return { kind: "checks_unknown", waited: null };
  return { kind: "waiting_to_merge", waited: now - Math.max(receipt.at, checksAt) };
}

/** 置換の途中で失敗したら控えへ戻す。戻せない場合は成功にも未変更にもせず、確認待ちとして返す。 */
export async function replaceTree(host, next, step = () => {}) {
  const saved = await host.capture();
  try {
    await host.publish(next);
    step("published");
    await host.launch(next);
    return { state: "installed" };
  } catch (error) {
    try {
      await host.restore(saved);
      return { state: "restored", reason: error.message };
    } catch {
      return { state: "reconcile", reason: error.message };
    }
  }
}
