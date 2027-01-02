import test from "node:test";
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {blockBoundary,followPanel} from "./subscription.mjs";
import {createReplies} from "./reply.mjs";
import {mountPanel} from "./panel.mjs";

// Exercise the actual assembly predicates and component effects without T3 or a browser.
const source = name => readFileSync(new URL(name,import.meta.url),"utf8");
const assembly = source("assemble.mjs").split("<Uncode route=")[1].split("/>")[0];
const key = {environmentId:"east",projectId:"p",threadId:"t"};
for (const via of ["B","C"]) test("route reconnect via "+via, t => {
  const f = fixture(t,{eventLogId:"A"});
  const {shell,target} = f.values;
  shell.sequence = 8;
  target.latestRun.status = "completed";
  f.frame();
  f.connection({phase:"offline",generation:1});
  f.connection({phase:"connected",generation:2});
  shell.commandHistory.synchronizedSession = f.values.session = {};
  shell.snapshot = {eventLogId:via};
  if (via === "C") {
    shell.sequence++;
    target.latestRun.status = "running";
    f.frame();
    assert.equal(f.elements["#content"].innerHTML,"");
    return;
  }
  Object.assign(shell,{generation:2,sequence:1});
  target.latestRun = {runId:"second",status:"running"};
  f.frame();
  assert.match(f.elements["#content"].innerHTML,/実行中/);
  Object.assign(shell,{snapshot:{eventLogId:"A"},generation:3,sequence:8});
  target.latestRun = {runId:"first",status:"completed"};
  f.frame();
  assert.match(f.elements["#content"].innerHTML,/完了/);
});

for (const flag of [{loadFailure:true},{serverThreadShell:{deletedAt:"now"}}])
test("route seals on "+Object.keys(flag)[0], t => {
  const f = fixture(t,{eventLogId:"A"});
  f.render(flag);
  f.render();
  assert.equal(f.mounted(),0);
});

function replyRoute(t, patch={}, attached=true) {
  const now = Date.parse("2026-01-01T00:00:00Z");
  t.mock.timers.enable({apis:["Date","setTimeout"],now});
  const grant = {...key,runId:"first",contract:"test",authorized:true,owner:"a",actor:"a",device:"one",
    generation:1,expiresAt:now+120000,kind:"user_input",requestId:"r",questionId:"q",version:"1",
    text:"Private prompt",open:true,...patch};
  const sent = [], checked = [];
  const transport = {};
  let receipt;
  const replies = createReplies({
    current:()=>grant,
    async respondToUserInput({environmentId,input}) {
      sent.push(input);
      const {commandId,requestId,threadId} = input;
      receipt = {commandId,requestId,threadId,environmentId,accepted:true};
      if (transport.gate) await transport.gate.promise;
      throw Error("lost");
    },
    async lookup(id) {
      checked.push(id);
      if (transport.lookup) {
        await transport.lookup.promise;
        return receipt;
      }
      return checked.length === 1 ? null : receipt;
    },
  });
  const f = fixture(t,{eventLogId:"A"},{replies:attached ? replies : null});
  const e = f.elements;
  const select = detail => e["#content"].onclick({preventDefault(){},
    target:{closest:()=>({classList:{contains:()=>detail}})}});
  e["#launch"].onclick();
  assert.ok(!e["#reply"] || e["#reply"].hidden);
  select(true);
  return {...f,e,grant,sent,checked,select,replies,transport};
}

test("route detail shares the host operation across navigation and lost acknowledgement", async t => {
  const {e,sent,checked,select,render,replies} = replyRoute(t);
  assert.equal(e["#reply"].hidden,false);
  e.textarea.value = "answer";
  select(false);
  assert.equal(e["#reply"].hidden,true);
  select(true);
  assert.equal(e.textarea.value,"answer");
  const send = e["#send"];
  await Promise.all([send.onclick(),send.onclick()]);
  assert.equal(sent.length,1);
  assert.deepEqual(sent[0].answers,{q:"answer"});
  assert.deepEqual(checked,[sent[0].commandId]);
  render({background:true,replies});
  render({replies});
  e["#launch"].onclick();
  select(true);
  assert.equal(e["#send"].textContent,"受理を照会");
  await e["#send"].onclick();
  assert.deepEqual(checked,[sent[0].commandId,sent[0].commandId]);
  assert.match(e["#result"].textContent,/受理しました/);
  assert.equal(e["#send"].disabled,true);
  await e["#send"].onclick();
  assert.equal(sent.length,1);
});

