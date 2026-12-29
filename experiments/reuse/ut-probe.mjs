// 公開設計の機能と試験の対応を使い、作業管理の候補規則を合成の反例で比べる。
//   node experiments/reuse/ut-probe.mjs [規則.mjs]
// 省略時は probe_rules.mjs。指定した規則は実行されるので、同じ関数を公開する確認済みのものに限る。
// 索引はメモリ内に作り、依頼、変更、承認、配備は行わない。
import { strict as assert } from "node:assert";
import { readdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { pathToFileURL } from "node:url";

const folder = new URL("../../docs/design/features/", import.meta.url);
export const features = readdirSync(folder).filter((name) => name.endsWith(".json")).sort()
  .map((name) => JSON.parse(readFileSync(new URL(name, folder), "utf8")));

function index(rows) {
  const db = new DatabaseSync(":memory:");
  db.exec("CREATE TABLE defs(id TEXT PRIMARY KEY); CREATE TABLE relations(source,target,kind,active DEFAULT 1);");
  const define = db.prepare("INSERT INTO defs VALUES(?)"), link = db.prepare("INSERT INTO relations(source,target,kind) VALUES(?,?,?)");
  for (const f of rows) {
    define.run(f.id);
    for (const parent of f.depends_on) link.run(f.id, parent, "requires");
    for (const at of f.cases) { define.run(at.id); link.run(f.id, at.id, "tests"); }
  }
  return db;
}

/** 索引を介さず、正本の機能定義から必要な項目を求める。 */
function required(id) {
  const root = features.find((f) => f.id === id);
  const walk = (next) => {
    const seen = new Set(), queue = [id];
    while (queue.length) for (const key of next(queue.pop())) if (!seen.has(key)) { seen.add(key); queue.push(key); }
    seen.delete(id);
    return [...seen];
  };
  return [...walk((key) => features.find((f) => f.id === key)?.depends_on ?? []),
    ...walk((key) => features.filter((f) => f.depends_on.includes(key)).map((f) => f.id)), ...root.cases.map((c) => c.id)].sort();
}

const PROBES = {
  影響(rules) {
    assert.equal(rules.traceImpact(index([]), features[0].id).ok, false);
    const db = index(features);
    assert.equal(rules.traceImpact(db, "F-99999").ok, false);
    for (const f of features) assert.deepEqual([...rules.affected(rules.traceImpact(db, f.id))].sort(), required(f.id), f.id);
    db.close();
    return { features: features.length, direct_cases: features.reduce((n, f) => n + f.cases.length, 0) };
  },
  変更の締め(rules) {
    const f = features.find((row) => row.cases.length > 1), expected = required(f.id), omitted = f.cases[1].id;
    const done = expected.map((id) => ({ id, state: "done", revision: "v2" }));
    const close = (items, ids = expected) => rules.closure({ expected: ids, items, revision: "v2", author: "a" }).ok;
    const replace = (more) => done.map((i) => i.id === omitted ? { ...i, ...more } : i);
    const waiver = { state: "waived", reason: "fixture", approver: "b" };
    assert.equal(close(done), true);
    assert.equal(close([], []), false);
    assert.equal(close(replace(waiver)), true);
    for (const more of [{ state: "pending" }, { revision: "v1" }, { ...waiver, reason: "" }, { ...waiver, approver: "a" },
      { ...waiver, approver: undefined }, { ...waiver, revision: "v1" }]) assert.equal(close(replace(more)), false, JSON.stringify(more));
    // 欠けた索引どうしは一致して見える。正本との比較で漏れを見つける
    const db = index(features);
    db.prepare("UPDATE relations SET active=0 WHERE target=?").run(omitted);
    const stale = rules.affected(rules.traceImpact(db, f.id)), items = done.filter((i) => stale.includes(i.id));
    db.close();
    assert.deepEqual([close(items, stale), close(items)], [true, false]);
    return { incomplete_index_matches_itself: true, source_comparison_detects_gap: true };
  },
  次の作業(rules) {
    const tasks = [[1, 0], [2, 1], [3, 1]].map(([id, priority]) => ({ id, priority, dependencies: "met", start: "free" }));
    const order = [], pick = () => { order.push(rules.selectNext(tasks).selected); return rules.selectNext(tasks); };
    pick();
    tasks[0].dependencies = "unknown";
    assert.deepEqual(rules.selectNext([...tasks].reverse()), pick());
    assert.equal(rules.selectNext(tasks).excluded[0].reason, "dependency_unresolved");
    tasks[1].start = "claimed"; pick();
    tasks[2].start = "unknown"; pick();
    assert.deepEqual(order, [1, 2, 3, null]);
    return { order };
  },
  停滞(rules) {
    const pr = { head: "v2", readyAt: 1, checksAt: 50 }, request = { id: "m", head: "v2", at: 5 }, receipt = { id: "m", head: "v2", at: 20 };
    const stall = (requests, receipts = [], more = {}) => {
      const found = rules.findStall({ ...pr, ...more }, requests, receipts, 120);
      return [found.kind, found.waited];
    };
    assert.deepEqual(stall([]), ["no_request", 119]);
    assert.deepEqual(stall([{ ...request, head: "v1" }]), ["other_head", 119]);
    assert.deepEqual(stall([request]), ["unanswered", 115]);
    assert.deepEqual(stall([request], [{ ...receipt, head: "v1" }]), ["unanswered", 115]);
    assert.deepEqual(stall([request], [receipt]), ["waiting_to_merge", 70]);
    assert.deepEqual(stall([request], [receipt], { checksAt: 10 }), ["waiting_to_merge", 100]);
    assert.deepEqual(stall([request], [receipt], { checksAt: null }), ["checks_unknown", null]);
    return { unknown_time_is_not_estimated: true };
  },
  async 途中失敗(rules) {
    const attempt = async (step, more = {}) => {
      let tree = "A";
      const host = { capture: () => tree, publish: (next) => { tree = next; }, launch: () => {}, restore: (saved) => { tree = saved; }, ...more };
      return [(await rules.replaceTree(host, "B", step)).state, tree];
    };
    const fail = () => { throw new Error("interrupted"); };
    assert.deepEqual(await attempt(), ["installed", "B"]);
    assert.deepEqual(await attempt(fail), ["restored", "A"]);
    assert.deepEqual(await attempt(undefined, { launch: fail }), ["restored", "A"]);
    assert.deepEqual(await attempt(fail, { restore: fail }), ["reconcile", "B"]);
    return { failed_restore_needs_reconciliation: true };
  },
};

export async function probe(rules) {
  const result = [];
  for (const [name, check] of Object.entries(PROBES)) {
    try { result.push({ name, ok: true, observed: await check(rules) }); }
    catch (error) { result.push({ name, ok: false, reason: error.message.split("\n")[0] }); }
  }
  return result;
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const rules = process.argv[2] ? pathToFileURL(resolve(process.argv[2])).href : "./probe_rules.mjs";
  const result = await probe(await import(rules));
  console.log(JSON.stringify(result, null, 2));
  process.exitCode = Number(result.some((r) => !r.ok));
}
