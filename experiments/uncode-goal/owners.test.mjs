import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {render} from "./owners.mjs";
import {render as renderC} from "./view.mjs";

const record = () => JSON.parse(readFileSync(new URL("./record.json", import.meta.url), "utf8"));
const owner = (html, name) => html.split(`<h2>${name}</h2>`)[1].split("</section>")[0];
const details = html => html.slice(html.indexOf("<article"));

test("Work is grouped by owner and state, with decisions first", () => {
  const html = render(record());
  assert.deepEqual([...html.matchAll(/class="card"><h2>([^<]+)/g)].map(m => m[1]),
    ["実装B", "実装A", "実装C", "未割当", "査読B", "実装E"]);
  assert.match(owner(html, "実装B"), /<h3>判断の依頼<\/h3>.*何日保存しますか/s);
  assert.match(owner(html, "実装A"), /<h3>進行中<\/h3>.*CI・依存先待ち.*本線　予定を120分超過/s);
  assert.match(owner(html, "未割当"), /<h3>予定<\/h3>.*割り当てられるのに未着手.*完了: なし/s);
  assert.match(owner(html, "査読B"), /予定: 観測できた範囲ではなし.*完了: 観測できた範囲ではなし.*<h3>観測不能<\/h3>/s);
  const accepted = record();
  accepted.works[0].condition = "C1";
  assert.match(owner(render(accepted), "実装A"), /本線　到達条件は検収済み/);
});

test("B differs from C only in the home screen, and unread work is not empty", () => {
  assert.equal(details(render(record())), details(renderC(record())));
  assert.doesNotMatch(render(record()), /<(script|form|button|input|textarea)\b|href="(?!#)/i);
  const unread = render({...record(), works: null});
  assert.match(unread, /仕事の記録は未取得/);
  assert.doesNotMatch(unread, /なし|0件/);
});
