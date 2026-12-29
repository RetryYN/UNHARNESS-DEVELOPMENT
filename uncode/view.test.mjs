import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { readBoard, render } from "./view.mjs";

const sample = () => JSON.parse(readFileSync(new URL("./sample.json", import.meta.url), "utf8"));
const page = (snapshot) => render(readBoard(snapshot), {timeZone: "Asia/Tokyo"});
const runs = (snapshot) => readBoard(snapshot).rows.map(r => r.run);
const change = (run, patch) => {
  const s = sample();
  Object.assign(s.sessions.find(r => r.run === run), patch);
  return s;
};
const section = (html, run, snapshot = sample()) => {
  const {key} = readBoard(snapshot).rows.find(r => r.run === run);
  return {row: html.split(`id="row-${key}"`)[1].split("</li>")[0],
    detail: html.split(`id="run-${key}"`)[1].split("</article>")[0]};
};
const part = (detail, heading) => detail.split(`<h3>${heading}</h3>`)[1].split("<h3>")[0];

test("Input order changes neither the list nor which run a row opens", () => {
  const s = sample(), expected = page(s);
  assert.deepEqual(runs(s), ["run-102", "run-202", "run-101", "run-201"]);
  s.sessions.reverse();
  assert.equal(page(s), expected);
  for (const run of runs(s)) {
    const {key} = readBoard(s).rows.find(r => r.run === run);
    assert.ok(section(expected, run).row.includes(`href="#run-${key}"`));
    assert.ok(expected.includes(`main:has(#run-${key}:target) #row-${key}{`));
    assert.ok(section(expected, run).detail.includes(`<code>${run}</code>`));
    assert.ok(section(expected, run).detail.includes(`href="#row-${key}"`));
  }
});

test("Same name and thread ID in another environment opens only the selected one", () => {
  const s = sample(), twin = structuredClone(s.sessions[0]);
  s.sessions = [s.sessions[0], Object.assign(twin, {environment: "env-b", run: null, state: "failed"})];
  for (const sessions of [s.sessions, s.sessions.toReversed()]) {
    const {rows} = readBoard({...s, sessions}), html = page({...s, sessions});
    assert.equal(rows.length, 2);
    assert.notEqual(rows[0].key, rows[1].key);
    for (const r of rows) {
      const row = html.split(`id="row-${r.key}"`)[1].split("</li>")[0];
      const detail = html.split(`id="run-${r.key}"`)[1].split("</article>")[0];
      assert.ok(row.includes(`href="#run-${r.key}"`));
      for (const shown of [row, detail]) assert.ok(shown.includes(r.environment));
      // No run ID was matched, so none is guessed from the name or the thread.
      assert.match(detail, r.run ? /実行ID<\/dt><dd><code>run-101</ : /実行ID<\/dt><dd><span class="missing">未確認/);
    }
  }
});

test("A link keeps pointing at the same run after its state and position change", () => {
  const key = s => readBoard(s).rows.find(r => r.run === "run-101").key;
  const later = change("run-101", {state: "failed", title: "別の表示名"});
  assert.notDeepEqual(runs(later), runs(sample()));
  assert.equal(key(later), key(sample()));
});

test("Missing values are never shown as zero, none or stalled", () => {
  const html = page(sample()), {row, detail} = section(html, "run-202");
  for (const heading of ["質問", "停止理由と再開条件", "差分", "残枠", "元の画面"])
    assert.match(part(detail, heading), /未取得/, heading);
  assert.doesNotMatch(row + detail, /残枠 0|変更ファイルなし|未回答の質問はありません|停滞/);
  assert.match(row, /現在の状態は未確認/);
  // Real zero, no change and no question remain distinct from a missing value.
  const known = section(html, "run-101").detail;
  assert.match(part(known, "残枠"), />0 %</);
  assert.match(part(known, "質問"), /未回答の質問はありません/);
  assert.match(part(section(html, "run-102").detail, "差分"), /変更ファイルなし/);
  assert.match(part(section(html, "run-201").detail, "差分"), /\+未取得 −未取得/);
  const s = change("run-101", {usage: {...sample().sessions[0].usage, remaining: null}});
  assert.match(part(section(page(s), "run-101", s).detail, "残枠"), /未取得/);
});

