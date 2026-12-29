import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import * as rules from "./probe_rules.mjs";
import { features, probe } from "./ut-probe.mjs";

test("公開設計の全機能と合成の反例を照合する", async () => {
  const result = await probe(rules);
  assert.deepEqual(result.filter((r) => !r.ok), []);
  assert.equal(result.length, 5);
  assert.equal(result[0].observed.features, features.length);
});

test("弱めた規則は対応する反例だけで不一致になる", async () => {
  const text = readFileSync(new URL("probe_rules.mjs", import.meta.url), "utf8");
  const dir = mkdtempSync(join(tmpdir(), "rules-"));
  try {
    for (const [i, [from, to, failed]] of [
      ['{ ok: false, reason: "unknown_root" }', "{ ok: true, upstream: [], downstream: [], tests: [] }", "影響"],
      ["UNION SELECT r.${to} FROM relations r JOIN reached ON r.${from}=reached.id WHERE r.kind='requires' AND r.active=1", "", "影響"],
      [" || item.approver === author", "", "変更の締め"],
      ['t.dependencies !== "met"', 't.dependencies === "blocked"', "次の作業"],
      ["r.id === request.id && r.head === head", "r.id === request.id", "停滞"],
      ['if (checksAt === null) return { kind: "checks_unknown", waited: null };', "", "停滞"],
      ['return { state: "reconcile", reason: error.message };', 'return { state: "restored" };', "途中失敗"],
    ].entries()) {
      assert.equal(text.split(from).length, 2, from);
      const file = join(dir, `${i}.mjs`);
      writeFileSync(file, text.replace(from, () => to));
      assert.deepEqual((await probe(await import(pathToFileURL(file)))).filter((r) => !r.ok).map((r) => r.name), [failed], from);
    }
  } finally { rmSync(dir, { recursive: true, force: true }); }
});
