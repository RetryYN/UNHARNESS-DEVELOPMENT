import test from "node:test";
import assert from "node:assert/strict";
import { gateCases, matrix, SAMPLE, selectReviewer } from "./governance_probe.mjs";

test("順位の比較を外して変わる組だけを示す", () => {
  const result = matrix(SAMPLE);
  assert.deepEqual(result.with, { same_family: 33, below_floor: 20, tier_below_author: 3, pass: 25 });
  assert.deepEqual(result.without, { same_family: 33, below_floor: 20, pass: 28 });
  assert.deepEqual(result.changed, ["x5->y4", "x5->y3", "x4->y3"]);
  // 下限だけで順位の低い査読を除ける表では、順位の比較を外しても変わらない
  const flat = { models: [{ family: "x", model: "a", rank: 1, floor: true }, { family: "y", model: "b", rank: 1, floor: true }] };
  assert.deepEqual(matrix(flat).changed, []);
});

test("順位は選定にも使われ、申告の欠落と食い違いを区別する", () => {
  assert.deepEqual(["x4", "x2", "x5"].map((m) => selectReviewer(SAMPLE, "x", m)),
    [{ model: "y4" }, { model: "y3" }, { reason: "no_ranked_reviewer" }]);
  assert.equal(selectReviewer(SAMPLE, "x", "y4").reason, "author_model_family_mismatch");
  assert.equal(selectReviewer(SAMPLE, "x").reason, "author_model_required");
});

test("公開実装は系列と版を拒否し、誤申告は別の証拠を必要とする", () => {
  assert.deepEqual(gateCases(), {
    independent: "pass:reviewed", same_family: "pending:reviewer-not-independent",
    changed_head: "pending:target-changed", missing_review: "pending:independent-evidence-missing",
    misdeclared_author: "pass:reviewed", correct_author: "pending:reviewer-not-independent",
    revoked_in_review: "pass:reviewed", revoked_in_admission: "fail", valid_in_admission: "pass",
  });
});

test("不完全な順位表を受け付けない", () => {
  for (const models of [[], [{ family: "x", model: "a", rank: "1", floor: true }], [SAMPLE.models[0], SAMPLE.models[0]]]) {
    assert.throws(() => matrix({ models }), /順位表が不正/);
  }
});
