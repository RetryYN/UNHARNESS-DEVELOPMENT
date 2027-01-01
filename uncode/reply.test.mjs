import test from "node:test";
import assert from "node:assert/strict";
import {followPanel} from "./subscription.mjs";
import {createReplies} from "./reply.mjs";
import {mountPanel, project} from "./panel.mjs";
import {readBoard, render} from "./view.mjs";
import {readFileSync} from "node:fs";

const route = {environmentId:"east", projectId:"p", threadId:"thread"};
const target = {...route, runId:"run"};
const row = {...route, id:"thread", updatedAt:new Date().toISOString(),
  latestRun:{runId:"run",status:"running"}};
function fixture() {
  const grant = {...target,contract:"demo",actor:"owner",owner:"owner",device:"one",
    generation:1, authorized:true, expiresAt:Date.now()+60000, open:true, kind:"user_input",
    requestId:"req", questionId:"q", version:"v1", text:"Which branch?"};
  const sent = [], checked = [], accepted = new Map();
  const f = {grant,sent,checked,accepted};
  f.replies = createReplies({
    // A real host answers for the asked target. perThread models one question per thread.
    current:asked => f.perThread ? {...grant,threadId:asked.threadId} : grant,
    async respondToUserInput(command) {
      sent.push(command);
      const {environmentId,input:{threadId,requestId,commandId}} = command;
      const receipt = {commandId,environmentId,threadId,requestId,accepted:true};
      if (!f.drop) accepted.set(commandId,receipt);
      if (f.pending) await f.pending;
      if (f.lost || f.drop) throw Error("private");
      return receipt;
    },
    lookup(commandId) {
      checked.push(commandId);
      return f.offline ? null : accepted.get(commandId);
    },
  });
  return f;
}

test("two views reserve the same question once before dispatch, without blocking another thread", async () => {
  const f = fixture();
  const a = f.replies.open(target), b = f.replies.open(target);
  const gate = Promise.withResolvers();
  f.pending = gate.promise;
  const pending = a.submit("main");
  assert.equal(await b.submit("different"), "denied");
  assert.equal(await b.submit("main"), "accepted");
  assert.equal(f.sent.length,1);
  const {commandId} = f.sent[0].input;
  assert.ok(commandId);
  assert.deepEqual(f.sent[0], {environmentId:"east",input:{commandId,threadId:"thread",
    requestId:"req",answers:{q:"main"}}});
  f.pending = null;
  f.grant.threadId = "other";
  assert.equal(await f.replies.open({...target,threadId:"other"}).submit("next"), "accepted");
  f.grant.threadId = "thread";
  gate.resolve();
  assert.equal(await pending, "accepted");
  assert.equal(await a.submit("main"), "accepted");
  assert.equal(f.accepted.size,2);
  assert.equal(f.sent.length,2);
});

test("only the authenticated owner on the current device, grant, run and open version can answer", async () => {
  for (const change of [{authorized:false},{actor:"other"},{owner:"other"},{device:"other"},
    {generation:2},{expiresAt:0},{open:false},{version:"v2"},{requestId:"other"},
    {questionId:"other"},{kind:"approval"},{text:"changed"},{contract:"other"},
    {projectId:"other"},{threadId:"other"},{environmentId:"west"},{runId:"other"}]) {
    const f = fixture(), view = f.replies.open(target);
    Object.assign(f.grant,change);
    assert.equal(await view.submit("answer"),"denied",JSON.stringify(change));
    assert.equal(f.sent.length,0);
  }
  const f = fixture();
  assert.equal(f.replies.open({...target,projectId:"other"}),null);
  assert.equal(await f.replies.open(target).submit("  "),"denied");
  assert.equal(f.sent.length,0);
});

test("lost acknowledgement is resolved by original command ID only, even across reopened views", async () => {
  const f = fixture(), view = f.replies.open(target);
  f.lost = f.offline = true;
  assert.equal(await view.submit("answer"),"unknown");
  const id = f.sent[0].input.commandId;
  assert.deepEqual(f.checked,[id]);
  const reopened = f.replies.open(target);
  assert.equal(await reopened.submit("answer"),"unknown");
  f.offline = false;
  assert.equal(await reopened.check(),"accepted");
  assert.ok(f.checked.every(value => value === id));
  assert.equal(f.sent.length,1);
  f.grant.authorized = false;
  assert.equal(await reopened.check(),"denied");
  assert.equal(await view.submit("answer"),"denied");
});

