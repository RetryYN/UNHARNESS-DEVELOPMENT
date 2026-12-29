// Clean comparison of two allocation policies; do not import the inspected tree.
import * as fs from "node:fs";
import { join } from "node:path";
import { createHash } from "node:crypto";
import { isUtf8 } from "node:buffer";

const [root, mode] = process.argv.slice(2);
const limit = 8 * 1024 * 1024;
const shared = mode === "reuse" ? Buffer.alloc(limit) : null;
const list = [];
let files = 0, bytes = 0;
function check(ok) {
  if (!ok) throw new Error("unsupported or changing input");
}
function label(raw) {
  check(isUtf8(raw));
  const name = raw.toString();
  check(!/[\r\n]/.test(name));
  return name;
}
function digest(path, expected) {
  const data = shared ?? Buffer.alloc(limit);
  const hash = createHash("sha256");
  const f = fs.openSync(path, "r");
  let offset = 0;
  try {
    while (true) {
      const n = fs.readSync(f, data, 0, limit, offset);
      if (!n) break;
      hash.update(data.subarray(0, n));
      offset += n;
    }
  } finally {
    fs.closeSync(f);
  }
  check(offset === expected);
  bytes += offset;
  files++;
  return hash.digest("hex");
}
function walk(dir, prefix) {
  list.push("dir:" + prefix);
  const children = fs.readdirSync(dir, { encoding: "buffer" }).map(label).sort();
  for (const name of children) {
    check(!name.includes("\\") && name !== ".git");
    const path = join(dir, name), key = prefix ? prefix + "/" + name : name;
    const stat = fs.lstatSync(path);
    if (stat.isSymbolicLink()) {
      list.push("link:" + key + ":" + label(fs.readlinkSync(path, { encoding: "buffer" })));
    } else if (stat.isDirectory()) {
      walk(path, key);
    } else {
      check(stat.isFile());
      list.push("file:" + key + ":" + digest(path, stat.size));
    }
  }
}
check(["fresh", "reuse"].includes(mode) && fs.lstatSync(root).isDirectory());
walk(root, "");
check(files > 0);
console.log(files, bytes, createHash("sha256").update(list.join("\n")).digest("hex"));
