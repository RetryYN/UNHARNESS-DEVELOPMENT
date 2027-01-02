import test from "node:test";
import assert from "node:assert/strict";
import {readBoard} from "./board.mjs";
import {project, mountPanel} from "./panel.mjs";
import {createReplies} from "./reply.mjs";

const key = {environmentId:"east", threadId:"same", projectId:"demo"};
const row = {environmentId:"east", id:"same", projectId:"demo", title:"sensitive",
  updatedAt:"2026-01-01T00:00:00Z", latestRun:{runId:"secret", status:"running"}};
const twin = {...row, environmentId:"west"};
function fixture(t, options, ownerDocument) {
  const elements = {};
  const root = {querySelector: name => elements[name] ??= {hidden:true, scrollTop:0,
    toggleAttribute(_, flag) { this.open = flag; },
    showModal() { this.open = true; },
    close() { this.open = false; this.onclose?.(); }, focus() { root.activeElement = this; },
    querySelector: name => root.querySelector(name), replaceChildren() { this.innerHTML = ""; }}};
  const host = {ownerDocument, append() {}, attachShadow: () => root, remove() { this.removed = true; }};
  globalThis.document = {createElement: () => host};
  t.after(() => delete globalThis.document);
  const panel = mountPanel(host, key, options);
  const content = elements["#content"];
  return {host, panel, content, elements, select: () => content.onclick({preventDefault() {},
    target:{closest: () => ({classList:{contains: () => true}})}})};
}
function clock(t) {
  t.mock.timers.enable({apis:["Date","setTimeout"], now:Date.parse(row.updatedAt)});
  const f = fixture(t);
  f.panel.update([row],true);
  return {...f, tick: ms => t.mock.timers.tick(ms), open: () => f.elements["#launch"].onclick()};
}
test("reopening before the queued close event starts at the list", t => {
  const {open,select,elements} = clock(t);
  open();
  select();
  assert.equal(elements.article.open,true);
  elements.dialog.open = false; // Escape closes immediately, close is queued.
  open();
  assert.equal(elements.article.open,false);
  select();
  elements.dialog.onclose();
  assert.equal(elements.article.open,true);
});
test("closed panel stays idle and reopening checks the observation again", t => {
  const {open,tick,elements,content} = clock(t);
  open();
  elements["nav button"].onclick();
  tick(60001);
  assert.doesNotMatch(content.innerHTML,/観測が古く/);
  open();
  assert.match(content.innerHTML,/観測が古く.*実行の停止を示すものではありません/);
});
test("age over 60 seconds warns without losing detail, link focus or scroll; update resets deadline", t => {
  const {open,tick,elements,content,select,panel} = clock(t);
  open();
  select();
  elements.dialog.scrollTop = 72;
  const link = content.querySelector("article a");
  link.focus();
  let restored = 0;
  link.focus = options => { if (options.preventScroll) restored++; };
  tick(60000);
  assert.doesNotMatch(content.innerHTML,/観測が古く/);
  tick(1);
  assert.match(content.innerHTML,/観測が古く/);
  assert.equal(restored,1);
  assert.equal(elements.article.open,true);
  assert.equal(elements.dialog.scrollTop,72);
  panel.update([{...row,updatedAt:new Date().toISOString()}],true);
  assert.doesNotMatch(content.innerHTML,/観測が古く/);
  tick(60001);
  assert.match(content.innerHTML,/観測が古く/);
});
test("a deadline cannot restore disconnected, missing or revoked content", t => {
  const {open,tick,content,panel,host} = clock(t);
  open();
  for (const live of [false,true]) {
    panel.update([],live);
    tick(60001);
    assert.equal(content.innerHTML,"");
    panel.update([{...row,updatedAt:new Date().toISOString()}],true);
  }
  panel.revoke();
  tick(60001);
  assert.ok(host.removed);
  assert.equal(content.innerHTML,"");
});
test("missing shell clears content and resumes same detail, explicit revocation is final", t => {
  const {panel, content, host, elements, select} = fixture(t);
  panel.update([row],true);
  select();
  panel.update([],true);
  assert.equal(content.innerHTML,"");
  panel.update([row],true);
  assert.match(content.innerHTML,/east/);
  assert.equal(elements.article.open,true);
  assert.ok(!host.removed);
  panel.revoke();
  panel.update([row],true);
  assert.equal(content.innerHTML,"");
  assert.ok(host.removed);
});
test("offline first render allows opening a message", t => {
  const {panel,elements} = fixture(t);
  panel.update([],false);
  assert.equal(elements["#launch"].hidden,false);
  assert.match(elements["#notice"].textContent,/接続/);
});
test("missing target with foreign rows resumes, but explicit loss stays closed", t => {
  const {panel,content,host,elements,select} = fixture(t);
  panel.update([row,twin],true);
  select();
  for (const other of [twin, {...row,id:"previous"}]) {
    panel.update([null,other],true);
    assert.equal(content.innerHTML,"");
    assert.ok(!host.removed);
    assert.match(elements["#notice"].textContent,/概要/);
    panel.update([twin,row],true);
    assert.match(content.innerHTML,/east/);
    assert.equal(elements.article.open,true);
  }
  panel.update([{...row,deletedAt:"now"},twin],true);
  panel.update([row],true);
  assert.ok(host.removed);
  assert.equal(content.innerHTML,"");
});
test("selection acknowledges changed run after disconnect", t => {
  const {panel,elements,select} = fixture(t);
  panel.update([row],true);
  panel.update([],false);
  panel.update([{...row,latestRun:{runId:"new"}}],true);
  assert.equal(elements["#notice"].hidden,false);
  select();
  assert.equal(elements["#notice"].hidden,true);
});
test("null shell is not a record", () => assert.ok(project(key,[null,row])));
test("unchanged update retains DOM and scroll", t => {
  const {panel,content,elements,select} = fixture(t);
  panel.update([row],true);
  select();
  elements.dialog.scrollTop = 80;
  Object.defineProperty(content,"innerHTML",{set() { assert.fail("replaced unchanged markup"); }});
  panel.update([{...row}],true);
  assert.equal(elements.dialog.scrollTop,80);
});
test("changed state restores focus to the same return link and keeps scroll", t => {
  const {panel,content,elements,select} = fixture(t);
  panel.update([row],true);
  select();
  elements.dialog.scrollTop = 81;
  const link = content.querySelector("article a");
  link.focus();
  let restored = false;
  link.focus = options => { restored = options.preventScroll; };
  panel.update([{...row,latestRun:{...row.latestRun,status:"completed"}}],true);
  assert.equal(restored,true);
  assert.equal(elements.dialog.scrollTop,81);
});
test("scope survives reordering and never falls back to another shell", () => {
  const a = project(key, [row, twin]);
  assert.equal(a.rows[0].key, project(key, [twin, row]).rows[0].key);
  assert.equal(a.rows[0].run, null);
  assert.equal(a.rows[0].state, "running");
  assert.doesNotMatch(JSON.stringify(a), /secret|sensitive|west/);
  for (const candidate of [twin, {...row, projectId:"other"}, {...row, archivedAt:"now"},
    {...row, deletedAt:"now"}, {...row, handoff:{}}]) {
    assert.equal(project(key, [candidate]), null);
  }
  assert.equal(project(key, [row,row]), null);
});

