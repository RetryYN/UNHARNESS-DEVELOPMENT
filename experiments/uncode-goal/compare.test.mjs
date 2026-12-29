import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {compare, measure} from "./compare.mjs";

const record = () => JSON.parse(readFileSync(new URL("./record.json", import.meta.url), "utf8"));

test("The same record gives these activation counts, and null where a plan cannot answer", () => {
  const rows = compare(record());
  assert.deepEqual(rows.map(r => [r.A.ops, r.B.ops, r.C.ops]), [[null, 1, 0], [null, 1, 1], [null, 0, 0], [null, 1, 0]]);
  assert.deepEqual(rows.map(r => r.A.reached), [0, 1, 0, 0]);
  assert.deepEqual(rows.map(r => r.B.first), [1, 1, 1, 0]);
});

test("Counting follows links and disclosures, and never joins words from different items", () => {
  const page = body => `<body>${body}<article id="d" tabindex="-1"><h1>仕事</h1><details><summary>根拠</summary>答え</details></article>`;
  const facts = [["仕事", "答え"]];
  assert.equal(measure(page('<a href="#d">仕事</a>'), facts).ops, 2);
  assert.equal(measure(page("<li>仕事 答え</li>"), facts).ops, 0);
  assert.deepEqual(measure(page("<li>仕事</li><li>答え</li>"), facts), {facts: 1, first: 0, reached: 0, ops: null});
});