test("unknown delivery never sends again; a different receipt cannot prove acceptance", async () => {
  const f = fixture(), view = f.replies.open(target);
  f.drop = true;
  assert.equal(await view.submit("answer"),"unknown");
  const id = f.sent[0].input.commandId;
  f.accepted.set(id,{commandId:id,environmentId:"east",threadId:"wrong",requestId:"req",accepted:true});
  assert.equal(await view.check(),"unknown");
  assert.equal(await view.submit("answer"),"unknown");
  assert.equal(f.sent.length,1);
});

test("closing the question after acceptance still permits lookup but not a second answer", async () => {
  const f = fixture();
  f.lost = f.offline = true;
  assert.equal(await f.replies.open(target).submit("first"),"unknown");
  f.grant.open = false;
  f.offline = false;
  const view = f.replies.open(target);
  assert.equal(view.state,"unknown");
  assert.equal(await view.check(),"accepted");
  assert.equal(await view.submit("replacement"),"denied");
  assert.equal(f.sent.length,1);
  assert.equal(f.replies.open(target),null);
});

test("an unverified stopped label in a static snapshot cannot assert termination", () => {
  const sample = JSON.parse(readFileSync(new URL("./sample.json",import.meta.url),"utf8"));
  sample.sessions[0].state = "stopped";
  assert.doesNotMatch(render(readBoard(sample)),/停止済み/);
});

test("a request, interrupted run or incomplete child evidence never proves a stop", () => {
  const pending = {...row, source:{latestRunId:"run",latestRunStopRequested:true}};
  assert.equal(project(route,[pending]).rows[0].state,"stopping");
  const proof = {...target,terminated:true,childrenTerminated:true,editsSaved:true,evidence:"verified"};
  for (const patch of [{terminated:false},{childrenTerminated:null},{editsSaved:false},
    {evidence:""},{runId:"other"},{projectId:"other"}]) {
    assert.equal(project(route,[pending],{...proof,...patch}).rows[0].state,"stopping");
  }
  assert.equal(project(route,[pending],proof).rows[0].state,"stopped");
  assert.notEqual(project(route,[{...row, latestRun:{runId:"run",status:"interrupted"}}]).rows[0].state,"stopped");
});

function screen(t, shared) {
  const f = fixture(), elements = {};
  if (shared) f.replies = shared;
  const root = {querySelector:name => elements[name] ??= {
    querySelector:selector => root.querySelector(selector), scrollTop:0, focus() {},
    toggleAttribute(_,value) { this.open = value; },
    replaceChildren() { this.innerHTML = ""; },
    showModal() { this.open = true; },
    close() { this.open = false; this.onclose?.(); },
  }};
  const host = {attachShadow:() => root,remove() {}};
  globalThis.document = {createElement:() => host};
  const panel = mountPanel({append() {}},route,{replies:f.replies,stopFor:() => f.proof});
  t.after(() => { panel.revoke(); delete globalThis.document; });
  panel.update([row],true);
  elements["#launch"].onclick();
  assert.equal(elements["#reply"].hidden,true);
  elements["#content"].onclick({preventDefault() {},
    target:{closest:() => ({classList:{contains:() => true}})}});
  assert.equal(elements["#reply"].hidden,false);
  return Object.assign(f,{panel,elements,send:elements["#send"],input:elements.textarea,
    result:elements["#result"],content:elements["#content"]});
}

// Missing evidence may hide the editor. Contradictory evidence invalidates the draft.
for (const interruption of ["gap","unconfirmed","conflict","rollback"])
for (const before of [false,true])
for (const after of [false,true])
test("draft across "+[interruption,before,after].join("/"), t => {
  const f = screen(t);
  let push;
  const watch = followPanel(f.panel,route,{
    watchConnection(cb) { cb({phase:"connected",generation:1}); return ()=>{}; },
    watchShell(cb) { push = cb; return ()=>{}; },
  });
  t.after(watch.close);
  const frame = {kind:"snapshot",ledger:"one",connection:1,session:1,generation:1,sequence:4,shells:[row]};
  const sync = () => push({...frame,kind:"synchronizing"});
  push(frame);
  f.input.value = "draft";
  if (before) push(null);
  if (before || interruption === "unconfirmed") sync();
  if (interruption === "gap") push({...frame,kind:"update",sequence:7});
  if (interruption === "unconfirmed") push({...frame,sequence:3});
  if (interruption === "conflict") push({...frame,shells:[{...row,updatedAt:null}]});
  if (interruption === "rollback") push({...frame,generation:2,sequence:3});
  assert.equal(watch.status(),interruption);
  if (after) { push(null); sync(); }
  assert.equal(f.input.value,"");
  assert.equal(f.elements["#reply"].hidden,true);
  push({...frame,generation:3,sequence:8});
  assert.equal(watch.status(),"live");
  assert.equal(f.input.value,["gap","unconfirmed"].includes(interruption) ? "draft" : "");
});