function asking(t, patch, tripFor) {
  t.mock.timers.enable({apis:["Date","setTimeout"], now:Date.parse(row.updatedAt)});
  const grant = {...key, runId:"secret", contract:"local", actor:"owner", owner:"owner", device:"one",
    generation:1, authorized:true, expiresAt:Date.now()+60000, open:true, kind:"user_input",
    requestId:"req", questionId:"q", version:"v1", text:"Which branch?", ...patch};
  const sent = [];
  const replies = createReplies({current:() => grant, lookup:() => null,
    async respondToUserInput(command) {
      sent.push(command);
      const {environmentId, input:{threadId,requestId,commandId}} = command;
      return {environmentId,threadId,requestId,commandId,accepted:true};
    }});
  const f = fixture(t,{replies,tripFor});
  f.panel.update([row],true);
  f.elements["#launch"].onclick();
  f.select();
  return {...f, grant, sent, replies, open: () => replies.open({...key,runId:"secret"})};
}
const spaces = {spaces:"  ", newline:"\n", crlf:"\r\n", tab:"\t", ideographic:"\u3000", bom:"\ufeff", nbsp:"\u00a0"};
const plain = {text:"Which branch?", questionId:"q", version:"v1", requestId:"req"};
const values = Object.entries(spaces).map(([name,pad]) =>
  [`outer ${name}`,field => [pad+plain[field],plain[field]+pad,pad+plain[field]+pad]]);
