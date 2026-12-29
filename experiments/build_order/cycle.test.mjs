// CI で確かめる分。合成の3ファイルに書き換え手順を当てる。実物の実装は読まない。
import test from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { CLI, GATE, reaches, RUN, VARIANTS } from "./cycle_variants.mjs";

const FILES = {
  [GATE]: 'export const judge = () => "judged";\nexport { runPrMerge } from "./run-pr-merge.ts";\n',
  [RUN]: 'import { judge } from "./review-merge-gate.ts";\nexport const runPrMerge = () => judge();\n',
  [CLI]: 'import {\n  runPrMerge,\n} from "../feedback/review-merge-gate.ts";\nexport const call = () => runPrMerge();\n',
};
const CYCLE = ["現行", "CLIだけ先に切替"];  // 相互参照が残る案

for (const [variant, apply] of Object.entries(VARIANTS)) {
  test(`合成の3ファイル: ${variant}`, async () => {
    const dir = mkdtempSync(join(tmpdir(), "bo-fixture-"));
    try {
      for (const [file, text] of Object.entries(FILES)) {
        mkdirSync(join(dir, file, ".."), { recursive: true });
        writeFileSync(join(dir, file), text);
      }
      apply(dir);
      assert.equal(reaches(dir, RUN, GATE) && reaches(dir, GATE, RUN), CYCLE.includes(variant));
      const load = import(pathToFileURL(join(dir, CLI)));
      if (variant === "再公開だけ先に外す") await assert.rejects(load, /does not provide an export named 'runPrMerge'/);
      else assert.equal((await load).call(), "judged");
    } finally { rmSync(dir, { recursive: true, force: true }); }
  });
}
