// CI で確かめる分。実物の実装は読まない。
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

// 合成の順位表。順位は大きいほど上位。下限未満は x の下位2つと y の下位2つ。z は順位を比べない。
const RANK = { x: { x5: 5, x4: 4, x3: 3, x2: 2 }, y: { y4: 4, y3: 3, y2: 2, y1: 1 }, z: { z0: 0 } };
const BELOW_FLOOR = ["y2", "y1", "x3", "x2"];

test("合成の順位で作る81組の表は、順位比較の有無で3組だけが変わる", () => {
  const all = Object.entries(RANK).flatMap(([family, models]) => Object.entries(models).map(([model, rank]) => ({ family, model, rank })));
  const verdict = (author, reviewer, compare) => {
    if (author.family === reviewer.family) return "same_family";
    if (BELOW_FLOOR.includes(reviewer.model)) return "below_floor";
    const ranked = compare && author.family !== "z" && reviewer.family !== "z";
    return ranked && reviewer.rank < author.rank ? "tier_below_author" : "pass";
  };
  const rows = all.flatMap((a) => all.map((r) => ({ pair: `${a.model}->${r.model}`, with: verdict(a, r, true), without: verdict(a, r, false) })));
  const count = (key) => rows.reduce((n, row) => ({ ...n, [row[key]]: (n[row[key]] ?? 0) + 1 }), {});
  assert.deepEqual(count("with"), { same_family: 33, below_floor: 20, tier_below_author: 3, pass: 25 });
  assert.deepEqual(count("without"), { same_family: 33, below_floor: 20, pass: 28 });
  assert.deepEqual(rows.filter((r) => r.with !== r.without).map((r) => r.pair), ["x5->y4", "x5->y3", "x4->y3"]);
});

test("事例の行は定めた列と値だけを持つ", () => {
  const { sources, rows } = JSON.parse(readFileSync(new URL("cases/governance.json", import.meta.url), "utf8"));
  const keys = "id part version entry guarantee needs evidence introduced shipped first_used enables frees used_by lost_when restore removal counterexample maps_to basis";
  const ids = new Set(rows.map((r) => r.id));
  const known = (v) => ids.has(v) || v.startsWith("ext:");
  assert.ok(sources.length && ids.size === rows.length);
  for (const row of rows) {
    assert.deepEqual(Object.keys(row).join(" "), keys, row.id);
    assert.ok(row.needs.flat().every(known), row.id);
    assert.ok(row.used_by.every((v) => ids.has(v) || v.startsWith("unknown:")), row.id);
    assert.ok(["keep", "simplify", "merge", "replace_then_remove", "removable", "unknown"].includes(row.removal), row.id);
    assert.ok(["measured", "record", "assumed", "unknown"].includes(row.basis), row.id);
  }
  // needs に書いた行は used_by に利用者を持ち、used_by の行は needs にその行を持つ
  const uses = (kind) => rows.flatMap(kind).sort();
  assert.deepEqual(uses((r) => [...new Set(r.needs.flat())].filter((v) => ids.has(v)).map((v) => `${r.id} -> ${v}`)),
    uses((r) => r.used_by.filter((v) => ids.has(v)).map((v) => `${v} -> ${r.id}`)));
});