test("offline hides the draft and reconnect restores it only for the same live grant", t => {
  const f = screen(t);
  f.input.value = "未送信の返信";
  for (let i = 0; i < 2; i++) {
    f.panel.update([],false);
    assert.equal(f.input.value,"");
    assert.equal(f.elements["#reply"].hidden,true);
  }
  f.panel.update([row],true);
  assert.equal(f.input.value,"未送信の返信");
  assert.equal(f.sent.length,0);
  assert.doesNotMatch(f.content.innerHTML,/<main\b/);
});

test("a different question, run, grant or closed prompt discards the disconnected draft", t => {
  for (const patch of [{version:"v2"},{questionId:"other"},{requestId:"other"},{text:"other"},
    {runId:"other"},{contract:"other"},{generation:2},{actor:"new",owner:"new"},{device:"new"},
    {authorized:false},{expiresAt:0},{open:false}]) {
    const f = screen(t);
    f.input.value = "secret";
    f.panel.update([],false);
    const original = {...f.grant};
    Object.assign(f.grant,patch);
    f.panel.update([{...row,latestRun:{...row.latestRun,runId:f.grant.runId}}],true);
    assert.equal(f.input.value,"");
    Object.assign(f.grant,original);
    f.panel.update([row],true);
    assert.equal(f.input.value,"");
    assert.equal(f.sent.length,0);
  }
});

test("acceptance elsewhere or revocation while offline prevents draft recovery", async t => {
  for (const revoked of [true,false]) {
    const f = screen(t);
    f.input.value = "secret";
    f.panel.update([],false);
    if (revoked) f.panel.revoke();
    else assert.equal(await f.replies.open(target).submit("other"),"accepted");
    f.panel.update([row],true);
    assert.equal(f.input.value,"");
    assert.ok(f.elements["#reply"].hidden || f.input.disabled);
  }
});

for (const lost of [false,true]) test("same cursor updates shared reply without dropping unsent input, lost="+lost, async t => {
  const f = screen(t), other = screen(t,f.replies);
  for (const view of [f,other]) {
    const watch = followPanel(view.panel,route,{
      watchConnection(cb) { cb({phase:"connected",generation:1}); return ()=>{}; },
      watchShell(cb) {
        view.push = sequence => cb({kind:"snapshot",generation:1,sequence,shells:[row]});
        return ()=>{};
      },
    });
    t.after(watch.close);
    view.push(5);
  }
  f.input.value = "unsent";
  f.push(5);
  assert.equal(f.input.value,"unsent");
  const gate = Promise.withResolvers();
  f.pending = gate.promise;
  f.lost = f.offline = lost;
  other.input.value = "sent";
  const sending = other.send.onclick();
  f.push(4);
  assert.equal(f.input.value,"unsent");
  f.push(5);
  assert.equal(f.input.disabled,true);
  assert.equal(f.send.disabled,true);
  assert.equal(f.input.value,"");
  assert.equal(f.result.textContent,"確認中");
  gate.resolve();
  await sending;
  f.push(5);
  if (lost) {
    assert.equal(f.send.textContent,"受理を照会");
    f.offline = false;
    await other.send.onclick();
    f.push(5);
  }
  assert.match(f.result.textContent,/受理しました/);
  assert.equal(f.sent.length,1);
});

test("unchanged grant keeps a draft and a pending send across updates", async t => {
  const f = screen(t), gate = Promise.withResolvers();
  f.input.value = "draft";
  f.panel.update([row],true);
  assert.equal(f.input.value,"draft");
  f.pending = gate.promise;
  const send = f.send.onclick();
  f.panel.update([row],true);
  assert.equal(f.send.disabled,true);
  gate.resolve();
  await send;
  assert.match(f.result.textContent,/受理しました/);
  assert.equal(f.sent.length,1);
});

for (const lost of [false,true]) test("shared reply state reaches the other panel, lost="+lost, async t => {
  const f = screen(t), other = screen(t,f.replies);
  f.lost = f.offline = lost;
  f.input.value = "not sent";
  other.input.value = "submitted";
  await other.send.onclick();
  f.panel.update([row],true);
  assert.equal(f.input.disabled,true);
  assert.equal(f.input.value,"");
  assert.equal(f.send.disabled,!lost);
  assert.match(f.content.innerHTML,/照合中/);
  if (lost) {
    assert.equal(f.send.textContent,"受理を照会");
    f.offline = false;
    await f.send.onclick();
  }
  assert.match(f.result.textContent,/受理しました/);
  assert.equal(f.sent.length,1);
});

