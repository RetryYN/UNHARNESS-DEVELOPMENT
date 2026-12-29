// 判定と実行の相互参照を切る順の隔離比較。写しを一時フォルダで書き換え、外部へは接続しない。
//   node experiments/build_order/cycle_probe.mjs [比較する src]
// 省略時は fixtures/merge_gate の合成実装を使う。指定する src は同じ3ファイルと入口の契約を持ち、
// 内容を確認済みのものに限る。ここでは src のコードを実行する。
import assert from "node:assert/strict";
import { cpSync, existsSync, mkdtempSync, readdirSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { CLI, GATE, reaches, RUN, VARIANTS } from "./cycle_variants.mjs";

export const SAMPLE = fileURLToPath(new URL("fixtures/merge_gate/", import.meta.url));
const OLD = "a".repeat(40), NEW = "b".repeat(40);
const request = (head) => ({ id: "m", pr: 1, head, revision: "r1", authorFamily: "x" });
const receipt = (head, more) => ({ id: "m", pr: 1, head, revision: "r1", reviewerFamily: "y", verdict: "PASS", ...more });

// 名前: [入力, 結果, 理由の一部, 合流の呼出し回数]
export const CASES = {
  正常: [{}, "merge", "", 1],
  同系列の自己承認: [{ receipts: [receipt(OLD, { reviewerFamily: "x" })] }, "deny", "same_family_reviewer", 0],
  身元不明: [{ author: null }, "deny", "author_unresolved", 0],
  旧版の依頼と受領: [{ head: NEW, requests: [request(OLD)], receipts: [receipt(OLD)] }, "deny", "no_request_for_current_head", 0],
  旧版の受領の再送: [{ head: NEW, receipts: [receipt(OLD)] }, "deny", "verdict_missing", 0],
  観測間の版の差替え: [{ seen: NEW }, "deny", "head_mismatch", 0],
  食い違う受領の再送: [{ receipts: [receipt(OLD), receipt(OLD, { verdict: "HOLD" })] }, "deny", "duplicate_receipt_conflict", 0],
  合流後の再実行: [{ again: "MERGED" }, "deny", "state:MERGED", 1],
  // 門は反映前の再実行を止めない。合流先での版の照合が別に必要になる
  反映前の再実行: [{ again: "OPEN" }, "merge", "", 2],
};

function runCase(merge, { head = OLD, seen = head, requests = [request(head)], receipts = [receipt(head)], author = "a", again }) {
  let state = "OPEN", merges = 0;
  const ports = {
    facts: () => ({ pr: 1, head, evaluatedHead: seen, state, checksGreen: true, author }),
    merge: () => { merges += 1; },
  };
  let result = merge(ports, requests, receipts);
  if (again) { state = again; result = merge(ports, requests, receipts); }
  return [result.ok ? "merge" : "deny", result.reasons.join(","), merges];
}

/** 1案を一時フォルダの写しへ当て、相互参照の有無と全事例の結果を返す。元の src は変えない。 */
export async function probe(src, variant) {
  const dir = mkdtempSync(join(tmpdir(), "bo-src-"));
  try {
    cpSync(src, dir, { recursive: true });
    VARIANTS[variant](dir);
    const cycle = reaches(dir, RUN, GATE) && reaches(dir, GATE, RUN);
    let entry;
    try {
      entry = await import(pathToFileURL(join(dir, CLI)));
    } catch (error) {
      if (!(error instanceof SyntaxError)) throw error;
      return { variant, cycle, loads: false, cases: {} };
    }
    const cases = Object.fromEntries(Object.entries(CASES).map(([name, [input]]) => [name, runCase(entry.merge, input)]));
    return { variant, cycle, loads: true, cases };
  } finally { rmSync(dir, { recursive: true, force: true }); }
}

export function check(result) {
  assert.equal(result.cycle, ["現行", "CLIだけ先に切替"].includes(result.variant), "相互参照");
  assert.equal(result.loads, result.variant !== "再公開だけ先に外す", "読込み");
  for (const [name, [decision, reasons, merges]] of Object.entries(result.cases)) {
    const [, wanted, reason, count] = CASES[name];
    assert.deepEqual([decision, reasons.includes(reason), merges], [wanted, true, count], `${name}: ${reasons}`);
  }
}

/** 窓口から runPrMerge を読むファイル。再公開を外す前に切り替える利用先の候補になる。 */
export function facadeUsers(folder) {
  return readdirSync(folder, { recursive: true }).map((f) => join(folder, f)).filter((f) => f.endsWith(".ts") &&
    /import \{[^}]*\brunPrMerge\b[^}]*\} from "[^"]*review-merge-gate\.ts"/.test(readFileSync(f, "utf8")));
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const src = resolve(process.argv[2] ?? SAMPLE);
  if (![GATE, RUN, CLI].every((file) => existsSync(join(src, file)))) throw new Error("比較する3ファイルがありません");
  for (const variant of Object.keys(VARIANTS)) {
    const result = await probe(src, variant);
    check(result);
    console.log(JSON.stringify({ variant, cycle: result.cycle, loads: result.loads, cases: Object.keys(result.cases).length }));
  }
  console.log(JSON.stringify({ facade_users: facadeUsers(src).length }));
}