test("An unreadable list is not an empty list", () => {
  assert.match(page({...sample(), sessions: null}), /一覧を取得できませんでした/);
  assert.doesNotMatch(page({...sample(), sessions: null}), /0件|表示できる作業はありません/);
  assert.match(page({...sample(), sessions: []}), /0件/);
});

test("Execution and verdict are separate, and an unknown code is not a pass", () => {
  const {detail} = section(page(sample()), "run-201");
  assert.match(detail, /実行状態<\/dt><dd><span class="badge idle">完了/);
  assert.match(detail, /検査判定<\/dt><dd><span class="badge bad">不合格/);
  for (const code of ["approved", "constructor", "__proto__"]) {
    const s = change("run-201", {verdict: code});
    assert.ok(section(page(s), "run-201", s).detail.includes(`badge missing">未対応の値（${code}）`), code);
  }
});

test("Question version is shown and a conflicting state is flagged", () => {
  const question = part(section(page(sample()), "run-102").detail, "質問");
  assert.match(question, /質問の版<\/dt><dd><code>3</);
  const cases = [["run-102", {question: null}, /質問を取得できていません/],
    ["run-102", {question: {open: false}}, /照合が必要/],
    ["run-102", {state: "running"}, /状態は回答待ちではありません/]];
  for (const [run, patch, expected] of cases) {
    const s = change(run, patch);
    assert.match(section(page(s), run, s).detail, expected);
    assert.equal(runs(s)[0], run);
  }
});

test("Work outside the current scope leaves no name, count or invalid-data hint", () => {
  const s = sample();
  s.scope.projects = ["demo-app"];
  s.sessions.push({project: "secret-project", run: "secret-run"});
  const html = page(s);
  assert.match(html, /<p>2件/);
  assert.doesNotMatch(html, /demo-site|run-20|secret|表示崩れ/);
  s.scope.projects = [];
  assert.match(page(s), /<p>0件/);
  assert.throws(() => page({...sample(), contract: "contract-b"}), /outside the scope/);
});

test("Viewing has nothing that can start, reply, or send", () => {
  const html = page(sample());
  assert.doesNotMatch(html, /<(script|form|button|input|textarea|iframe|img|link)\b|\son\w+=/i);
  assert.match(html, /default-src 'none'/);
  const targets = [...html.matchAll(/href="([^"]*)"/g)].map(m => m[1]).filter(v => !v.startsWith("#"));
  assert.deepEqual(targets.sort(), [1, 2, 3].map(n => `https://example.invalid/session-${n}`));
  for (const origin of ["javascript:alert(1)", "vscode://run", "file:///c:/x"])
    assert.throws(() => page(change("run-101", {origin})), /unsupported origin/);
});

test("Text from a session cannot become markup", () => {
  const s = change("run-101", {title: `<img src=x onerror="a()">`, origin: `https://example.invalid/"><script>`});
  assert.doesNotMatch(page(s), /<img|<script/);
});

test("Ambiguous or inconsistent input is rejected", () => {
  const twice = sample();
  twice.sessions.push(structuredClone(twice.sessions[0]));
  const absent = sample();
  delete absent.sessions[0].usage;
  const bad = [twice, absent, change("run-101", {observed_at: "2026-12-28T00:00:01Z"}),
    change("run-101", {observed_at: "2026-12-27T23:59:40"}),
    change("run-101", {usage: {...sample().sessions[0].usage, remaining: -1}}),
    change("run-102", {question: {open: true, id: "question-7", text: "x"}})];
  for (const s of bad) assert.throws(() => page(s));
});