for (const change of [{version:"2"},{questionId:"other"}])
test("route rejects the previous draft and send on "+Object.keys(change), async t => {
  const {e,grant,sent,frame,values} = replyRoute(t);
  e.textarea.value = "old";
  Object.assign(grant,change);
  await e["#send"].onclick();
  assert.equal(sent.length,0);
  values.shell.sequence++;
  frame();
  assert.equal(e.textarea.value,"");
  assert.equal(e["#reply"].hidden,false);
  assert.equal(e["#send"].disabled,false);
});

for (const patch of [null,{actor:""},{authorized:false},{expiresAt:0}])
test("route explains unavailable replies "+JSON.stringify(patch), t => {
  const {e,sent} = replyRoute(t,patch,!!patch);
  assert.ok(!e["#reply"] || e["#reply"].hidden);
  assert.equal(e["#replyReason"].hidden,false);
  assert.match(e["#replyReason"].textContent,/認証|権限/);
  assert.doesNotMatch(e["#content"].innerHTML,/Private prompt/);
  assert.equal(sent.length,0);
});

test("route disconnect keeps the unsent draft and the age warning leaves it editable", async t => {
  const {e,render,replies,sent} = replyRoute(t);
  e.textarea.value = "draft";
  render({replies,environmentUnreachable:true});
  assert.equal(e["#reply"].hidden,true);
  assert.match(e["#notice"].textContent,/接続/);
  await e["#send"].onclick();
  render({replies});
  assert.equal(e.textarea.value,"draft");
  t.mock.timers.tick(60001);
  assert.match(e["#content"].innerHTML,/観測が古く/);
  assert.equal(e["#reply"].hidden,false);
  assert.equal(e.textarea.value,"draft");
  assert.equal(sent.length,0);
});

test("route checks the current question when returning to detail without a shell change", t => {
  const {e,grant,select} = replyRoute(t);
  e.textarea.value = "discard";
  select(false);
  Object.assign(grant,{questionId:"new",text:"Replacement"});
  select(true);
  assert.equal(e.textarea.value,"");
  assert.match(e["#prompt"].textContent,/Replacement/);
  assert.doesNotMatch(e["#content"].innerHTML,/Private prompt/);
});

test("route drops the old editor when the reply host is withdrawn", async t => {
  const {e,render,sent} = replyRoute(t);
  const click = e["#send"].onclick;
  e.textarea.value = "private";
  render({replies:null});
  assert.equal(e.textarea.value,"");
  await click();
  assert.equal(sent.length,0);
  assert.doesNotMatch(e["#content"].innerHTML,/Private prompt/);
});

test("route expires the grant before the observation, without further shell updates", async t => {
  const {e,sent} = replyRoute(t,{expiresAt:Date.parse("2026-01-01T00:00:02Z")});
  e.textarea.value = "private";
  t.mock.timers.tick(2000);
  assert.equal(e.textarea.value,"");
  assert.equal(e["#reply"].hidden,true);
  assert.match(e["#replyReason"].textContent,/権限/);
  await e["#send"].onclick();
  assert.equal(sent.length,0);
});

test("route checks grant expiration at the click even if the timer has not run", async t => {
  const {e,sent} = replyRoute(t);
  e.textarea.value = "private";
  t.mock.timers.setTime(Date.now()+120000);
  await e["#send"].onclick();
  assert.equal(sent.length,0);
  assert.equal(e["#reply"].hidden,true);
  assert.match(e["#replyReason"].textContent,/権限/);
});

for (const changed of [false,true])
test("fresh observation recovers only the same authorized draft, changed="+changed, t => {
  const {e,values,frame,grant} = replyRoute(t);
  e.textarea.value = "draft";
  t.mock.timers.tick(60001);
  assert.equal(e.textarea.value,"draft");
  assert.equal(e["#reply"].hidden,false);
  if (changed) grant.version = "2";
  values.shell.sequence++;
  values.target.updatedAt = new Date().toISOString();
  frame();
  assert.equal(e["#reply"].hidden,false);
  assert.equal(e.textarea.value,changed ? "" : "draft");
});