for (const [name,variants] of [...values,["a single character",() => ["1"]]])
for (const field of Object.keys(plain))
test(`a question with ${name} in ${field} is shown and answered unchanged`, async t => {
  for (const value of variants(field)) {
    const f = asking(t,{[field]:value});
    const shown = {...plain,[field]:value};
    assert.equal(f.elements["#reply"].hidden,false);
    assert.equal(f.elements["#prompt"].textContent,`質問（版 ${shown.version}） ${shown.text}`);
    const {innerHTML} = f.content;
    assert.ok(innerHTML.includes(`<p>${shown.text}</p>`));
    assert.ok(innerHTML.includes(`<code>${shown.questionId}</code>`));
    assert.ok(innerHTML.includes(`<code>${shown.version}</code>`));
    assert.equal(JSON.parse(f.open().identity)[field],value);
    f.elements.textarea.value = " main ";
    await f.elements["#send"].onclick();
    assert.match(f.elements["#result"].textContent,/受理しました/);
    assert.equal(f.sent.length,1);
    assert.equal(f.sent[0].input.requestId,shown.requestId);
    assert.deepEqual(f.sent[0].input.answers,{[shown.questionId]:" main "});
    f.panel.revoke();
    t.mock.timers.reset();
  }
});
test("a question that differs only in outer spaces is another question", t => {
  for (const [field,value] of [["text","  Which branch?  "],["questionId"," q"],["version","v1\n"]]) {
    const f = asking(t,{[field]:value});
    f.elements.textarea.value = "draft";
    f.panel.update([row],true);
    assert.equal(f.elements.textarea.value,"draft");
    f.grant[field] = value.trim();
    f.panel.update([row],true);
    assert.equal(f.elements["#reply"].hidden,false);
    assert.equal(f.elements.textarea.value,"");
    f.panel.revoke();
    t.mock.timers.reset();
  }
});
test("a question that is blank or not text is refused by both sides and leaves the panel readable", async t => {
  for (const blank of ["",...Object.values(spaces)," \t",Object.values(spaces).join(""),1,true,null,["x"]]) {
    for (const field of Object.keys(plain)) {
      const f = asking(t,{[field]:blank});
      assert.equal(f.open(),null);
      f.elements.textarea.value = "main";
      await f.elements["#send"].onclick?.();
      assert.equal(f.sent.length,0);
      assert.equal(f.elements["#reply"].hidden,true);
      assert.match(f.elements["#replyReason"].textContent,/返信できません/);
      assert.match(f.content.innerHTML,/実行中/);
      f.panel.revoke();
      t.mock.timers.reset();
    }
    const now = row.updatedAt, {rows:[shown]} = project(key,[row]);
    const {key:_, notes, ...session} = shown;
    const board = patch => readBoard({contract:"local", scope:{contract:"local",projects:["demo"]}, now,
      stale_after_seconds:60, sessions:[{...session, observed_at:now, ...patch}]}, id => id);
    const question = {open:true, id:"q", version:"v1", text:"x"};
    assert.deepEqual(board({question}).rows[0].question,question);
    for (const field of ["id","version","text"])
      assert.throws(() => board({question:{...question,[field]:blank}}),new RegExp(`question ${field}: expected text`));
    // Only the question may carry outer spaces. The names of the work stay strict.
    assert.throws(() => board({title:typeof blank === "string" ? blank+" x" : blank}),/title: expected text/);
  }
});

