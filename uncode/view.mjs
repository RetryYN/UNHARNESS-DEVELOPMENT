import { createHash, randomUUID } from "node:crypto";
import { closeSync, fsyncSync, linkSync, openSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { pathToFileURL } from "node:url";

import {readBoard as parse, render} from "./board.mjs";
export {render};
export const readBoard = snapshot => parse(snapshot, id => createHash("sha256").update(id).digest("hex").slice(0, 16));

// The name appears only with the whole page. A link never replaces a file.
function publish(path, text) {
  const part = join(dirname(path), `.uncode-${randomUUID()}`), file = openSync(part, "wx");
  try {
    try {
      writeFileSync(file, text);
      fsyncSync(file);
    } finally {
      closeSync(file);
    }
    linkSync(part, path);
  } finally {
    try { rmSync(part); } catch {} // Whether the page was written does not depend on this.
  }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [input, output] = process.argv.slice(2);
  if (!input || !output || resolve(input) === resolve(output)) {
    console.error("usage: node view.mjs snapshot.json output.html");
    process.exitCode = 2;
  } else {
    // Windows PowerShell 5.1 saves UTF-8 with a byte order mark, which JSON.parse rejects.
    const text = readFileSync(input, "utf8").replace(/^\uFEFF/, "");
    const page = render(readBoard(JSON.parse(text)));
    try {
      publish(output, page);
    } catch (error) {
      console.error("page not written:", error.code === "EEXIST" ? "output exists" : error.message);
      process.exitCode = 1;
    }
  }
}