// Every path ends in a live shell. The question grant is independent of the thread timestamp.
for (const path of ["live","offline","synchronizing","offline-sync","missing"])
for (const age of ["recent","old","future","unknown"])
for (const state of ["draft","pending","unknown","accepted"])
test("reply recovery "+[path,age,state].join("/"), async t => {
  const {e,sent,checked,render,replies,values,frame,grant,transport} = replyRoute(t);
  const send = e["#send"], editor = e["#reply"];
  e.textarea.value = "draft";
  let pending;
  if (state === "pending") {
    transport.gate = Promise.withResolvers();
    pending = send.onclick();
  } else if (state !== "draft") {
    await send.onclick();
    if (state === "accepted") {
      await send.onclick();
      grant.open = false;
    }
  }
  const {shell,target} = values;
  if (path.startsWith("offline")) {
    render({replies,environmentUnreachable:true});
    assert.match(e["#notice"].textContent,/接続/);
    assert.equal(editor.hidden,true);
  }
  if (path.includes("sync")) shell.status = "synchronizing";
  if (path === "missing") {
    values.target = undefined;
    shell.sequence++;
  }
  if (path.startsWith("offline")) render({replies});
  else if (path !== "live") frame();
  if (path.includes("sync") || path === "missing") {
    assert.equal(editor.hidden,true);
    assert.equal(e.textarea.value,"");
    assert.match(e["#notice"].textContent,/概要/);
    await send.onclick();
  }
  values.target = target;
  shell.status = "live";
  shell.sequence++;
  if (age === "old") t.mock.timers.tick(60001);
  if (age === "future") target.updatedAt = new Date(Date.now()+1000).toISOString();
  if (age === "unknown") target.updatedAt = null;
  frame();
  if (age === "old") assert.match(e["#content"].innerHTML,/観測が古く/);
  if (state === "draft") {
    if (age === "future" || age === "unknown") {
      assert.equal(editor.hidden,true);
      assert.match(e["#replyReason"].textContent,/観測/);
      await send.onclick();
      assert.equal(sent.length,0);
      return;
    }
    assert.equal(editor.hidden,false);
    assert.equal(e.textarea.value,"draft");
    await send.onclick();
  } else if (pending) {
    assert.equal(send.disabled,true);
    transport.gate.resolve();
    await pending;
  }
  assert.equal(editor.hidden,false);
  if (state !== "accepted") {
    assert.match(e["#result"].textContent,/未確認/);
    assert.equal(send.textContent,"受理を照会");
    await send.onclick();
  }
  assert.match(e["#result"].textContent,/受理しました/);
  assert.equal(send.disabled,true);
  assert.equal(sent.length,1);
  assert.deepEqual(checked,[sent[0].commandId,sent[0].commandId]);
});

test("old observation still respects grant expiry and a stop request explains the block", t => {
  const {e,values,frame} = replyRoute(t);
  t.mock.timers.tick(60001);
  assert.equal(e["#reply"].hidden,false);
  t.mock.timers.tick(59999);
  assert.equal(e["#reply"].hidden,true);
  assert.match(e["#replyReason"].textContent,/権限/);
  values.target.source = {latestRunId:"first",latestRunStopRequested:true};
  values.shell.sequence++;
  frame();
  assert.match(e["#replyReason"].textContent,/停止/);
});

test("automatic lookup can finish after the view reconnects", async t => {
  const {e,transport,render,replies,sent,checked} = replyRoute(t);
  transport.lookup = Promise.withResolvers();
  e.textarea.value = "draft";
  const sending = e["#send"].onclick();
  await Promise.resolve();
  assert.equal(checked.length,1);
  render({replies,environmentUnreachable:true});
  render({replies});
  transport.lookup.resolve();
  await sending;
  assert.match(e["#result"].textContent,/受理しました/);
  assert.deepEqual(checked,[sent[0].commandId]);
  assert.equal(sent.length,1);
});

for (const patch of [{actor:"other",owner:"other"},{device:"other"},{generation:2},
  {requestId:"new"},{questionId:"new"},{version:"2"},{runId:"other"},{authorized:false}])