test("only a fresh host comparison of this run and revision can attest a return", t => {
  const now = Date.parse(row.updatedAt);
  t.mock.timers.enable({apis:["Date","setTimeout"], now});
  let override = {}, reads = 0;
  const {panel,elements,content} = fixture(t,{tripFor:b => {
    reads++;
    if (override === null) throw Error("private");
    return {...b,checkedAt:now,expiresAt:now+100,revisionChecked:true,outcome:"same",...override};
  }});
  panel.update([row],true);
  elements["#launch"].onclick();
  const trip = elements["#trip"];
  assert.equal(trip.textContent,"選択中の実行と版は離れる前の元画面と同じです");
  assert.doesNotMatch(content.innerHTML,/secret/);
  t.mock.timers.tick(100);
  assert.equal(trip.textContent,"実行と版を確認できません");
  for (const bad of [null,{runId:"other"},{projectId:"other"},{environmentId:"other"},{threadId:"other"},
    {updatedAt:"old"},{revisionChecked:1},{checkedAt:now+101},{checkedAt:now-60001},{expiresAt:"later"},{outcome:true}]) {
    override = bad && {expiresAt:now+200,...bad};
    panel.update([row],true);
    assert.equal(trip.textContent,"実行と版を確認できません");
  }
  override = {outcome:"changed",expiresAt:now+200};
  panel.update([row],true);
  assert.equal(trip.textContent,"離れる前の元画面から実行または版が変わりました");
  const before = reads;
  panel.update([],false);
  assert.equal(trip.textContent,"");
  panel.update([{...row,projectId:"other"}],true);
  assert.equal(reads,before);
  panel.revoke();
});

test("trip updates and reconnect do not submit or erase the current draft", t => {
  let outcome = "same";
  const f = asking(t,{},b => ({...b,outcome,revisionChecked:true,checkedAt:Date.now(),expiresAt:Date.now()+500}));
  f.elements.textarea.value = "draft";
  f.panel.update([],false);
  outcome = "changed";
  f.panel.update([row],true);
  f.select();
  assert.equal(f.elements["#trip"].textContent,"離れる前の元画面から実行または版が変わりました");
  assert.equal(f.elements.textarea.value,"draft");
  assert.deepEqual(f.sent,[]);
  f.panel.revoke();
});

test("switching runs suspends comparison until explicit selection, even across reconnect", t => {
  const now = Date.parse(row.updatedAt);
  t.mock.timers.enable({apis:["Date","setTimeout"],now});
  const next = {...row,latestRun:{...row.latestRun,runId:"next"}};
  let nested = false;
  const {panel,elements,select} = fixture(t,{tripFor:b => {
    if (nested) panel.update([row],true);
    return {...b,checkedAt:now,expiresAt:now+200,revisionChecked:true,outcome:"same"};
  }});
  panel.update([row],true);
  elements["#launch"].onclick();
  select();
  const trip = elements["#trip"];
  panel.update([next],true);
  assert.match(trip.textContent,/保留/);
  panel.update([],false);
  panel.update([next],true);
  assert.match(trip.textContent,/保留/);
  assert.equal(elements["#notice"].hidden,false);
  select();
  assert.equal(elements["#notice"].hidden,true);
  assert.match(trip.textContent,/元画面と同じ/);
  nested = true;
  panel.update([next],true);
  assert.match(trip.textContent,/保留/);
  panel.revoke();
});

test("comparison checks shell time independently from the 60 second limit", t => {
  const now = Date.parse(row.updatedAt)+100000;
  t.mock.timers.enable({apis:["Date","setTimeout"],now});
  let checkedAt = now-60000;
  const {panel,elements} = fixture(t,{tripFor:b => ({...b,checkedAt,
    expiresAt:now+100000,revisionChecked:true,outcome:"same"})});
  panel.update([row],true);
  elements["#launch"].onclick();
  const trip = elements["#trip"];
  assert.equal(trip.hidden,false);
  assert.match(trip.textContent,/元画面と同じ/);
  t.mock.timers.tick(1);
  assert.match(trip.textContent,/確認できません/);
  checkedAt = now-1;
  panel.update([{...row,updatedAt:new Date(now).toISOString()}],true);
  assert.match(trip.textContent,/確認できません/);
  checkedAt = now-0.5;
  panel.update([row],true);
  assert.match(trip.textContent,/確認できません/);
  panel.revoke();
  assert.equal(trip.hidden,true);
  assert.equal(trip.textContent,"");
});

