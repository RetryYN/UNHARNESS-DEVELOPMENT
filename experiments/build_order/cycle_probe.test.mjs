import test from "node:test";
import assert from "node:assert/strict";
import { cpSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { CASES, check, facadeUsers, probe, SAMPLE } from "./cycle_probe.mjs";
import { CLI, GATE, VARIANTS } from "./cycle_variants.mjs";

for (const variant of Object.keys(VARIANTS)) {
  test(`合成の門: ${variant}`, async () => {
    const before = readFileSync(join(SAMPLE, GATE), "utf8");
    const result = await probe(SAMPLE, variant);
    check(result);
    assert.equal(Object.keys(result.cases).length, result.loads ? Object.keys(CASES).length : 0);
    assert.equal(readFileSync(join(SAMPLE, GATE), "utf8"), before);
  });
}

test("版の照合を失った門は比較で不一致になる", async () => {
  const dir = mkdtempSync(join(tmpdir(), "bo-weak-"));
  try {
    cpSync(SAMPLE, dir, { recursive: true });
    const text = readFileSync(join(dir, GATE), "utf8");
    const weak = text.replace(" && r.head === facts.head", "");
    assert.notEqual(weak, text);
    writeFileSync(join(dir, GATE), weak);
    const result = await probe(dir, "現行");
    assert.throws(() => check(result), /旧版の依頼と受領/);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

test("窓口の利用先は再公開を読むファイルだけを数える", () => {
  assert.deepEqual(facadeUsers(SAMPLE), [join(SAMPLE, CLI)]);
});
