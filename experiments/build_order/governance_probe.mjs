// 査読の独立性と順位比較の隔離試験。合成の順位表と記録だけを使い、合流や外部通信はしない。
//   node experiments/build_order/governance_probe.mjs [順位表.json]
// 順位表は {"unranked":["系列"],"models":[{"family":"","model":"","rank":1,"floor":true}]}。
// floor はその査読担当が下限を満たすか。順位は大きいほど上位。
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { assessAdmission, admissionRevision } from "../../unharness/admission.ts";
import { assessReview, reviewRevision } from "../../unharness/review.ts";

const row = (family, ranks, low) => ranks.map((rank) => ({ family, model: `${family}${rank}`, rank, floor: !low.includes(rank) }));
export const SAMPLE = { unranked: ["z"], models: [...row("x", [5, 4, 3, 2], [3, 2]), ...row("y", [4, 3, 2, 1], [2, 1]), ...row("z", [0], [])] };

export function readTable(table) {
  const { unranked = [], models } = table;
  if (!Array.isArray(unranked) || !Array.isArray(models) || !models.length ||
      models.some((m) => !m.family || !m.model || !Number.isFinite(m.rank) || typeof m.floor !== "boolean") ||
      new Set(models.map((m) => m.model)).size !== models.length) throw new Error("順位表が不正です");
  return { unranked, models };
}

export function denial(table, author, reviewer, compare = true) {
  if (author.family === reviewer.family) return "same_family";
  if (!reviewer.floor) return "below_floor";
  const ranked = compare && ![author.family, reviewer.family].some((f) => table.unranked.includes(f));
  return ranked && reviewer.rank < author.rank ? "tier_below_author" : null;
}

/** 全組合せで、順位の比較を外したときに判定が変わる組を示す。 */
export function matrix(input) {
  const table = readTable(input), count = { with: {}, without: {} }, changed = [];
  for (const author of table.models) for (const reviewer of table.models) {
    const [a, b] = [denial(table, author, reviewer), denial(table, author, reviewer, false)];
    for (const [key, value] of [["with", a ?? "pass"], ["without", b ?? "pass"]]) count[key][value] = (count[key][value] ?? 0) + 1;
    if (a !== b) changed.push(`${author.model}->${reviewer.model}`);
  }
  return { ...count, changed };
}

/** 作成者以上で最も低い順位の別系列を選ぶ。申告が無い、または系列と食い違うなら選ばない。 */
export function selectReviewer(input, family, model) {
  const table = readTable(input);
  if (!model) return { reason: "author_model_required" };
  const author = table.models.find((m) => m.model === model);
  if (author?.family !== family) return { reason: "author_model_family_mismatch" };
  const candidates = table.models.filter((m) => !denial(table, author, m)).sort((a, b) => a.rank - b.rank);
  const ranked = candidates.filter((m) => !table.unranked.includes(m.family));
  return ranked.length ? { model: ranked[0].model } : { reason: "no_ranked_reviewer" };
}

const hash = (c) => c.repeat(64), commit = (c) => c.repeat(40);
const target = (head) => ({
  tenantId: "trial", projectId: "demo", contractId: "local", requestId: "job", operation: "check",
  inputDigest: hash("1"), policyDigest: hash("2"), packDigest: hash("3"), allowedDiffDigest: hash("4"), scopeDigest: hash("5"),
  artifactDigest: hash("6"), provenanceDigest: hash("7"), dependenciesDigest: hash("8"), compositionDigest: hash("9"),
  destinationsDigest: hash("a"), environmentDigest: hash("b"), contracts: [], requiredChecks: ["isolated-component", "isolated-composition"],
  repositories: [{ name: "example/demo", base: commit("c"), head, mergeTree: commit("d") }],
});

/** 公開実装の判定へ、系列・版・誤申告・取消しの合成記録を渡す。 */
export function gateCases() {
  const current = target(commit("a")), next = target(commit("b"));
  const packet = (revision, { writer = "x", reviewer = "y", ...more } = {}) => {
    const run = { revision, runId: "run", workerId: "worker", controlEpoch: 1, assignmentEpoch: 1 };
    return { current, run, nowMs: 10,
      machine: { ...run, state: "completed", checks: current.requiredChecks.map((name) => ({ name, result: "pass", evidenceId: "machine-" + name })) },
      contributors: { ...run, complete: true, writers: [{ actorId: "maker", family: writer }] },
      independent: { ...run, actorId: "reader", family: reviewer, evidenceId: "review", priorVerdictsHidden: true,
        result: "pass", mission: "red-team", issuedAtMs: 1, expiresAtMs: 20, revoked: false, openFindings: 0, ...more } };
  };
  const review = (more) => packet(reviewRevision(current), more), admit = (more) => packet(admissionRevision(current), more);
  const brief = ({ verdict, reason }) => `${verdict}:${reason}`;
  return {
    independent: brief(assessReview(review())),
    same_family: brief(assessReview(review({ reviewer: "x" }))),
    changed_head: brief(assessReview({ ...review(), current: next })),
    missing_review: brief(assessReview({ ...review(), independent: undefined })),
    // y が書いた版を x と申告すると y の査読が独立に見える。申告の真偽は記録側で確かめる
    misdeclared_author: brief(assessReview(review({ writer: "x", reviewer: "y" }))),
    correct_author: brief(assessReview(review({ writer: "y", reviewer: "y" }))),
    // 通常の判定は取消しの欄を見ない。監査の判定は取消しを不合格にする
    revoked_in_review: brief(assessReview(review({ revoked: true }))),
    revoked_in_admission: assessAdmission(admit({ revoked: true })).verdict,
    valid_in_admission: assessAdmission(admit()).verdict,
  };
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  const table = process.argv[2] ? JSON.parse(readFileSync(process.argv[2], "utf8")) : SAMPLE;
  const gates = gateCases();
  assert.equal(gates.independent, "pass:reviewed");
  console.log(JSON.stringify({ matrix: matrix(table), gates }, null, 2));
}