test("departure comparison and switch notice agree across 140 transitions", t => {
  const now = Date.parse(row.updatedAt);
  t.mock.timers.enable({apis:["Date","setTimeout"],now});
  const next = {...row,latestRun:{...row.latestRun,runId:"B"}};
  for (const path of ["stay","switch","back","remount","select"])
  for (const outcome of ["same","changed","unknown","expired","nested","error","promise"])
  for (const state of ["open","reconnect","resume","lost"]) {
    const label = [path,outcome,state].join("/");
    let armed = false, calls = 0, resume, baseline;
    const page = {addEventListener(name,fn) { resume = fn; },
      removeEventListener(name,fn) { if (resume === fn) resume = null; }};
    let current = row;
    function host(b,origin) {
      baseline = origin;
      if (armed) {
        calls++;
        if (outcome === "nested") f.panel.update([current === row ? next : row],true);
        if (outcome === "error") throw Error("private");
        if (outcome === "promise") return Promise.reject(Error("private"));
      }
      return {...b,revisionChecked:true,checkedAt:now,expiresAt:now+(armed && outcome === "expired" ? 0 : 10),
        outcome:armed && ["same","changed","unknown"].includes(outcome) ? outcome : "same"};
    }
    function mount() {
      const view = fixture(t,{tripFor:host},page);
      view.panel.update([row],true);
      view.elements["#launch"].onclick();
      return view;
    }
    let f = mount();
    if (path === "remount") {
      f.panel.revoke();
      assert.equal(resume,null);
      f = mount();
    }
    if (["switch","back","select"].includes(path)) {
      current = next;
      f.panel.update([current],true);
      if (path === "back") { current = row; f.panel.update([row],true); }
      if (path === "select") f.select();
    }
    const trip = f.elements["#trip"], notice = f.elements["#notice"];
    if (state === "reconnect") f.panel.update([],false);
    if (state === "resume") {
      page.hidden = true;
      resume();
      assert.doesNotMatch(trip.textContent,/同じ/,label);
      page.hidden = false;
    }
    armed = true;
    if (state === "lost") f.panel.revoke();
    else if (state === "resume") resume();
    else f.panel.update([current],true);
    assert.equal(baseline,"before_departure",label);
    if (state === "lost") {
      assert.equal(f.host.removed,true,label);
      assert.equal(trip.textContent,"",label);
      assert.equal(calls,0,label);
    } else {
      const pending = path === "switch" || path === "back" || outcome === "nested";
      assert.equal(!notice.hidden,pending,label);
      assert.match(trip.textContent,pending ? /保留/ : outcome === "same" ? /元画面と同じ/ :
        outcome === "changed" ? /変わりました/ : /確認できません/,label);
      assert.doesNotMatch(trip.textContent,/private|secret/,label);
    }
    f.panel.revoke();
  }
});

test("a one millisecond record expires without triggering a polling loop", t => {
  t.mock.timers.enable({apis:["Date","setTimeout"],now:Date.parse(row.updatedAt)});
  let calls = 0;
  const f = fixture(t,{tripFor:b => {
    calls++;
    return {...b,checkedAt:Date.now(),expiresAt:Date.now()+1,outcome:"same",revisionChecked:true};
  }});
  f.panel.update([row],true);
  f.elements["#launch"].onclick();
  const initial = calls;
  t.mock.timers.tick(1);
  assert.match(f.elements["#trip"].textContent,/確認できません/);
  assert.equal(calls,initial);
  f.panel.revoke();
});

test("without a run there is no host comparison", t => {
  t.mock.timers.enable({apis:["Date","setTimeout"],now:Date.parse(row.updatedAt)});
  let calls = 0;
  const f = fixture(t,{tripFor:() => calls++});
  f.panel.update([{...row,latestRun:null}],true);
  assert.equal(calls,0);
  assert.match(f.elements["#trip"].textContent,/確認できません/);
  f.panel.revoke();
});