test("sync and a missing row never transfer a draft across "+Object.keys(patch), t => {
  const {e,values,frame,grant} = replyRoute(t);
  e.textarea.value = "private";
  values.shell.status = "cached";
  frame();
  values.shell.status = "synchronizing";
  frame();
  values.shell.status = "live";
  const target = values.target;
  values.target = undefined;
  values.shell.sequence++;
  frame();
  const original = {...grant};
  Object.assign(grant,patch);
  target.latestRun.runId = grant.runId;
  values.target = target;
  values.shell.sequence++;
  frame();
  assert.equal(e.textarea.value,"");
  if (patch.authorized === false) {
    assert.equal(e["#reply"].hidden,true);
    assert.match(e["#replyReason"].textContent,/権限/);
    assert.doesNotMatch(e["#content"].innerHTML,/Private prompt/);
  }
  // A later return to the original identity cannot resurrect the rejected draft.
  Object.assign(grant,original);
  target.latestRun.runId = grant.runId;
  values.shell.sequence++;
  frame();
  assert.equal(e.textarea.value,"");
});

// None of these notifications proves that the question or its owner changed.
// Exercise every ordered pair, including a repeated notification, on both routes.
const interruptions = ["cached","history","session","synchronizing","missing"];
for (const reconnect of [false,true])
for (const first of interruptions)
for (const second of interruptions)
test("draft during shell recovery "+[reconnect,first,second].join("/"), t => {
  const {e,values,connection,frame,sent} = replyRoute(t);
  const {shell,target} = values;
  const session = reconnect ? {} : values.session;
  e.textarea.value = "private";
  if (reconnect) connection({phase:"offline",generation:1});
  function notify(kind, connect = false) {
    shell.status = ["cached","synchronizing"].includes(kind) ? kind : "live";
    values.session = kind === "session" ? undefined : session;
    shell.commandHistory.synchronizedSession = kind === "history" ? {} : session;
    values.target = kind === "missing" ? undefined : target;
    if (kind === "missing") shell.sequence++;
    if (connect) connection({phase:"connected",generation:2});
    else frame();
    assert.equal(e.textarea.value,"");
    assert.equal(e["#reply"].hidden,true);
    assert.equal(e["#content"].innerHTML,"");
  }
  notify(first,reconnect);
  notify(second);
  if (second !== "synchronizing") notify("synchronizing");
  shell.status = "live";
  if ([first,second].includes("missing")) shell.sequence++;
  frame();
  assert.equal(e["#reply"].hidden,false);
  assert.equal(e.textarea.value,"private");
  assert.equal(sent.length,0);
});

test("a future timestamp becomes usable only after checking the grant again", t => {
  const {e,values,frame,grant} = replyRoute(t);
  e.textarea.value = "private";
  values.target.updatedAt = new Date(Date.now()+1000).toISOString();
  values.shell.sequence++;
  frame();
  assert.equal(e["#reply"].hidden,true);
  grant.version = "2";
  t.mock.timers.tick(1000);
  assert.equal(e["#reply"].hidden,false);
  assert.equal(e.textarea.value,"");
  assert.match(e["#prompt"].textContent,/版 2/);
});

function fixture(t, snapshot, initial) {
  const elements = {};
  const root = {querySelector:name => elements[name] ??= {scrollTop:0,focus(){},
    querySelector:name => root.querySelector(name), replaceChildren(){this.innerHTML="";},
    toggleAttribute(_,flag){this.open=flag;},showModal(){this.open=true;},close(){this.open=false;}}};
  let mounted = 0, watched = 0;
  globalThis.document = {body:{append(){mounted++;}},createElement:() =>
    ({attachShadow:()=>root,remove(){mounted--;}})};
  const slots = [];
  let index, connection, frame;
  function useLayoutEffect(effect,deps) {
    const i = index++, old = slots[i];
    if (old && deps && deps.every((v,n) => v === old.deps[n])) return;
    old?.cleanup?.();
    slots[i] = {deps,cleanup:effect()};
  }
  t.after(() => { for (const slot of slots) slot.cleanup?.(); delete globalThis.document; });
  const values = {connection:{value:{phase:"connected",generation:1}},
    shell:{status:"live",generation:1,sequence:1,snapshot},
    target:{...key,id:"t",updatedAt:"2026-01-01T00:00:00Z",latestRun:{runId:"first",status:"running"}}};
  values.session = {};
  values.shell.commandHistory = {synchronizedSession:values.session};
  const get = atom => atom === "session" ? {value:[values.connection.value,values.session]} :
    typeof atom === "function" ? atom(get) : values[atom];
  const bindings = {key,blockBoundary,followPanel,mountPanel,useLayoutEffect,
    environmentConnectionAtom:()=>"session",connectionAtomRuntime:{},Option:{getOrUndefined:x=>x},
    useRef:value => slots[index++] ??= {current:value},
    Atom:{make:fn=>fn},AsyncResult:{isInitial:()=>false,isSuccess:()=>true},
    environmentCatalog:{stateAtom:()=>"connection"},environmentShell:{stateValueAtom:()=>"shell"},
    environmentThreadShells:{threadShellAtom:()=>"target"},shellSnapshotSequence:s=>s.sequence,
    appAtomRegistry:{get,subscribe(atom,notify) {
      const send = () => notify(get(atom));
      if (atom === "connection") connection = send;
      else { watched++; frame = send; }
      send();
      return () => {};
    }}};
  const component = Function(...Object.keys(bindings),
    source("Uncode.jsx").replace(/^import .*;$/gm,"").replace("export function","return function"))(...Object.values(bindings));
  function render(patch={}) {
    const flags = {background:false,navigating:false,poppedOut:false,hiddenByTagFilter:false,
      environmentUnreachable:false,offShellBlocked:false,draftThread:null,serverThreadDraftId:null,
      loadFailure:null,serverThreadShell:values.target,...patch};
    const props = {route:key,replies:flags.replies,tripFor:flags.tripFor};
    for (const [,name,expr] of assembly.matchAll(/(\w+)=\{([^}]+)\}/g))
      props[name] = Function(...Object.keys(flags),"return ("+expr+")")(...Object.values(flags));
    index=0;
    component(props);
    return props.failure;
  }
  render(initial);
  return {render,elements,values,frame:()=>frame(),mounted:()=>mounted,watched:()=>watched,
    connection(value){ values.connection={value}; connection(); }};
}