for (const patch of [{authorized:false},{expiresAt:0}]) test("denial before dispatch hides the prompt "+Object.keys(patch), async t => {
  const f = screen(t);
  f.input.value = "draft";
  Object.assign(f.grant,patch);
  await f.send.onclick();
  assert.equal(f.sent.length,0);
  assert.doesNotMatch(f.content.innerHTML,/照合中|Which branch|>回答待ち</);
  assert.match(f.content.innerHTML,/実行中/);
  assert.equal(f.elements["#reply"].hidden,true);
  assert.equal(f.input.value,"");
});

test("a failing stop source cannot leave an old question or running state visible", t => {
  const f = screen(t);
  Object.defineProperty(f,"proof",{get(){throw Error("private");}});
  f.panel.update([row],true);
  assert.doesNotMatch(f.content.innerHTML,/private|Which branch|>実行中</);
  assert.equal(f.elements["#reply"].hidden,true);
  f.panel.update([{...row,source:{latestRunId:"run",latestRunStopRequested:true}}],true);
  assert.match(f.content.innerHTML,/停止要求済み/);
});

test("interrupted and unknown runs cannot solicit a reply", t => {
  const f = screen(t);
  for (const status of ["interrupted","future",null]) {
    f.panel.update([{...row,latestRun:{runId:"run",status}}],true);
    assert.equal(f.elements["#reply"].hidden,true);
    assert.doesNotMatch(f.content.innerHTML,/Which branch|>回答待ち</);
  }
});

test("detail switches to lookup only and acknowledgement does not claim a resume", async t => {
  const f = screen(t);
  f.lost = f.offline = true;
  f.input.value = "main";
  await f.send.onclick();
  assert.equal(f.send.textContent,"受理を照会");
  assert.equal(f.input.disabled,true);
  f.offline = false;
  await f.send.onclick();
  assert.match(f.result.textContent,/受理しました/);
  assert.match(f.content.innerHTML,/照合中/);
  assert.doesNotMatch(f.content.innerHTML,/>回答待ち<|>実行中</);
  assert.equal(f.input.value,"");
  await f.send.onclick();
  assert.equal(f.sent.length,1);
});

test("new questions cannot inherit drafts or delayed receipts, revocation clears the editor", async t => {
  const f = screen(t);
  const gate = Promise.withResolvers();
  f.pending = gate.promise;
  f.input.value = "old";
  const pending = f.send.onclick();
  f.grant.version = "v2";
  f.panel.update([row],true);
  assert.equal(f.input.value,"");
  gate.resolve();
  await pending;
  assert.equal(f.result.textContent,"");
  assert.equal(f.send.disabled,false);
  f.input.value = "new";
  f.panel.revoke();
  assert.equal(f.input.value,"");
  assert.equal(f.elements["#reply"].hidden,true);
  await f.send.onclick();
  assert.equal(f.sent.length,1);
});

test("stop request removes reply controls and only verified termination changes both labels", t => {
  const f = screen(t);
  const stopping = {...row,source:{latestRunId:"run",latestRunStopRequested:true}};
  f.panel.update([stopping],true);
  assert.equal(f.elements["#reply"].hidden,true);
  assert.match(f.content.innerHTML,/停止要求済み・停止確認中/);
  assert.doesNotMatch(f.content.innerHTML,/停止済み/);
  f.proof = {...target,terminated:true,childrenTerminated:true,editsSaved:true,evidence:"proof"};
  f.panel.update([stopping],true);
  assert.equal(f.content.innerHTML.match(/停止済み/g)?.length,2);
});

// No shell frame and no manual update: acceptance alone has to reach the other screen.
for (const lost of [false,true]) test("acceptance reaches the other screen without a shell update, lost="+lost, async t => {
  const f = screen(t), peer = screen(t,f.replies), unrelated = screen(t);
  unrelated.input.value = "unrelated draft";
  peer.input.value = "peer draft";
  f.input.value = "main";
  const gate = Promise.withResolvers();
  f.pending = gate.promise;
  f.lost = f.offline = lost;
  const sending = f.send.onclick();
  assert.equal(peer.input.value,"peer draft","nothing is accepted yet");
  gate.resolve();
  await sending;
  if (lost) {
    assert.equal(peer.input.value,"peer draft","a lost response proves nothing");
    f.offline = false;
    await f.send.onclick();
  }
  for (const view of [f,peer]) {
    assert.match(view.result.textContent,/受理しました/);
    assert.equal(view.input.value,"");
    assert.equal(view.input.disabled,true);
    assert.equal(view.send.disabled,true);
  }
  await peer.send.onclick();
  assert.equal(f.sent.length,1);
  assert.equal(unrelated.input.value,"unrelated draft");
  assert.equal(unrelated.send.disabled,false);
});

