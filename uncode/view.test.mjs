import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { linkSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { t3State } from "./board.mjs";
import { readBoard, render } from "./view.mjs";

const sample = () => JSON.parse(readFileSync(new URL("./sample.json", import.meta.url), "utf8"));
const page = (snapshot) => render(readBoard(snapshot), {timeZone: "Asia/Tokyo"});
test("GUI receipt and MCP check stay separate", () => {
  const s = sample();
  s.sessions[0].comparison = {gui:"started", mcp:"pass", same_revision:null};
  assert.match(page(s), /GUI の段階 started ／ MCP の検査 pass。版の一致は未確認/);
  s.sessions[0].comparison.gui = "confirmed";
  s.sessions[0].comparison.connection = "disconnected";
  assert.match(page(s), /confirmed/);
  s.sessions[0].comparison.connection = "invalid";
  assert.throws(() => page(s));
  delete s.sessions[0].comparison.connection;
  s.sessions[0].comparison.same_revision = true;
  assert.throws(() => page(s));
});

test("comparison alone never changes a neighbouring disconnection warning", () => {
  const keys = ["reply_to", "acceptance", "next"];
  let cases = 0;
  for (const state of ["running", "completed"]) for (const connection of ["connected", "disconnected"])
    for (let mask = 0; mask < 8; mask++) for (const compare of [false, true]) {
      const s = sample();
      delete s.viewer;
      for (const r of s.sessions) for (const key of keys) delete r[key];
      const [a, b] = s.sessions;
      Object.assign(a, {state, connection});
      keys.forEach((key, i) => { if (mask & (1 << i)) b[key] = null; });
      if (compare) b.comparison = {gui:"received", mcp:"pass", same_revision:null};
      const notes = readBoard(s).rows.find(r => r.session === a.session).notes;
      const expected = connection === "disconnected" && (state === "running" || mask === 0);
      assert.equal(notes.some(n => n.includes("切断")), expected, JSON.stringify({state, connection, mask, compare}));
      cases++;
    }
  assert.equal(cases, 64);
});

test("comparison information does not promote a healthy session", () => {
  const s = sample();
  const row = readBoard(s).rows.find(r => !r.notes.length && !r.question?.open);
  const a = s.sessions.find(r => r.session === row.session);
  s.sessions = [{...a, session:"A"}, {...a, session:"B"}];
  for (const gui of ["prepared","offered","acknowledged","started","submitted","confirmed","received",
    "expired","stopped","transferred","invalid_assignment","generation_changed","assignment_changed","expired-unsettled","other"])
    for (const mcp of ["unprocessed","running","claimed","pass","fail","stopped","unused","invalid_ticket","target_changed","unverified","other"])
      for (const lost of [false,true]) {
        s.sessions[1].comparison = {gui,mcp,same_revision:null,...(lost ? {connection:"disconnected"} : {})};
        const warning = lost || !/^(prepared|offered|acknowledged|started|submitted|confirmed|received)$/.test(gui)
          || !/^(unprocessed|running|claimed|pass)$/.test(mcp);
        const rows = readBoard(s).rows;
        assert.deepEqual(rows.map(r => r.session), warning ? ["B","A"] : ["A","B"]);
        assert.equal(rows.filter(r => r.notes.length).length, Number(warning));
      }
  s.sessions[1].comparison = {gui:"confirmed",mcp:"pass",same_revision:null};
  assert.equal(page(s).split("GUI の段階 confirmed").length, 3);
});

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

test("Work that expired before its start is neither done nor an unknown value", () => {
  const s = {...change("run-101", {state: "expired"}), viewer: null}, {row, detail} = section(page(s), "run-101", s);
  for (const shown of [row, detail]) {
    assert.match(shown, /badge wait">期限切れ・未着手</);
    assert.doesNotMatch(shown, /未対応の値|badge \w+">(完了|停止済み|実行失敗)/);
  }
  // It is ordered and counted like other work that needs no reply, and T3 has no such state.
  const queued = {...change("run-101", {state: "queued"}), viewer: null};
  assert.deepEqual(runs(s), runs(queued));
  assert.equal(summary(page(s)), summary(page(queued)));
  assert.equal(t3State("expired"), null);
  // Input without the optional fields keeps its former display.
  const former = change("run-101", {state: "expired"}), before = section(page(former), "run-101", former);
  for (const shown of [before.row, before.detail]) {
    assert.match(shown, /badge missing">未対応の値（expired）</);
    assert.doesNotMatch(shown, /期限切れ/);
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

const SHA = n => String(n).repeat(40);
const accept = patch => ({recorded: true, verdict: "pass", base: SHA(1), head: SHA(2), at: "2026-12-27T23:00:00Z", ...patch});
const summary = html => html.match(/<h1>作業一覧<\/h1><p>([^<]*)/)[1];
const plain = html => html.replace(/<[^>]*>/g, "");
const item = (html, run, snapshot, label) => {
  const {row, detail} = section(html, run, snapshot);
  const inRow = row.match(new RegExp(`<span>${label} <span class="badge (\\w+)">([^<]*)`));
  const inDetail = detail.match(new RegExp(`<dt>${label}</dt><dd><span class="badge (\\w+)">([^<]*)`));
  assert.deepEqual(inRow?.slice(1), inDetail?.slice(1));
  return inRow && `${inRow[1]}:${inRow[2]}`;
};
const one = (run, patch, top = {}) => {
  const s = {...change(run, patch), ...top};
  s.sessions = s.sessions.filter(r => r.run === run);
  return s;
};
const label = (s, name) => item(page(s), s.sessions[0].run, s, name);

test("Input without the new items shows none of them", () => {
  const html = page(sample());
  assert.doesNotMatch(html, /自分の回答|次の担当|検収|不明/);
  assert.equal(summary(html), "4件　回答待ち 1件　要確認 1件");
  for (const r of readBoard(sample()).rows)
    for (const k of ["fresh", "reply", "reply_to", "next", "acceptance", "accepted"]) assert.ok(!Object.hasOwn(r, k));
});

test("Only a question addressed to the viewer needs the viewer's reply", () => {
  const cases = [["run-102", {reply_to: "alice"}, "alice", "wait:必要"],
    ["run-102", {reply_to: "bob"}, "alice", "idle:自分以外が回答"],
    ["run-102", {reply_to: null}, "alice", "missing:不明"], ["run-102", {reply_to: "alice"}, null, "missing:不明"],
    ["run-102", {reply_to: null}, null, "missing:不明"], ["run-102", {}, "alice", "missing:不明"],
    ["run-102", {reply_to: "alice", question: null}, "alice", "missing:不明"],
    ["run-102", {reply_to: "alice", question: {open: false}}, "alice", "missing:不明"],
    ["run-101", {reply_to: "alice"}, "alice", "idle:不要"]];
  for (const [run, patch, viewer, expected] of cases)
    assert.equal(label(one(run, patch, {viewer}), "自分の回答"), expected, JSON.stringify([patch, viewer]));
  assert.equal(label(one("run-102", {reply_to: "alice"}), "自分の回答"), "missing:不明");
});

test("The viewer's own questions come first and unknown ones are counted apart", () => {
  const s = {...change("run-102", {reply_to: "bob"}), viewer: "alice"};
  const mine = s.sessions.find(r => r.run === "run-201");
  Object.assign(mine, {state: "waiting_reply", question: {open: true, id: "q", version: "1", text: "x"}, reply_to: "alice"});
  assert.deepEqual(runs(s).slice(0, 2), ["run-201", "run-102"]);
  assert.match(summary(page(s)), /自分の回答が必要 1件以上（不明 1件）$/);
  mine.reply_to = "bob";
  assert.match(summary(page(s)), /自分の回答が必要 不明 1件$/);
  s.sessions = s.sessions.filter(r => r.run !== "run-202");
  assert.match(summary(page(s)), /自分の回答が必要 0件$/);
});

test("An unknown item on a current observation is counted as unknown", () => {
  const s = one("run-102", {reply_to: null, acceptance: null}, {viewer: "alice"});
  assert.match(summary(page(s)), /自分の回答が必要 不明 1件　検収後に版が変更 不明 1件$/);
});

test("The next owner, no owner and an unknown owner are distinct", () => {
  const cases = [[{assigned: true, name: "claude"}, "idle:claude"], [{assigned: false}, "idle:担当なし"], [null, "missing:不明"]];
  for (const [next, expected] of cases) assert.equal(label(one("run-101", {next}), "次の担当"), expected);
  // A row that lacks an item its neighbour has is unknown.
  const s = change("run-101", {next: {assigned: false}});
  assert.equal(item(page(s), "run-201", s, "次の担当"), "missing:不明");
});

test("An acceptance counts for the current version only when both versions match", () => {
  const cases = [[accept(), "good:合格（現在の版）"], [accept({verdict: "fail"}), "bad:不合格（現在の版）"],
    [accept({verdict: null}), "missing:未取得（現在の版）"], [accept({at: null}), "good:合格（現在の版）"],
    [accept({head: SHA(9)}), "wait:検収後に版が変更"], [accept({base: SHA(9)}), "wait:検収後に版が変更"],
    // The order of the two versions is not known.
    [accept({head: SHA(9), at: null}), "missing:不明"],
    [accept({head: SHA(9), at: "2026-12-27T23:59:50Z"}), "missing:不明"],
    [{recorded: false}, "idle:未検収"], [null, "missing:不明"]];
  for (const [acceptance, expected] of cases)
    assert.equal(label(one("run-101", {acceptance}), "検収"), expected, JSON.stringify(acceptance));
  assert.equal(label(one("run-101", {acceptance: accept(), revision: null}), "検収"), "missing:不明");
  assert.equal(label(one("run-101", {acceptance: accept({head: SHA(9)}), observed_at: null}), "検収"), "missing:不明");
});

test("An outdated acceptance leaves no current pass beside a completed run", () => {
  const s = one("run-101", {state: "completed", verdict: "pass", acceptance: accept({head: SHA(9)})});
  const html = page(s), {row, detail} = section(html, "run-101", s);
  for (const shown of [row, detail]) {
    assert.doesNotMatch(shown, /badge good|現在の版）/);
    assert.match(shown, /合格（対象の版は未確認）/);
    assert.match(shown, /検収後に版が変わりました/);
  }
  assert.ok(part(detail, "検収").includes(SHA(9)));
  assert.match(summary(html), /要確認 1件　検収後に版が変更 1件$/);
  // A missing verdict stays missing, and an old observation cannot say what the current version is.
  s.sessions[0].verdict = null;
  assert.match(section(page(s), "run-101", s).row, /判定 <span class="badge missing">未取得</);
  s.sessions[0].observed_at = "2026-12-27T23:30:00Z";
  assert.equal(label(s, "検収"), "missing:不明（最終観測時は「検収後に版が変更」）");
  assert.doesNotMatch(page(s), /検収後に版が変わりました/);
});

test("A value from an old or cut-off observation is not shown as current", () => {
  const values = {reply_to: "alice", next: {assigned: false}, acceptance: accept()};
  for (const gap of [{observed_at: "2026-12-27T22:00:00Z"}, {observed_at: null}, {connection: "disconnected"},
    {connection: null}, {connection: "offline"}, {connection: "connecting"}]) {
    const s = one("run-101", {...values, ...gap}, {viewer: "alice"});
    const when = gap.observed_at === null ? "観測なし。渡された値は" : "最終観測時は";
    assert.equal(label(s, "自分の回答"), `missing:不明（${when}「不要」）`);
    assert.equal(label(s, "次の担当"), `missing:不明（${when}「担当なし」）`);
    assert.equal(label(s, "検収"), `missing:不明（${when}「合格」）`);
    assert.match(summary(page(s)), /自分の回答が必要 不明 1件　検収後に版が変更 不明 1件$/);
  }
});

test("The connection of the worker says nothing about work that has ended", () => {
  const values = {next: {assigned: true, name: "bob"}, acceptance: {recorded: false}};
  for (const connection of ["disconnected", null, "offline"]) {
    for (const ended of [{state: "completed"}, {state: "failed"}, {state: "expired"},
      {state: "stopped", stop: {reason: "x", resume: null, confirmed: true}}]) {
      const s = one("run-101", {...values, ...ended, connection});
      assert.equal(label(s, "次の担当"), "idle:bob");
      assert.match(summary(page(s)), /要確認 0件/);
      // The fact itself stays visible, and an old observation is still an old one.
      if (connection === "disconnected") assert.match(section(page(s), "run-101", s).detail, /<dt>接続<\/dt><dd>[^/]*切断/);
      s.sessions[0].observed_at = "2026-12-27T22:00:00Z";
      assert.match(label(s, "次の担当"), /^missing:不明/);
      assert.match(summary(page(s)), /要確認 1件/);
    }
    for (const open of [{state: "running"}, {state: "reconciling"}, {state: null},
      {state: "stopped", stop: {reason: "x", resume: null, confirmed: false}}])
      assert.match(label(one("run-101", {...values, ...open, connection}), "次の担当"), /^missing:不明/);
  }
});

test("Input without the optional fields still reports a lost connection in every state", () => {
  for (const state of ["completed","failed","stopped","running"]) {
    const s = one("run-101", {state, connection: "disconnected",
      stop: state === "stopped" ? {reason: "x", resume: null, confirmed: true} : null});
    for (const session of s.sessions) for (const key of ["reply_to","next","acceptance"]) delete session[key];
    delete s.viewer;
    assert.match(section(page(s), "run-101", s).detail, /切断中です/);
    assert.match(summary(page(s)), /要確認 1件/);
  }
});

test("The acceptance section tells what was accepted apart from what it means now", () => {
  const section3 = patch => {
    const s = one("run-101", patch);
    return part(section(page(s), "run-101", s).detail, "検収");
  };
  const entry = (html, name) => html.match(new RegExp(`<dt>${name}</dt><dd>(.*?)</dd>`))?.[1];
  const only = html => plain(html).trim();
  assert.equal(only(section3({acceptance: null})), "不明");
  assert.equal(only(section3({acceptance: {recorded: false}})), "未検収");
  assert.equal(only(section3({acceptance: {recorded: false}, connection: null})), "不明（最終観測時は「未検収」）");
  const old = {observed_at: "2026-12-27T23:30:00Z"}, other = {head: SHA(9)};
  const cases = [[accept(), {}, "合格（現在の版）", "合格"], [accept({verdict: "fail"}), {}, "不合格（現在の版）", "不合格"],
    [accept({verdict: null}), {}, "未取得（現在の版）", "未取得"], [accept(other), {}, "検収後に版が変更", "合格"],
    [accept({...other, at: null}), {}, "不明", "合格"], [accept(), old, "不明（最終観測時は「合格」）", "合格"],
    [accept(other), old, "不明（最終観測時は「検収後に版が変更」）", "合格"]];
  for (const [acceptance, patch, now, then] of cases) {
    const html = section3({acceptance, ...patch});
    assert.equal(plain(entry(html, "現在の版に対して")), now);
    assert.equal(entry(html, "検収時の結果"), then);
    assert.equal(entry(html, "検収した基準版"), `<code>${acceptance.base}</code>`);
    assert.equal(entry(html, "検収した対象版"), `<code>${acceptance.head}</code>`);
    if (acceptance.at === null) assert.equal(plain(entry(html, "検収時刻")), "未取得");
    else assert.ok(entry(html, "検収時刻").startsWith(`<time datetime="${acceptance.at}">`));
  }
});

test("The person asked is shown as current only on a current observation", () => {
  const asked = (patch, viewer = "alice") => {
    const s = one("run-102", patch, {viewer});
    return section(page(s), "run-102", s).detail.match(/<dt>回答者<\/dt><dd>(.*?)<\/dd>/)?.[1];
  };
  assert.equal(asked({reply_to: "bob"}), "bob");
  assert.equal(asked({reply_to: null}), `<span class="badge missing">不明</span>`);
  assert.equal(asked({reply_to: "bob", question: {open: false}}), undefined);
  for (const gap of [{observed_at: "2026-12-27T22:00:00Z"}, {connection: "disconnected"}])
    assert.equal(asked({reply_to: "bob", ...gap}), `<span class="badge missing">不明（最終観測時は「bob」）</span>`);
  assert.equal(asked({reply_to: "bob", observed_at: null}),
    `<span class="badge missing">不明（観測なし。渡された値は「bob」）</span>`);
});

test("A question last seen before a disconnection does not outrank a current one", () => {
  const open = {state: "waiting_reply", question: {open: true, id: "q", version: "1", text: "x"}};
  const s = {...change("run-102", {reply_to: "alice"}), viewer: "alice"};
  const first = s.sessions.find(r => r.run === "run-101");
  Object.assign(first, {...open, reply_to: "alice", connection: "disconnected"});
  assert.deepEqual(runs(s).slice(0, 2), ["run-102", "run-101"]);
  for (const connection of [null, "offline"]) {
    first.connection = connection;
    assert.deepEqual(runs(s).slice(0, 2), ["run-102", "run-101"]);
  }
  first.connection = "connected";
  assert.deepEqual(runs(s).slice(0, 2), ["run-101", "run-102"]);
});

test("Times on the boundary are accepted and a longer name is another person", () => {
  const observed = sample().sessions.find(r => r.run === "run-101").observed_at;
  assert.equal(label(one("run-101", {acceptance: accept({head: SHA(9), at: observed})}), "検収"), "wait:検収後に版が変更");
  assert.equal(label(one("run-101", {acceptance: accept({at: sample().now})}), "検収"), "good:合格（現在の版）");
  const edge = new Date(Date.parse(sample().now) - sample().stale_after_seconds * 1000);
  const at = ms => label(one("run-101", {next: {assigned: false}, observed_at: new Date(edge - ms).toISOString()}), "次の担当");
  assert.equal(at(0), "idle:担当なし");
  assert.equal(at(1), "missing:不明（最終観測時は「担当なし」）");
  for (const [viewer, reply_to] of [["alice", "alice-2"], ["alice-2", "alice"]])
    assert.equal(label(one("run-102", {reply_to}, {viewer}), "自分の回答"), "idle:自分以外が回答");
});

test("New items on work outside the scope change nothing on the page", () => {
  const s = sample();
  s.scope.projects = ["demo-app"];
  const expected = page(s);
  Object.assign(s.sessions.find(r => r.run === "run-201"),
    {reply_to: "secret", next: {assigned: true, name: "secret"}, acceptance: "invalid"});
  assert.equal(page(s), expected);
});

test("New items add no action, and their text cannot become markup", () => {
  const evil = `"><img src=x onerror="a()"><script>`;
  const s = one("run-102", {reply_to: evil, next: {assigned: true, name: evil},
    acceptance: accept({verdict: evil, base: evil, head: evil})}, {viewer: evil});
  for (const revision of [s.sessions[0].revision, {base: evil, head: evil, files: null}]) {
    s.sessions[0].revision = revision;
    const html = page(s);
    assert.doesNotMatch(html, /<(script|form|button|input|textarea|iframe|img|link)\b/i);
    assert.ok(!plain(html).includes("onerror=\""));
    assert.deepEqual([...html.matchAll(/href="([^#"][^"]*)"/g)].map(m => m[1]), ["https://example.invalid/session-2"]);
  }
});

test("Malformed new items are rejected", () => {
  for (const patch of [{reply_to: ""}, {next: {}}, {next: {assigned: true}}, {next: {assigned: false, name: "x"}},
    {next: {assigned: true, name: " "}}, {acceptance: {recorded: true}}, {acceptance: {recorded: false, head: "x"}},
    {acceptance: accept({head: ""})}, {acceptance: accept({base: ""})}, {acceptance: accept({verdict: ""})},
    {next: {assigned: 0}}, {next: {assigned: 1, name: "x"}}, {acceptance: {recorded: 0}}, {acceptance: accept({recorded: 1})}, {acceptance: accept({at: "2026-12-28T00:00:01Z"})}, {owner: "x"}])
    assert.throws(() => page(change("run-101", patch)), undefined, JSON.stringify(patch));
  assert.throws(() => page({...sample(), viewer: ""}));
  // A caller that passes objects, not JSON, gets the same message with or without the new items.
  const listed = Object.assign([], sample().sessions[0]);
  for (const viewer of [{}, {viewer: "alice"}]) {
    assert.throws(() => page({...sample(), scope: {contract: sample().contract, projects: [undefined]}, sessions: [null], ...viewer}),
      /session: expected project/);
    assert.throws(() => page({...sample(), sessions: [listed], ...viewer}), /session: expected project/);
  }
});

test("The command reads a snapshot with or without a leading byte order mark", t => {
  const dir = mkdtempSync(join(tmpdir(), "uncode-view-"));
  t.after(() => rmSync(dir, {recursive: true, force: true}));
  const text = readFileSync(new URL("./sample.json", import.meta.url), "utf8");
  const run = (name, body) => {
    const input = join(dir, name + ".json"), output = join(dir, name + ".html");
    writeFileSync(input, body);
    const done = spawnSync(process.execPath, [fileURLToPath(new URL("./view.mjs", import.meta.url)), input, output], {encoding: "utf8"});
    return {status: done.status, html: () => readFileSync(output, "utf8")};
  };
  const plain = run("plain", text), marked = run("marked", "\uFEFF" + text);
  assert.equal(plain.status, 0);
  assert.equal(marked.status, 0);
  assert.equal(marked.html(), plain.html());
  assert.notEqual(run("twice", "\uFEFF\uFEFF" + text).status, 0);
});

test("The command publishes a whole page under a new name and never changes an existing file", t => {
  const dir = mkdtempSync(join(tmpdir(), "uncode-view-"));
  t.after(() => rmSync(dir, {recursive: true, force: true}));
  const view = new URL("./view.mjs", import.meta.url), input = fileURLToPath(new URL("./sample.json", import.meta.url));
  const run = (output, ...options) => spawnSync(process.execPath, [...options, fileURLToPath(view), input, output], {encoding: "utf8"});
  const cut = (moment, code) => {
    const hook = join(dir, `${moment}.hook.mjs`);
    writeFileSync(hook, `import fs from "node:fs"; import {syncBuiltinESMExports} from "node:module";
const write = fs.writeFileSync, link = fs.linkSync;\n${code}\nsyncBuiltinESMExports();`);
    return ["--import", pathToFileURL(hook).href];
  };
  const page = join(dir, "page.html"), old = join(dir, "old.html"), alias = join(dir, "alias.html");
  assert.equal(run(page).status, 0);
  assert.match(readFileSync(page, "utf8"), /^<!doctype html>[^]*<\/html>\n$/);
  writeFileSync(old, "earlier page");
  linkSync(old, alias);
  for (const output of [old, alias]) {
    const done = run(output);
    assert.equal(done.status, 1);
    assert.equal(done.stderr.trim(), "page not written: output exists");
  }
  const files = () => readdirSync(dir).filter(n => !n.endsWith(".hook.mjs")).sort();
  assert.deepEqual(files(), ["alias.html", "old.html", "page.html"]);
  // The process ends after part of the text, or just before the name appears.
  const part = cut("write", `fs.writeFileSync = (to, text, ...rest) => { write(to, text.slice(0, 32), ...rest); process.exit(17); };`);
  const last = cut("link", `fs.linkSync = () => process.exit(17);`);
  for (const options of [part, last]) for (const name of ["new.html", "old.html"]) {
    assert.equal(run(join(dir, name), ...options).status, 17);
    assert.equal(files().includes("new.html"), false);
    assert.equal(readFileSync(old, "utf8"), "earlier page");
  }
  for (const name of files().filter(n => n.startsWith(".uncode-"))) rmSync(join(dir, name));
  // Another program takes the name while the page is written, or the disk is full.
  const late = cut("late", `fs.linkSync = (from, to) => { write(to, "theirs"); link(from, to); };`);
  assert.equal(run(join(dir, "late.html"), ...late).status, 1);
  assert.equal(readFileSync(join(dir, "late.html"), "utf8"), "theirs");
  const full = cut("full", `fs.fsyncSync = () => { throw Object.assign(new Error("full"), {code: "ENOSPC"}); };`);
  assert.notEqual(run(join(dir, "new.html"), ...full).status, 0);
  assert.deepEqual(files(), ["alias.html", "late.html", "old.html", "page.html"]);
  assert.equal(run(join(dir, "new.html")).status, 0);
});

test("the board accepts the optional host diagnostics without losing neighbouring rows", () => {
  const s = sample();
  const c = s.sessions[1].comparison = {gui:"received",mcp:"pass",same_revision:null};
  const count = readBoard(s).rows.length;
  c.target_status = "changed";
  assert.match(page(s),/検査は旧版/);
  c.target_status = "unverified";
  assert.match(page(s),/現在の版を読み取れません/);
  c.connection = "unverified";
  assert.match(page(s),/接続記録を確認できません/);
  c.mcp = "unverified";
  for (const [reason,label] of [["unknown","検査の状態が不明"],["finished","終了値"],["reconcile","受理記録の照合"],["unreadable","受理記録を読み取れません"]]) {
    c.reason = reason;
    assert.ok(page(s).includes(label));
    assert.equal(readBoard(s).rows.length,count);
  }
  c.reason = "other";
  assert.throws(() => page(s));
});