for (const hide of ["initial","background","navigating","active"])
for (const reason of ["deleted","failure"])
for (const via of (hide === "initial" ? [false] : [false,true]))
test("route boundary "+JSON.stringify({hide,reason,via}), t => {
  const failure = reason === "deleted" ? {serverThreadShell:{deletedAt:"now"}} : {loadFailure:true};
  const f = fixture(t,{eventLogId:"A"},hide === "initial" ? failure : undefined);
  const {shell,target} = f.values;
  if (hide !== "initial") {
    if (via) {
      Object.assign(shell,{snapshot:{eventLogId:"B"},generation:2});
      target.latestRun = {runId:"second",status:"running"};
      f.frame();
    }
    const flags = hide === "active" ? {} : {[hide]:true};
    if (hide !== "active") f.render(flags);
    f.render({...flags,...failure});
  }
  f.render();
  assert.equal(f.mounted(),0);
  f.values.connection.value = {phase:"connected",generation:2};
  shell.commandHistory.synchronizedSession = f.values.session = {};
  Object.assign(shell,{snapshot:{eventLogId:"A"},generation:3});
  target.latestRun = {runId:"first",status:"running"};
  f.render();
  assert.equal(f.mounted(),1);
  assert.equal(f.elements["#content"].innerHTML,"");
  shell.sequence++;
  f.frame();
  assert.match(f.elements["#content"].innerHTML,/実行中/);
});

for (const flag of ["environmentUnreachable","offShellBlocked"]) test(flag+" keeps the panel and detects run switch", t => {
  const f = fixture(t);
  f.elements["#launch"].onclick();
  f.elements["#content"].onclick({preventDefault(){},target:{closest:()=>({classList:{contains:()=>true}})}});
  f.render({[flag]:true});
  assert.equal(f.mounted(),1);
  assert.equal(f.elements["#content"].innerHTML,"");
  assert.match(f.elements["#notice"].textContent,/接続/);
  f.values.shell.sequence++;
  f.values.target.latestRun.runId="next";
  f.frame();
  assert.equal(f.elements["#content"].innerHTML,"");
  f.render();
  assert.match(f.elements["#notice"].textContent,/実行が切り替わり/);
  assert.equal(f.elements.article.open,false);
});

for (const flag of ["environmentUnreachable","offShellBlocked"]) test(flag+" can resume an unchanged live snapshot", t => {
  const f = fixture(t);
  f.render({[flag]:true});
  f.render();
  assert.equal(f.watched(),2);
  assert.match(f.elements["#content"].innerHTML,/実行中/);
  assert.equal(f.elements["#notice"].hidden,true);
});

