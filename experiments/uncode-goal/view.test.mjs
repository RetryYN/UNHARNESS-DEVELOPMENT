import {test} from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {readBoard, render as renderBoard} from "../../uncode/view.mjs";
import {render} from "./view.mjs";
import {toBoard} from "./as-board.mjs";
import {render as renderOwners} from "./owners.mjs";

const record = () => JSON.parse(readFileSync(new URL("./record.json", import.meta.url), "utf8"));
const card = (html, title) => html.split(`<h2>${title}</h2>`)[1].split("</section>")[0];
const detail = (html, id) => html.split(`id="d-${id}"`)[1].split("</article>")[0];

test("The first screen leads to delay, next owner, decision and their proof", () => {
  const html = render(record());
  assert.match(html, /aria-current="step">実装と検査　\[現在地\]　検収済み 1\/3/);
  assert.match(card(html, "本線の遅れ"), /href="#d-W1".*予定を120分超過.*CI・依存先待ち/s);
  assert.match(card(html, "本線の次の担当"), /査読A: 結合試験の通過後に査読/);
  assert.match(card(html, "人の判断が必要"), /href="#d-W2".*何日保存しますか/s);
  assert.match(detail(html, "W2"), /版 2.*影響範囲: 試用の開始条件.*30日.*365日.*返信できません.*未回答の質問 Q1/s);
  assert.match(detail(html, "W1"), /理由: 結合試験.*開始記録はまだない/s);
});

test("Every in-page link has a target, and nothing can send", () => {
  const html = render(record());
  for (const [, id] of html.matchAll(/href="#([^"]+)"/g)) assert.ok(html.includes(`id="${id}"`), id);
  assert.doesNotMatch(html, /<(script|form|button|input|textarea|iframe|img|link)\b|\son\w+=|href="(?!#)/i);
  const r = record();
  r.works[0].title = "<script>x</script>";
  assert.doesNotMatch(render(r), /<script/);
});

test("Unread records are not zero or done, and old versions say so", () => {
  const unread = render({...record(), works: null, conditions: null});
  assert.match(unread, /仕事の記録は未取得.*到達条件は未取得/s);
  assert.doesNotMatch(unread, /0件|検収済み [0-9]|\[完了\]|ありません/);
  const later = record();
  later.goal.version = 4;
  const html = render(later);
  assert.doesNotMatch(html, /\[完了\]|何日保存しますか/);
  assert.match(card(html, "人の判断が必要"), /観測できた範囲では.*観測不能が6件/s);
  assert.match(card(html, "本線の遅れ"), /超過（現在の状態は観測不能）/);
  assert.match(detail(html, "W1"), /版3の記録.*版4では未確認/);
});

test("Plan A accepts the same record only with stand-ins, and drops the goal", () => {
  const board = readBoard(toBoard(record())), html = renderBoard(board);
  assert.equal(board.rows.length, 6);
  assert.ok(board.rows.every(r => r.environment === "記録なし" && r.model === null));
  const by = id => board.rows.find(r => r.session === id);
  assert.equal(by("W2").state, "waiting_reply");
  for (const id of ["W1", "W3", "W5", "W6"]) assert.equal(by(id).state, null, id);
  assert.doesNotMatch(html, /G-demo-order|決済エラーでも二重注文|査読A/);
});

test("Missing or unknown values are labelled, not matched or printed as undefined", () => {
  const r = record();
  r.works[0].lane = "constructor";
  delete r.works[1].lane;
  for (const html of [render(r), renderOwners(r)]) {
    assert.match(detail(html, "W1"), /区分: 区分不明/);
    assert.match(detail(html, "W2"), /区分: 区分不明/);
    assert.doesNotMatch(html, /undefined|function/);
  }
  const unlinked = record();
  delete unlinked.works[0].condition;
  delete unlinked.conditions[0].id;
  assert.match(card(render(unlinked), "本線の遅れ"), /予定を120分超過/);
  assert.match(detail(render(unlinked), "W1"), /結果（到達条件）<\/h2><p>未取得です/);
  const broken = record();
  broken.works[0].facts = null;
  delete broken.goal;
  assert.doesNotMatch(render(broken) + renderOwners(broken), /undefined/);
  assert.equal(toBoard(broken).sessions[0].state, null);
});

test("Unknown lanes are listed on C only when present, and unknown fact names appear as evidence", () => {
  assert.doesNotMatch(render(record()), /区分不明|知らない項目名/);
  const r = record();
  r.works[0].lane = "side";
  r.works[0].facts["<waitting>"] = {evidence: "E4"};
  const html = render(r);
  assert.match(html.split("<h2>区分不明の仕事</h2>")[1]?.split("</ul>")[0] ?? "", /id="w-W1" href="#d-W1"/);
  assert.match(detail(html, "W1").split("<h2>根拠</h2>")[1], /知らない項目名: &#60;waitting&#62;/);
});
