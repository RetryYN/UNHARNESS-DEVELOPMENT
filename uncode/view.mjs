import { createHash } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";

import {readBoard as parse, render} from "./board.mjs";
export {render};
export const readBoard = snapshot => parse(snapshot, id => createHash("sha256").update(id).digest("hex").slice(0, 16));

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [input, output] = process.argv.slice(2);
  if (!input || !output || resolve(input) === resolve(output)) {
    console.error("usage: node view.mjs snapshot.json output.html");
    process.exitCode = 2;
  } else {
    // Windows PowerShell 5.1 saves UTF-8 with a byte order mark, which JSON.parse rejects.
    const text = readFileSync(input, "utf8").replace(/^\uFEFF/, "");
    writeFileSync(output, render(readBoard(JSON.parse(text))));
  }
}