for (const failure of [null,{phase:"blocked",generation:1,lastFailure:{reason:"authentication"}}]) {
  for (const hide of [false,true]) test(`connection unavailable (${failure?.phase ?? "null"}) recovers only above both boundaries, hide=${hide}`, t => {
    const f = fixture(t);
    f.connection(failure);
    f.render();
    assert.equal(f.mounted(),0);
    if (hide) f.render({background:true});
    f.values.connection.value={phase:"connected",generation:1};
    f.render();
    assert.equal(f.mounted(),0);
    assert.equal(f.watched(),1);
    f.values.connection.value.generation=2;
    f.render();
    assert.equal(f.mounted(),1);
    assert.equal(f.watched(),2);
    assert.equal(f.elements["#content"].innerHTML,"");
    f.values.shell.sequence++;
    f.frame();
    assert.match(f.elements["#content"].innerHTML,/実行中/);
  });
}

test("authentication failure retires the failing generation even when it is newer", t => {
  const f = fixture(t);
  f.connection({phase:"blocked",generation:2,lastFailure:{reason:"authentication"}});
  f.values.connection.value={phase:"connected",generation:2};
  f.render();
  assert.equal(f.mounted(),0);
  f.values.connection.value.generation=3;
  f.values.shell.sequence++;
  f.render();
  assert.match(f.elements["#content"].innerHTML,/実行中/);
});

for (const generation of [1,2]) test("wake synchronizes unchanged shell generation "+generation, t => {
  const f = fixture(t,{eventLogId:"L"});
  f.values.shell.status="synchronizing";
  f.values.shell.commandHistory.synchronizedSession=undefined;
  f.frame();
  assert.equal(f.elements["#content"].innerHTML,"");
  f.values.shell.generation=generation;
  f.values.shell.status="live";
  f.values.shell.commandHistory.synchronizedSession=f.values.session;
  f.frame();
  assert.match(f.elements["#content"].innerHTML,/実行中/);
  f.values.shell.status="cached";
  f.frame();
  f.values.shell.status="live";
  f.frame();
  assert.equal(f.elements["#content"].innerHTML,"");
});

test("a batched rewind cannot revive a completed run through an unrelated update", t => {
  const f = fixture(t,{eventLogId:"L"});
  const {shell,target} = f.values;
  target.latestRun.status="completed";
  shell.sequence=2;
  f.frame();
  assert.match(f.elements["#content"].innerHTML,/完了/);
  shell.generation=2;
  shell.commandHistory.rewind={generation:2,bootstrap:false,session:f.values.session};
  shell.sequence=3;
  target.latestRun.status="running";
  f.frame();
  assert.equal(f.elements["#content"].innerHTML,"");
  f.connection({phase:"offline",generation:1});
  f.connection({phase:"connected",generation:2});
  f.values.session={};
  shell.commandHistory.synchronizedSession=f.values.session;
  shell.sequence++;
  f.frame();
  assert.equal(f.elements["#content"].innerHTML,"");
  shell.generation++;
  target.latestRun.status="completed";
  f.frame();
  assert.match(f.elements["#content"].innerHTML,/完了/);
});

test("reconnect can first observe a live bootstrap at the held cursor and then advance", t => {
  const f = fixture(t,{eventLogId:"L"});
  const {shell,target} = f.values;
  shell.sequence=5;
  f.frame();
  assert.match(f.elements["#content"].innerHTML,/実行中/);
  f.connection({phase:"offline",generation:1});
  assert.equal(f.elements["#content"].innerHTML,"");
  // Shell synchronization finished before the connection announced readiness.
  f.values.session={};
  shell.generation=2;
  shell.commandHistory={synchronizedSession:f.values.session,rewind:{generation:2,bootstrap:true}};
  f.connection({phase:"connected",generation:2});
  assert.match(f.elements["#content"].innerHTML,/実行中/);
  shell.sequence=6;
  target.latestRun.status="completed";
  f.frame();
  assert.match(f.elements["#content"].innerHTML,/完了/);
});

for (const bootstrap of [true,false]) test("HTTP catch-up before the marker, bootstrap="+bootstrap, t => {
  const f = fixture(t,{eventLogId:"L"});
  const {shell} = f.values;
  shell.status="synchronizing";
  shell.generation=2;
  shell.sequence=0;
  shell.commandHistory.rewind={generation:2,bootstrap};
  f.frame();
  assert.equal(f.elements["#content"].innerHTML,"");
  shell.status="live";
  shell.sequence=1;
  f.frame();
  assert.match(f.elements["#content"].innerHTML,/実行中/);
  shell.sequence++;
  f.frame();
  assert.match(f.elements["#content"].innerHTML,/実行中/);
});