test("an acceptance notice leaves another question's draft, disconnected and revoked screens alone", async t => {
  const f = screen(t), other = screen(t,f.replies), away = screen(t,f.replies), gone = screen(t,f.replies);
  f.perThread = true;
  // A second question on the same shared host: only its thread differs.
  const second = f.replies.open({...target,threadId:"second"});
  other.input.value = "kept";
  away.panel.update([],false);
  gone.panel.revoke();
  assert.equal(await second.submit("elsewhere"),"accepted");
  assert.equal(other.input.value,"kept");
  assert.equal(other.send.disabled,false);
  assert.equal(await f.replies.open(target).submit("main"),"accepted");
  assert.equal(other.input.value,"");
  assert.equal(away.content.innerHTML,"");
  assert.equal(away.elements["#reply"].hidden,true);
  assert.equal(gone.content.innerHTML,"");
  away.panel.update([row],true);
  assert.match(away.result.textContent,/受理しました/);
  assert.equal(away.input.value,"");
  assert.equal(away.send.disabled,true);
  assert.equal(f.sent.length,2);
});

test("a failing listener cannot turn an accepted reply into an unknown one", async () => {
  const f = fixture();
  let calls = 0, later = 0, stopped = 0, shared = 0;
  f.replies.watch(() => { calls++; throw Error("private"); });
  f.replies.watch(() => { later++; });
  f.replies.watch(() => { stopped++; })();
  const both = () => { shared++; };
  f.replies.watch(both);
  f.replies.watch(both)();
  const view = f.replies.open(target);
  assert.equal(await view.submit("answer"),"accepted");
  assert.equal(await view.check(),"accepted");
  assert.deepEqual({calls,later,stopped,shared},{calls:1,later:1,stopped:0,shared:1});
});

test("a revoked screen leaves no subscription behind", async t => {
  const f = fixture(), live = new Set();
  const replies = {...f.replies, watch(listener) {
    const stop = f.replies.watch(listener);
    live.add(listener);
    return () => { live.delete(listener); stop(); };
  }};
  const kept = screen(t,replies), gone = screen(t,replies);
  assert.equal(live.size,2);
  gone.panel.revoke();
  assert.equal(live.size,1);
  kept.panel.revoke();
  assert.equal(live.size,0);
});

for (const lost of [false,true]) test("acceptance clears the refusal of a different answer, lost="+lost, async t => {
  const f = screen(t), peer = screen(t,f.replies);
  const notice = peer.elements["#notice"];
  f.input.value = "main";
  const gate = Promise.withResolvers();
  f.pending = gate.promise;
  f.lost = f.offline = lost;
  const sending = f.send.onclick();
  peer.input.value = "different";
  await peer.send.onclick();
  assert.match(notice.textContent,/返信できません/);
  assert.equal(notice.hidden,false);
  gate.resolve();
  await sending;
  if (lost) {
    f.perThread = true;
    f.offline = false;
    // Another question's acceptance makes this view recheck, but settles nothing here.
    f.lost = false;
    assert.equal(await f.replies.open({...target,threadId:"second"}).submit("elsewhere"),"accepted");
    assert.equal(notice.hidden,false,"this question is not accepted yet");
    f.sent.pop();
    f.offline = false;
    await f.send.onclick();
  }
  assert.match(peer.result.textContent,/受理しました/);
  assert.equal(notice.hidden,true);
  assert.equal(notice.textContent,"");
  assert.equal(f.sent.length,1);
});

test("acceptance keeps the notice that the run was switched", async t => {
  const f = screen(t), notice = f.elements["#notice"];
  f.grant.runId = "next";
  f.panel.update([{...row,latestRun:{...row.latestRun,runId:"next"}}],true);
  assert.match(notice.textContent,/実行が切り替わりました/);
  assert.equal(await f.replies.open({...target,runId:"next"}).submit("elsewhere"),"accepted");
  assert.equal(notice.hidden,false);
  assert.match(notice.textContent,/実行が切り替わりました/);
});
