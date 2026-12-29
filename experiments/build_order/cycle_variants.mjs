// 相互参照を切る各案の書き換えと、相互参照の有無の判定。試験は持たない。
import assert from "node:assert/strict";
import { cpSync, existsSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";

export const GATE = "feedback/review-merge-gate.ts", RUN = "feedback/run-pr-merge.ts", CLI = "cli/pr-merge.ts", CORE = "feedback/review-merge-core.ts";
const REEXPORT = 'export { runPrMerge } from "./run-pr-merge.ts";';
const edit = (dir, file, from, to) => {
  const text = readFileSync(join(dir, file), "utf8");
  assert.ok(text.includes(from), `${file}: ${from}`);
  writeFileSync(join(dir, file), text.replace(from, to));
};
const dropReexport = (dir) => edit(dir, GATE, REEXPORT, "");
const switchCli = (dir) => edit(dir, CLI, 'runPrMerge,\n} from "../feedback/review-merge-gate.ts";',
  '} from "../feedback/review-merge-gate.ts";\nimport { runPrMerge } from "../feedback/run-pr-merge.ts";');
export const VARIANTS = {
  現行: () => {},
  再公開だけ先に外す: dropReexport,
  CLIだけ先に切替: switchCli,
  両方: (dir) => { switchCli(dir); dropReexport(dir); },
  窓口を残して判定を分離: (dir) => {
    dropReexport(dir);
    cpSync(join(dir, GATE), join(dir, CORE));
    writeFileSync(join(dir, GATE), `export * from "./review-merge-core.ts";\n${REEXPORT}\n`);
    edit(dir, RUN, '"./review-merge-gate.ts"', '"./review-merge-core.ts"');
  },
};

// 型だけの参照を除いた相対 import をたどり、from から to へ届くか
export function reaches(dir, from, to) {
  const seen = new Set(), queue = [resolve(dir, from)];
  while (queue.length) {
    const file = queue.pop();
    for (const [, spec] of readFileSync(file, "utf8").matchAll(/^(?:import|export)\s+(?!type\s)(?:[^;"]*?from\s+)?"(\.[^"]+)"/gm)) {
      const next = resolve(dirname(file), spec);
      if (next === resolve(dir, to)) return true;
      if (!seen.has(next) && existsSync(next)) { seen.add(next); queue.push(next); }
    }
  }
  return false;
}