test("a completion marker alone cannot refresh a stale HTTP row on reconnect", t => {
  const f = fixture(t,{eventLogId:"L"});
  const {shell,target} = f.values;
  shell.sequence=5;
  target.latestRun.status="completed";
  f.frame();
  assert.match(f.elements["#content"].innerHTML,/完了/);
  f.connection({phase:"offline",generation:1});
  f.values.session={};
  shell.status="synchronizing";
  shell.generation=2;
  shell.sequence=1;
  shell.commandHistory={rewind:{generation:2,bootstrap:true}};
  target.latestRun.status="running";
  f.connection({phase:"connected",generation:2});
  shell.status="live";
  shell.sequence=6;
  shell.commandHistory.synchronizedSession=f.values.session;
  f.frame();
  assert.equal(f.elements["#content"].innerHTML,"");
});

test("a contradictory HTTP refresh cannot unseal a rewound generation", t => {
  const f = fixture(t,{eventLogId:"L"});
  const {shell,target} = f.values;
  shell.generation=2;
  shell.status="synchronizing";
  shell.commandHistory.rewind={generation:2,bootstrap:false};
  f.frame();
  shell.status="live";
  target.latestRun.status="failed";
  f.frame();
  assert.equal(f.elements["#content"].innerHTML,"");
  shell.sequence++;
  f.frame();
  assert.equal(f.elements["#content"].innerHTML,"");
});

test("a subscription failure needs a fresh synchronization at the unchanged cursor", t => {
  const f = fixture(t,{eventLogId:"L"});
  for (const status of ["cached","synchronizing"]) {
    f.values.shell.status=status;
    f.frame();
    assert.equal(f.elements["#content"].innerHTML,"");
  }
  f.values.shell.status="live";
  f.frame();
  assert.match(f.elements["#content"].innerHTML,/実行中/);
});

test("route visibility changes cannot bypass revocation; a new connection can reopen", t => {
  const f = fixture(t);
  f.connection({phase:"blocked",generation:1,lastFailure:{failureCause:"session_revoked"}});
  assert.equal(f.mounted(),0);
  f.render({background:true});
  f.values.connection.value={phase:"connected",generation:1};
  f.render();
  assert.equal(f.watched(),1);
  assert.equal(f.mounted(),0);
  f.values.connection.value.generation=2;
  f.render();
  assert.equal(f.mounted(),1);
  assert.equal(f.elements["#content"].innerHTML,"");
  f.values.shell.generation=2;
  f.frame();
  assert.match(f.elements["#content"].innerHTML,/実行中/);
});

for (const failure of [null,{phase:"blocked",generation:1,lastFailure:{failureCause:"session_revoked"}}])
test("remount retains the ledger after "+(failure ? "revocation" : "connection loss"), t => {
  const f = fixture(t,{eventLogId:"L"});
  f.values.shell.status="synchronizing";
  f.frame();
  f.connection(failure);
  f.frame();
  assert.equal(f.mounted(),0);
  f.values.connection.value={phase:"connected",generation:2};
  f.values.session={};
  f.values.shell.commandHistory.synchronizedSession=f.values.session;
  f.values.shell.status="live";
  f.values.shell.generation=2;
  f.values.shell.sequence=0;
  f.render();
  assert.equal(f.mounted(),1);
  assert.equal(f.elements["#content"].innerHTML,"");
  f.values.shell.generation=3;
  f.values.shell.sequence=2;
  f.frame();
  assert.match(f.elements["#content"].innerHTML,/実行中/);
});

test("only the current synchronized session can resume the same snapshot after restart", t => {
  const f = fixture(t);
  const original = f.values.session;
  for (const generation of [2,3]) {
    f.connection({phase:"offline",generation:generation-1});
    f.connection({phase:"connected",generation});
    assert.equal(f.elements["#content"].innerHTML,"");
    f.values.session = {};
    f.frame();
    assert.equal(f.elements["#content"].innerHTML,"");
    f.values.shell.commandHistory.synchronizedSession = original;
    f.frame();
    assert.equal(f.elements["#content"].innerHTML,"");
    f.values.shell.commandHistory.synchronizedSession = f.values.session;
    f.frame();
    assert.match(f.elements["#content"].innerHTML,/実行中/);
  }
});

for (const path of ["ledger","navigation","connected"]) for (const marked of [false,true]) {
  test(`completed run survives ${path}, rewind=${marked}`, t => {
    const f = fixture(t,{eventLogId:"A"});
    const {shell,target} = f.values;
    shell.sequence = 8;
    target.latestRun.status = "completed";
    f.frame();
    assert.match(f.elements["#content"].innerHTML,/完了/);
    f.elements["#launch"].onclick();
    f.elements["#content"].onclick({preventDefault(){},target:{closest:()=>({classList:{contains:()=>true}})}});
    if (path === "ledger") {
      Object.assign(shell,{snapshot:{eventLogId:"B"},generation:2,sequence:1});
      target.latestRun = {runId:"second",status:"running"};
      f.frame();
      assert.match(f.elements["#content"].innerHTML,/実行中/);
      assert.equal(f.elements.article.open,false);
    }
    if (path === "navigation") f.render({background:true});
    Object.assign(shell,{snapshot:{eventLogId:"A"},generation:3,sequence:4});
    if (marked) shell.commandHistory.rewind = {generation:3,bootstrap:true};
    target.latestRun = {runId:"first",status:"running"};
    if (path === "navigation") f.render();
    else f.frame();
    assert.equal(f.elements["#content"].innerHTML,"");
    if (path !== "connected") assert.match(f.elements["#notice"].textContent,/未確認/);
    shell.sequence = 9;
    f.frame();
    assert.equal(f.elements["#content"].innerHTML,"");
    shell.generation++;
    target.latestRun.status = "completed";
    f.frame();
    assert.match(f.elements["#content"].innerHTML,/完了/);
  });
}

test("a hidden route records a newly selected ledger at failure", t => {
  const f = fixture(t,{eventLogId:"A"});
  f.render({background:true});
  const {shell} = f.values;
  Object.assign(shell,{snapshot:{eventLogId:"B"},generation:2,sequence:4});
  f.render({background:true,loadFailure:true});
  f.values.connection.value = {phase:"connected",generation:2};
  shell.commandHistory.synchronizedSession = f.values.session = {};
  f.render();
  assert.equal(f.elements["#content"].innerHTML,"");
  shell.sequence++;
  f.frame();
  assert.match(f.elements["#content"].innerHTML,/実行中/);
  Object.assign(shell,{snapshot:{eventLogId:"A"},generation:3,sequence:1});
  f.frame();
  assert.equal(f.elements["#content"].innerHTML,"");
});

test("ordinary navigation and a fresh page load can read the current snapshot", t => {
  const f = fixture(t);
  f.render({navigating:true});
  assert.equal(f.mounted(),0);
  f.render();
  assert.equal(f.mounted(),1);
  assert.match(f.elements["#content"].innerHTML,/実行中/);
  f.render({background:true});
  const reload = fixture(t);
  assert.equal(reload.mounted(),1);
  assert.match(reload.elements["#content"].innerHTML,/実行中/);
});

test("detail failure after a synchronized missing row blocks the current cursor", t => {
  const f = fixture(t,{eventLogId:"A"});
  const {shell,target} = f.values;
  shell.status = "synchronizing";
  f.frame();
  shell.status = "live";
  shell.sequence++;
  f.values.target = undefined;
  f.frame();
  assert.equal(f.elements["#content"].innerHTML,"");
  assert.equal(f.render({loadFailure:true}),"connection-unavailable");
  assert.equal(f.mounted(),0);
  f.values.target = target;
  f.render();
  assert.equal(f.mounted(),0);
  f.values.connection.value = {phase:"connected",generation:2};
  shell.commandHistory.synchronizedSession = f.values.session = {};
  f.render();
  assert.equal(f.mounted(),1);
  assert.equal(f.elements["#content"].innerHTML,"");
  shell.sequence++;
  f.frame();
  assert.match(f.elements["#content"].innerHTML,/実行中/);
});

test("route attaches and replaces the optional comparison host", t => {
  const f = fixture(t,{eventLogId:"A"});
  assert.equal(f.elements["#trip"],undefined);
  const host = outcome => b => ({...b,outcome,revisionChecked:true,
    checkedAt:Date.now(),expiresAt:Date.now()+10000});
  f.render({tripFor:host("same")});
  assert.match(f.elements["#trip"].textContent,/元画面と同じ/);
  f.render({tripFor:host("changed")});
  assert.match(f.elements["#trip"].textContent,/変わりました/);
});
