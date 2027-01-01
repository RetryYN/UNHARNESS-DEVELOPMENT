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
  f.options = {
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
  };
  f.replies = createReplies(f.options);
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
  assert.equal(f.input.value,"unsent");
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
  assert.equal(f.input.value,"");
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
  assert.equal(f.input.value,lost ? "not sent" : "");
  assert.equal(f.send.disabled,!lost);
  assert.match(f.content.innerHTML,/照合中/);
  if (lost) {
    assert.equal(f.send.textContent,"受理を照会");
    f.offline = false;
    await f.send.onclick();
  }
  assert.match(f.result.textContent,/受理しました/);
  assert.equal(f.input.value,"");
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

test("two lookups in flight announce one acceptance", async () => {
  const f = fixture();
  let calls = 0;
  f.replies.watch(() => { calls++; });
  const first = f.replies.open(target), second = f.replies.open(target);
  f.lost = f.offline = true;
  assert.equal(await first.submit("answer"),"unknown");
  f.offline = false;
  assert.deepEqual(await Promise.all([first.check(),second.check()]),["accepted","accepted"]);
  assert.equal(calls,1);
  assert.equal(f.sent.length,1);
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

for (const lost of [false,true]) test("acceptance clears a refusal from a lapse in the grant, lost="+lost, async t => {
  const f = screen(t), peer = screen(t,f.replies);
  const notice = peer.elements["#notice"];
  f.input.value = "main";
  const gate = Promise.withResolvers();
  f.pending = gate.promise;
  f.lost = f.offline = lost;
  const sending = f.send.onclick();
  peer.input.value = "different";
  // A held answer explains itself beside the draft. Only a lost grant raises this notice.
  f.grant.authorized = false;
  await peer.send.onclick();
  f.grant.authorized = true;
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

// Another view holds the question: its send is pending, or its receipt was lost.
async function held(t, phase) {
  const f = screen(t), peer = screen(t,f.replies), gate = Promise.withResolvers();
  peer.input.value = "peer draft";
  f.input.value = "main";
  if (phase === "pending") f.pending = gate.promise;
  else f.lost = f.offline = true;
  const sending = f.send.onclick();
  if (phase === "unknown") await sending;
  const finish = async () => {
    gate.resolve();
    await sending;
    if (phase === "unknown") { f.offline = false; await f.send.onclick(); }
  };
  return {f,peer,finish};
}
const reopen = view => {
  view.elements["nav button"].onclick();
  view.elements["#launch"].onclick();
  view.content.onclick({preventDefault() {},target:{closest:() => ({classList:{contains:() => true}})}});
};
const cleared = view => {
  assert.equal(view.input.value,"");
  assert.equal(view.input.disabled,true);
  assert.equal(view.send.disabled,true);
};

for (const phase of ["pending","unknown"]) test("a refused second answer keeps its draft and says why, "+phase, async t => {
  const {f,peer,finish} = await held(t,phase);
  await peer.send.onclick();
  assert.equal(peer.input.value,"peer draft");
  assert.equal(peer.input.disabled,true);
  assert.equal(peer.elements["#reply"].hidden,false);
  assert.match(peer.result.textContent,/別の画面.*この内容は送れません/);
  assert.match(peer.result.textContent,phase === "pending" ? /回答を送信中のため/ : /受理が未確認のため/);
  assert.equal(peer.send.disabled,phase === "pending");
  assert.equal(peer.send.textContent,phase === "pending" ? "返信する" : "受理を照会");
  const reason = peer.result.textContent;
  peer.panel.update([row],true);
  assert.equal(peer.input.value,"peer draft");
  assert.equal(peer.result.textContent,reason);
  // The refused text is still a draft after a reconnect, and after a lookup that settles nothing.
  const reconnect = () => {
    peer.panel.update([],false);
    peer.panel.update([row],true);
    assert.equal(peer.input.value,"peer draft");
    assert.equal(peer.input.disabled,true);
  };
  reconnect();
  if (phase === "unknown") {
    await peer.send.onclick();
    assert.match(peer.result.textContent,/受理は未確認です/);
    reconnect();
  }
  assert.equal(f.sent.length,1);
  await finish();
  cleared(peer);
  assert.match(peer.result.textContent,/受理しました/);
  assert.equal(f.sent.length,1);
});

for (const phase of ["pending","unknown"]) test("the same view keeps a held draft across close and reconnect, "+phase, async t => {
  const {f,peer,finish} = await held(t,phase);
  peer.panel.update([row],true);
  reopen(peer);
  assert.equal(peer.input.value,"peer draft");
  for (let i = 0; i < 2; i++) {
    peer.panel.update([],false);
    assert.equal(peer.input.value,"");
    assert.equal(peer.elements["#reply"].hidden,true);
  }
  peer.panel.update([row],true);
  assert.equal(peer.input.value,"peer draft");
  assert.equal(peer.input.disabled,true);
  // Drafts live in one mount. A newly mounted view starts empty.
  assert.equal(screen(t,f.replies).input.value,"");
  await finish();
  cleared(peer);
  peer.panel.update([],false);
  peer.panel.update([row],true);
  cleared(peer);
  assert.equal(f.sent.length,1);
});

for (const phase of ["pending","unknown"]) test("a changed binding or lost grant never shows a held draft, "+phase, async t => {
  for (const patch of [{version:"v2"},{actor:"new",owner:"new"},{device:"new"},{generation:2},
    {runId:"other"},{authorized:false},{expiresAt:0}])
  for (const disconnected of [false,true]) {
    const {f,peer,finish} = await held(t,phase);
    peer.panel.update([row],true);
    assert.equal(peer.input.value,"peer draft");
    if (disconnected) peer.panel.update([],false);
    const original = {...f.grant};
    Object.assign(f.grant,patch);
    peer.panel.update([{...row,latestRun:{...row.latestRun,runId:f.grant.runId}}],true);
    assert.equal(peer.input.value,"",JSON.stringify(patch));
    Object.assign(f.grant,original);
    peer.panel.update([row],true);
    assert.equal(peer.input.value,"",JSON.stringify(patch));
    await finish();
  }
});

test("the sender's own answer is not restored as a draft after a reconnect", async t => {
  for (const phase of ["pending","unknown"]) {
    const {f,finish} = await held(t,phase);
    f.panel.update([],false);
    f.panel.update([row],true);
    assert.equal(f.input.value,"",phase);
    assert.equal(f.input.disabled,true);
    await finish();
    assert.equal(f.sent.length,1);
  }
});

test("a refused view offers the lookup once the other send is unresolved", async t => {
  const {f,peer,finish} = await held(t,"pending");
  await peer.send.onclick();
  assert.equal(peer.send.disabled,true);
  f.lost = f.offline = true;
  await finish();
  peer.panel.update([row],true);
  assert.equal(peer.send.textContent,"受理を照会");
  assert.equal(peer.send.disabled,false);
  assert.equal(peer.input.value,"peer draft");
  assert.equal(f.sent.length,1);
});

test("a refusal without another view's send stays a plain denial", async t => {
  const denied = f => {
    assert.equal(f.elements["#reply"].hidden,true);
    assert.match(f.elements["#notice"].textContent,/返信できません/);
    assert.doesNotMatch(f.result.textContent,/別の画面/);
  };
  // The grant returns before the refusal is shown.
  const blink = async (f,change) => {
    const before = {...f.grant};
    f.grant.authorized = false;
    const clicked = f.send.onclick();
    Object.assign(f.grant,before,change);
    await clicked;
    denied(f);
  };
  const ready = screen(t);
  ready.input.value = "draft";
  await blink(ready,{});
  assert.equal(ready.sent.length,0);

  const {f,peer} = await held(t,"unknown");
  peer.panel.update([row],true);
  assert.equal(peer.send.textContent,"受理を照会");
  await blink(Object.assign(peer,{grant:f.grant}),{});

  const replaced = screen(t);
  replaced.lost = replaced.offline = true;
  replaced.grant.requestId = "answered";
  assert.equal(await replaced.replies.open(target).submit("other"),"unknown");
  replaced.grant.requestId = "req";
  replaced.input.value = "draft";
  await blink(replaced,{requestId:"answered"});
  assert.equal(replaced.sent.length,1);
});

test("text typed after a refused send is a draft again", async t => {
  const f = screen(t);
  f.input.value = "first";
  f.grant.authorized = false;
  await f.send.onclick();
  f.grant.authorized = true;
  f.panel.update([row],true);
  f.input.value = "second";
  f.panel.update([],false);
  f.panel.update([row],true);
  assert.equal(f.input.value,"second");
  assert.equal(f.sent.length,0);
});

test("a second answer refused after the grant is lost hides the editor and drops the draft", async t => {
  const {f,peer,finish} = await held(t,"pending");
  f.grant.authorized = false;
  await peer.send.onclick();
  assert.equal(peer.input.value,"");
  assert.equal(peer.elements["#reply"].hidden,true);
  f.grant.authorized = true;
  peer.panel.update([row],true);
  assert.equal(peer.input.value,"","the returned grant does not bring the draft back");
  await finish();
});

test("text typed after a refusal outlives another view's unresolved send", async t => {
  for (const offline of [false,true]) {
    const f = screen(t), peer = screen(t,f.replies), gate = Promise.withResolvers();
    peer.input.value = "first";
    f.grant.authorized = false;
    await peer.send.onclick();
    f.grant.authorized = true;
    peer.panel.update([row],true);
    peer.input.value = "second";
    f.input.value = "main";
    f.pending = gate.promise;
    f.lost = f.offline = true;
    const sending = f.send.onclick();
    peer.panel.update([row],true);
    if (offline) {
      peer.panel.update([],false);
      peer.panel.update([row],true);
    }
    assert.equal(peer.input.value,"second");
    gate.resolve();
    await sending;
    peer.panel.update([row],true);
    assert.equal(peer.input.value,"second");
    f.offline = false;
    await f.send.onclick();
    cleared(peer);
    assert.equal(f.sent.length,1);
  }
});

for (const phase of ["pending","unknown"]) test("a disconnect during a refused click keeps the draft, "+phase, async t => {
  const {f,peer,finish} = await held(t,phase);
  const clicking = peer.send.onclick();
  peer.panel.update([],false);
  await clicking;
  peer.panel.update([row],true);
  assert.equal(peer.input.value,"peer draft");
  assert.equal(f.sent.length,1);
  await finish();
  cleared(peer);
});

for (const phase of ["pending","unknown"]) test("a refusal because of another view follows a shortened grant, "+phase, async t => {
  t.mock.timers.enable({apis:["Date","setTimeout"],now:Date.now()});
  const {f,peer,finish} = await held(t,phase);
  f.grant.expiresAt = Date.now() + 5000;
  await peer.send.onclick();
  assert.equal(peer.input.value,"peer draft");
  t.mock.timers.tick(4999);
  assert.equal(peer.elements["#reply"].hidden,false);
  assert.equal(peer.input.value,"peer draft");
  t.mock.timers.tick(1);
  assert.equal(peer.elements["#reply"].hidden,true);
  assert.equal(peer.input.value,"");
  assert.equal(f.sent.length,1);
  f.grant.expiresAt = Date.now() + 60000;
  await finish();
});

test("a click at the very end of the grant rechecks it instead of reporting a refusal", async t => {
  t.mock.timers.enable({apis:["Date"],now:Date.now()});
  const f = screen(t);
  f.input.value = "late";
  t.mock.timers.setTime(f.grant.expiresAt);
  await f.send.onclick();
  assert.equal(f.elements["#reply"].hidden,true);
  assert.equal(f.elements["#notice"].hidden,true);
  assert.equal(f.sent.length,0);
});

test("only the view whose submit took the question says so", async () => {
  const f = fixture(), own = f.replies.open(target), peer = f.replies.open(target);
  f.lost = f.offline = true;
  assert.equal(own.claimed(),false);
  const sending = own.submit("main");
  assert.equal(own.claimed(),true); // Known before the send settles.
  for (const text of ["other","main"]) await peer.submit(text);
  await sending;
  assert.deepEqual([own.claimed(),peer.claimed(),f.replies.open(target).claimed()],[true,false,false]);
  f.grant.version = "v2";
  f.grant.authorized = false;
  const refused = f.replies.open(target);
  assert.equal(refused,null);
  f.grant.authorized = true;
  const late = f.replies.open(target);
  f.grant.authorized = false;
  assert.equal(await late.submit("new"),"denied");
  assert.equal(late.claimed(),false);
});

// The grant lapses for one check, just as the view's own send settles.
for (const reconnect of [false,true]) test("a lapse after this view's own send is no refusal by another view, reconnect="+reconnect, async t => {
  const f = screen(t), gate = Promise.withResolvers();
  f.pending = gate.promise;
  f.lost = f.offline = true;
  f.input.value = "sender own answer";
  const sending = f.send.onclick();
  assert.equal(f.sent.length,1);
  let lapses = 1;
  Object.defineProperty(f.grant,"authorized",{get:() => lapses-- <= 0});
  gate.resolve();
  await sending;
  assert.ok(lapses <= 0);
  assert.doesNotMatch(f.result.textContent,/別の画面|送れません/);
  assert.equal(f.elements["#reply"].hidden,true);
  assert.match(f.elements["#notice"].textContent,/返信できません/);
  if (reconnect) f.panel.update([],false);
  f.panel.update([row],true);
  assert.equal(f.input.value,"");
  assert.equal(f.send.textContent,"受理を照会");
  f.offline = false;
  await f.send.onclick();
  assert.match(f.result.textContent,/受理しました/);
  assert.equal(f.sent.length,1);
});

// Both views hold the same text. Only one of them sent it.
for (const phase of ["pending","unknown"]) test("the same answer in two views is one send until its acceptance, "+phase, async t => {
  const {f,peer,finish} = await held(t,phase);
  f.offline = true;
  peer.input.value = "main";
  await peer.send.onclick();
  assert.match(peer.result.textContent,/受理は未確認です/);
  assert.equal(peer.send.textContent,"受理を照会");
  for (const view of [f,peer]) {
    view.panel.update([],false);
    view.panel.update([row],true);
  }
  assert.deepEqual([f.input.value,peer.input.value],["","main"]);
  assert.ok(f.input.disabled && peer.input.disabled);
  assert.equal(peer.send.disabled,phase === "pending");
  f.offline = false;
  await finish();
  for (const view of [f,peer]) {
    cleared(view);
    assert.match(view.result.textContent,/受理しました/);
  }
  assert.equal(f.sent.length,1);
});

// Saved records outlive a page. load() starts another page on the same host and store.
function pages() {
  const f = fixture(), saved = new Map();
  f.saved = saved;
  f.store = {
    read:slot => saved.get(slot) ?? null,
    async claim(slot,value) {
      if (saved.has(slot)) return false;
      saved.set(slot,value);
      return true;
    },
  };
  f.load = (store = f.store) => createReplies({...f.options,store});
  f.replies = f.load();
  return f;
}
async function unresolved(answer = "private answer") {
  const f = pages();
  f.lost = f.offline = true;
  assert.equal(await f.replies.open(target).submit(answer),"unknown");
  f.lost = f.offline = false;
  f.id = f.sent[0].input.commandId;
  f.checked.length = 0;
  return f;
}

test("a reload looks up the original operation and never sends again", async () => {
  const f = await unresolved();
  const view = f.load().open(target);
  assert.equal(view.state,"unknown");
  assert.equal(view.question.text,"Which branch?");
  for (const answer of ["private answer","another"]) assert.equal(await view.submit(answer),"denied");
  f.offline = true;
  assert.equal(await view.check(),"unknown");
  // The receiver may close the question before the acceptance is confirmed.
  f.grant.open = false;
  const again = f.load(), last = again.open(target);
  let notices = 0;
  again.watch(() => notices++);
  assert.equal(last.state,"unknown");
  f.offline = false;
  assert.equal(await last.check(),"accepted");
  assert.equal(notices,1);
  assert.equal(again.open(target),null);
  assert.equal(again.open(target,{includeAccepted:true}).state,"accepted");
  assert.deepEqual(f.checked,[f.id,f.id]);
  assert.equal(f.sent.length,1);
});

test("the operation is saved before it is sent, with identifiers only", async () => {
  const f = pages();
  const respond = f.options.respondToUserInput;
  let atSend;
  f.options.respondToUserInput = command => { atSend = [...f.saved]; return respond(command); };
  assert.equal(await f.load().open(target).submit("private answer"),"accepted");
  assert.deepEqual(atSend,[...f.saved]);
  const [[slot,value]] = atSend;
  assert.deepEqual(JSON.parse(value),{commandId:f.sent[0].input.commandId,contract:"demo",...target,
    requestId:"req",questionId:"q",version:"v1",actor:"owner",device:"one",generation:1});
  assert.doesNotMatch(slot+value,/private answer|Which branch/);
});

test("a saved record serves only the same person, device, grant, run and question", async () => {
  // The same question stays closed: its first answer may have arrived.
  for (const patch of [{actor:"new",owner:"new"},{device:"new"},{generation:2}]) {
    const f = await unresolved();
    const original = {...f.grant};
    Object.assign(f.grant,patch);
    const page = f.load();
    assert.equal(page.open(target),null,JSON.stringify(patch));
    Object.assign(f.grant,original);
    assert.equal(page.open(target).state,"unknown");
    assert.equal(f.checked.length,0);
    assert.equal(f.sent.length,1);
  }
  // Another run or question is a new operation.
  for (const patch of [{runId:"other"},{version:"v2"},{requestId:"other"},{questionId:"other"},{contract:"other"}]) {
    const f = await unresolved();
    Object.assign(f.grant,patch);
    const view = f.load().open({...target,runId:f.grant.runId});
    assert.equal(view.state,"ready",JSON.stringify(patch));
    assert.equal(await view.submit("new"),"accepted");
    assert.equal(f.sent.length,2);
    assert.notEqual(f.sent[1].input.commandId,f.id);
    assert.equal(f.checked.length,0);
  }
  const f = await unresolved();
  f.grant.authorized = false;
  assert.equal(f.load().open(target),null);
});

test("a damaged record blocks the question instead of allowing a second send", async () => {
  const sound = await unresolved();
  const [value] = sound.saved.values();
  const record = JSON.parse(value);
  for (const damaged of ["","{","null","1","{}",value.slice(0,-1),undefined,Promise.resolve(null),
    ...Object.keys(record).map(field => JSON.stringify({...record,[field]:undefined})),
    [value],false,true,0,1n,{},record,new String(value),new TextEncoder().encode(value),"\ufeff"+value,JSON.stringify(value),
    ...["text",[record.commandId],record.commandId+"-extra","0"+record.commandId,record.commandId.slice(0,-1)+"A",
      record.commandId.replace(/-[^-]+/,""),record.commandId.replace(/-[^-]+/,"$&$&"),
      // One character too few or too many in each group.
      ...[0,9,14,19,24].flatMap(at => ["","00"].map(c => record.commandId.slice(0,at)+c+record.commandId.slice(at+1))),
      // Every group and every separator counts, not only the last or the first.
      ...[0,9,14,19,24,35].flatMap(at => ["g","A"].map(c => record.commandId.slice(0,at)+c+record.commandId.slice(at+1))),
      ...[8,13,18,23].map(at => record.commandId.slice(0,at)+"_"+record.commandId.slice(at+1))]
      .map(commandId => JSON.stringify({...record,commandId})),
    JSON.stringify({...record,version:"v2"}),
    // Equal only after a conversion.
    JSON.stringify({...record,generation:String(record.generation)}),
    JSON.stringify({...record,version:[record.version]})]) {
    const f = pages();
    const stale = f.replies.open(target);
    f.store.read = () => damaged;
    assert.equal(f.load().open(target),null,String(damaged));
    assert.equal(await stale.submit("answer"),"denied",String(damaged));
    assert.equal(f.sent.length+f.checked.length+f.saved.size,0);
  }
});

test("an unusable store sends nothing, and a repaired one resumes", async () => {
  const fail = () => { throw Error("private"); };
  for (const patch of [{read:fail},{read:undefined},{claim:fail},{claim:undefined},
    {claim:async () => fail()},{claim:() => undefined},{claim:async () => "saved"}]) {
    const f = pages(), store = {...f.store};
    Object.assign(f.store,patch);
    const replies = f.load();
    const view = replies.open(target);
    assert.equal(view.state,patch.read || "read" in patch ? "blocked" : "ready");
    assert.equal(await view.submit("answer"),"blocked");
    assert.equal(view.claimed(),false);
    assert.equal(f.sent.length,0);
    Object.assign(f.store,store);
    assert.equal(await replies.open(target).submit("answer"),"accepted");
    assert.equal(f.sent.length,1);
  }
});

test("only one of several pages can send, even when they start together", async () => {
  const f = pages();
  const views = [f.replies,f.load(),f.load()].map(replies => replies.open(target));
  assert.ok(views.every(view => view.state === "ready"));
  const results = await Promise.all(views.map((view,i) => view.submit("answer "+i)));
  assert.deepEqual(results,["accepted","denied","denied"]);
  assert.equal(f.sent.length,1);
  // A page whose read lags behind the winning claim still cannot send.
  const late = f.load({...f.store,read:() => null});
  assert.equal(await late.open(target).submit("late"),"blocked");
  assert.equal(f.sent.length,1);
  const other = f.load().open(target);
  assert.equal(other.state,"unknown");
  assert.equal(await other.check(),"accepted");
});

test("views of one page stay closed while the record is being saved", async () => {
  const f = pages(), gate = Promise.withResolvers(), {claim} = f.store;
  f.store.claim = async (...args) => { await gate.promise; return claim(...args); };
  const sending = f.replies.open(target).submit("first");
  assert.equal(f.replies.open(target).state,"pending");
  const second = f.replies.open(target).submit("second");
  await new Promise(setImmediate);
  assert.equal(f.sent.length,0);
  gate.resolve();
  assert.deepEqual(await Promise.all([sending,second]),["accepted","denied"]);
  assert.equal(f.sent.length,1);
});

test("no view looks up an operation before its save is settled", async () => {
  for (const end of ["saved","failed","refused"]) for (const ask of ["check","submit"]) {
    const f = pages(), gate = Promise.withResolvers(), {claim} = f.store;
    f.store.claim = async (...args) => {
      await gate.promise;
      if (end === "failed") throw Error("private");
      return end === "saved" && claim(...args);
    };
    const first = f.replies.open(target), peer = f.replies.open(target);
    const sending = first.submit("same"), asking = peer[ask]("same");
    await new Promise(setImmediate);
    assert.equal(f.checked.length+f.sent.length,0);
    gate.resolve();
    const sent = end === "saved";
    assert.equal(await sending,sent ? "accepted" : "blocked");
    assert.equal(await asking,sent ? "accepted" : ask === "check" ? "denied" : "blocked",end+ask);
    assert.equal(f.sent.length,sent ? 1 : 0);
    assert.ok(f.checked.every(id => id === f.sent[0].input.commandId));
    if (!sent) assert.equal(f.checked.length,0);
  }
  // The grant may be lost while the other view's save is pending.
  const f = pages(), gate = Promise.withResolvers();
  f.store.claim = async () => { await gate.promise; return true; };
  const sending = f.replies.open(target).submit("same"), asking = f.replies.open(target).check();
  f.grant.authorized = false;
  gate.resolve();
  assert.deepEqual(await Promise.all([sending,asking]),["denied","denied"]);
  assert.equal(f.checked.length+f.sent.length,0);
});

test("an open view finds the record of another page without being opened again", async () => {
  const f = pages(), view = f.load().open(target);
  assert.equal(await view.check(),"denied");
  assert.equal(await f.load().open(target).submit("other"),"accepted");
  f.checked.length = 0;
  assert.equal(await view.check(),"accepted");
  assert.deepEqual(f.checked,[f.sent[0].input.commandId]);
});

test("a grant lost while the record is being saved stops the send", async () => {
  for (const patch of [{authorized:false},{open:false},{version:"v2"},{generation:2},{expiresAt:0}]) {
    const f = pages(), original = {...f.grant};
    const view = f.replies.open(target), sending = view.submit("answer");
    Object.assign(f.grant,patch);
    // Only a closed question leaves the grant standing.
    assert.equal(await sending,"open" in patch ? "blocked" : "denied",JSON.stringify(patch));
    assert.equal(view.claimed(),false);
    assert.equal(f.sent.length,0);
    // The saved operation keeps the question closed, as after any interrupted send.
    Object.assign(f.grant,original);
    assert.equal(f.replies.open(target).state,"unknown");
    assert.equal(f.load().open(target).state,"unknown");
  }
});

test("a check also waits for a save that starts as soon as another one failed", async () => {
  for (const end of ["failed","refused"]) for (const second of [true,false]) {
    const f = pages(), {claim} = f.store, gates = [Promise.withResolvers(),Promise.withResolvers()];
    let claims = 0;
    f.store.claim = async (...args) => {
      const turn = claims++;
      await gates[turn].promise;
      if (turn === 0 && end === "failed") throw Error("private");
      return turn === 1 && claim(...args);
    };
    const views = [0,1,2].map(() => f.replies.open(target));
    const first = views[0].submit("first"), asking = views[1].check();
    // Resend in the very step that frees the slot, before the check resumes.
    const resent = gates[0].promise.then(async () => {
      for (let i = 0; i < 20 && claims < 2; i++) {
        const sending = views[2].submit("second");
        if (claims === 2) return sending;
        await null;
      }
    });
    gates[0].resolve();
    await new Promise(setImmediate);
    assert.equal(claims,2);
    assert.equal(f.checked.length+f.sent.length,0,end);
    if (!second) {
      // Another page wins meanwhile. The check must ask for its operation instead.
      assert.equal(await f.load({...f.store,claim}).open(target).submit("elsewhere"),"accepted");
      f.checked.length = 0;
    }
    gates[1].resolve();
    assert.equal(await resent,second ? "accepted" : "denied");
    assert.equal(await first,"blocked");
    assert.equal(await asking,"accepted");
    assert.equal(f.sent.length,1);
    assert.ok(f.checked.every(id => id === f.sent[0].input.commandId));
  }
});

test("a failed save reports blocked only once no other answer holds the question", async () => {
  // The record of another page, unlike one of this view, or a damaged one, still holds it.
  for (const thrown of [false,true])
  for (const patch of [{},{device:"two"},{generation:2},{actor:"second",owner:"second"},"{damaged",false]) {
    const f = pages(), gate = Promise.withResolvers(), {claim} = f.store;
    f.store.claim = async (...args) => {
      await gate.promise;
      if (thrown) throw Error("private");
      return claim(...args);
    };
    const views = [0,1].map(() => f.replies.open(target));
    const sending = views.map(view => view.submit("mine"));
    if (typeof patch !== "object") f.saved.set(JSON.stringify(
      ["contract","environmentId","projectId","threadId","runId","requestId","questionId","version"]
        .map(field => f.grant[field])),patch);
    else {
      const original = {...f.grant};
      Object.assign(f.grant,patch);
      const other = f.load({...f.store,claim}).open(target).submit("other");
      assert.equal(await other,"accepted");
      Object.assign(f.grant,original);
    }
    const sent = f.sent.length;
    gate.resolve();
    assert.deepEqual(await Promise.all(sending),["denied","denied"],JSON.stringify([thrown,patch]));
    assert.ok(views.every(view => !view.claimed()));
    assert.equal(f.sent.length,sent);
  }
});

test("a store that also stops answering reads leaves the answer unsent, not refused", async () => {
  for (const refused of [true,false]) {
    const f = pages(), view = f.replies.open(target), {read} = f.store;
    f.store.claim = async () => {
      f.store.read = () => { throw Error("private"); };
      if (refused) return false;
      throw Error("private");
    };
    assert.equal(await view.submit("answer"),"blocked");
    assert.equal(f.replies.open(target).state,"blocked");
    f.store.read = read;
    assert.equal(f.replies.open(target).state,"ready");
    assert.equal(f.sent.length,0);
  }
});

test("views of one page get the same results together as one by one", async () => {
  const acts = [["submit","a"],["submit","b"],["check"]], saves = ["saved","failed","refused","other"];
  const every = (items,n) => n ? every(items,n-1).flatMap(rest => items.map(item => [...rest,item])) : [[]];
  async function play(plan,ends,together) {
    const f = pages(), {claim} = f.store;
    let claims = 0;
    f.store.claim = async (...args) => {
      const end = ends[claims++];
      await new Promise(setImmediate);
      if (end === "saved") return claim(...args);
      if (end === "failed") throw Error("private");
      // Another page saves its own answer first.
      if (end === "other") assert.equal(await f.load({...f.store,claim}).open(target).submit("elsewhere"),"accepted");
      return false;
    };
    const views = plan.map(() => f.replies.open(target)), results = [];
    const act = async ([name,text],i) => { results[i] = await views[i][name](text); };
    if (together) await Promise.all(plan.map(act));
    else for (const [i,one] of plan.entries()) await act(one,i);
    return {results,claims,sent:f.sent.map(one => one.input.answers),saved:f.saved.size,
      claimed:views.map(view => view.claimed()),state:f.replies.open(target)?.state ?? null};
  }
  for (const plan of every(acts,3)) for (const ends of every(saves,3))
    assert.deepEqual(await play(plan,ends,true),await play(plan,ends,false),JSON.stringify([plan,ends]));
});

test("a saved answer that was never sent belongs to no later answer", async () => {
  const f = pages(), views = [0,1,2].map(() => f.replies.open(target));
  f.lost = f.offline = true;
  const sending = views.slice(0,2).map(view => view.submit("same"));
  f.grant.open = false;
  assert.deepEqual(await Promise.all(sending),["blocked","denied"]);
  f.grant.open = true;
  for (const replies of [f.replies,f.load()]) for (const text of ["same","other"])
    assert.equal(await replies.open(target).submit(text),"denied");
  assert.equal(f.sent.length+f.checked.length,0);
  assert.ok(views.every(view => !view.claimed()));
  assert.equal(views[2].state,"ready");
  assert.equal(await views[2].check(),"unknown");
});

test("a failed save waits neither for another principal nor after a lost grant", async () => {
  for (const [patch,back] of [[{actor:"second",owner:"second"}],[{device:"two"}],[{generation:2}],
    [{actor:"second",owner:"second"},true],[{device:"two"},true],[{generation:2},true],[{authorized:false}]]) {
    const f = pages(), gate = Promise.withResolvers(), label = JSON.stringify([patch,back]);
    const original = Object.fromEntries(["actor","owner","device","generation"].map(field => [field,f.grant[field]]));
    let claims = 0, reads = 0;
    f.store.claim = () => claims++ ? new Promise(() => {}) : gate.promise;
    const views = [0,1].map(() => f.replies.open(target));
    const sending = views.map(view => view.submit("mine"));
    // Another save that never ends starts in the very step that frees the slot.
    const started = gate.promise.then(async () => {
      const lost = patch.authorized === false;
      if (!lost) Object.assign(f.grant,patch);
      const other = f.replies.open(target);
      for (let i = 0; i < 20 && claims < 2; i++) {
        void other?.submit("other");
        if (claims < 2) await null;
      }
      Object.assign(f.grant,lost ? patch : back ? original : {});
      f.store.read = () => { reads++; return null; };
    });
    gate.resolve(false);
    await started;
    assert.equal(claims,2,label);
    const late = new Promise(resolve => setTimeout(resolve,200,"still waiting"));
    assert.deepEqual(await Promise.all(sending.map(one => Promise.race([one,late]))),["blocked","denied"],label);
    assert.equal(reads,0,label);
  }
  // Lost while the only save is pending: the store is not read, so nothing of it is kept either.
  for (const fail of [false,true]) {
    const f = pages(), gate = Promise.withResolvers(), {read} = f.store;
    f.store.claim = async () => { await gate.promise; if (fail) throw Error("private"); return false; };
    const sending = f.replies.open(target).submit("mine");
    f.grant.authorized = false;
    let reads = 0;
    f.store.read = slot => { reads++; return read(slot); };
    gate.resolve();
    assert.equal(await sending,"denied");
    assert.equal(reads,0);
  }
});

const every = Array.from({length:0x110000},(_,code) => String.fromCodePoint(code));
// Every space, control and invisible character, and every mark that changes the one before it.
const unseen = every.filter(c => /[\s\p{Cc}\p{Cf}\p{DI}\p{M}]/u.test(c) && !/\p{Cn}/u.test(c));
// All of Unicode in blocks, each with what a normal form or a change of case makes of it.
const folded = Array.from({length:0x1100},(_,n) => every.slice(n*256,n*256+256).join("")).flatMap(block =>
  [...["NFC","NFD","NFKC","NFKD"].map(form => block.normalize(form)),block.toLowerCase(),block.toUpperCase()]
    .filter((changed,n,all) => changed !== block && all.indexOf(changed) === n).map(changed => [block,changed]));
// Each pair is two questions, however a looser comparison would read it.
const rewordings = [
  ["Which branch?","Another wording"],
  ["Which branch?","Which commit?"], // the same length
  ["Which branch?","Which branch!"],
  ["Release?","release?"],
  ["Which branch?"," Which branch?"],
  ["Which branch?","Which branch? "],
  ["Which branch?","Which  branch?"],
  ["Caf\u00e9?","Cafe\u0301?"], // equal after NFC
  ["Plan \uff12?","Plan 2?"], // equal after NFKC only
  ["Line\r\nbreak?","Line\nbreak?"],
  ["Line\rbreak?","Line\nbreak?"],
  ["A\\nB?","A\nB?"],
  ["A &amp; B?","A & B?"],
  ["Use \u201cA\u201d?","Use \"A\"?"],
  ["A\u2013B?","A-B?"],
  ["Plan 02?","Plan 2?"],
  ["A or B?","B or A?"],
  ["Stra\u00dfe?","Strasse?"],
  ["\u304b?","\u30ab?"],
  ["Cafe?","Caf\u00e9?"],
  ["A\ud800?","A\ufffd?"], // equal once encoded as UTF-8
  ["x".repeat(5000)+"1","x".repeat(5000)+"2"],
  ...folded,
  // Absent, as a space, doubled, or outside.
  ...unseen.flatMap(c => [[`A${c}B?`,"AB?"],[`A${c}B?`,"A B?"],[`A${c}${c}B?`,`A${c}B?`],[c+"AB?","AB?"],["AB?"+c,"AB?"]])
    .filter(([original,wording]) => original !== wording),
];
// The text and a version of it that is easily taken for the same.
const lookalikes = text => [[text,text.toUpperCase()],...folded.map(pair => pair.map(c => text+c)),
  ...unseen.map(c => [text,text[0]+c+text.slice(1)]),
  ...[" ","\t","\n","\r\n","\0","\u00a0","\u200b","\ufeff"].flatMap(c => [[text,c+text],[text,text+c]]),
  ...[["\r\n","\n"],["\r","\n"],["\t"," "],["\u00a0"," "],["  "," "],["\n\n","\n"],["\ud800","\ufffd"]]
    .map(pair => pair.map(c => text[0]+c+text.slice(1)))];
test("a question reworded under one version is not the question that was answered", async () => {
  for (const settled of [false,true]) for (const [original,wording] of rewordings) {
    const f = pages(), label = JSON.stringify([settled,original,wording]);
    f.grant.text = original;
    const answered = f.replies.open(target);
    f.grant.text = wording;
    const reworded = f.replies.open(target);
    f.grant.text = original;
    if (!settled) f.store.claim = () => new Promise(() => {});
    const sending = answered.submit("same");
    if (settled) assert.equal(await sending,"accepted",label);
    f.grant.text = wording;
    const late = new Promise(resolve => setImmediate(resolve,"still waiting"));
    for (const act of [() => reworded.submit("same"),() => reworded.check()])
      assert.equal(await Promise.race([act(),late]),"denied",label);
    assert.equal(f.replies.open(target,{includeAccepted:true}),null,label);
    // Only the answer to the original wording was sent, and nothing was looked up.
    assert.deepEqual([f.sent.length,f.checked.length],[settled ? 1 : 0,0],label);
  }
});

test("a question reworded during the save is not answered", async () => {
  for (const [original,wording] of rewordings) {
    const f = pages(), held = Promise.withResolvers(), {claim} = f.store;
    const label = JSON.stringify([original,wording]);
    f.grant.text = original;
    const view = f.replies.open(target);
    f.store.claim = async (...args) => { await held.promise; return claim(...args); };
    const sending = view.submit("same");
    f.grant.text = wording;
    held.resolve();
    assert.equal(await sending,"denied",label);
    assert.equal(view.claimed(),false,label);
    assert.equal(f.saved.size,1,label);
    assert.equal(f.sent.length,0,label);
  }
});

test("an identifier that differs slightly is another one, during the save and in a record", async () => {
  for (const field of [...Object.keys(target),"contract","requestId","questionId","version","actor","device"])
    for (const [original,changed] of lookalikes(fixture().grant[field])) {
      const f = pages(), held = Promise.withResolvers(), {claim} = f.store;
      const label = JSON.stringify([field,original,changed]);
      const set = value => Object.assign(f.grant,{[field]:value},field === "actor" && {owner:value});
      set(original);
      const asked = Object.fromEntries(Object.keys(target).map(name => [name,f.grant[name]]));
      const view = f.replies.open(asked);
      f.store.claim = async (...args) => { await held.promise; return claim(...args); };
      const sending = view.submit("same");
      set(changed);
      held.resolve();
      assert.equal(await sending,"denied",label);
      assert.deepEqual([view.claimed(),f.sent.length,f.checked.length],[false,0,0],label);
      set(original);
      assert.equal(f.load().open(asked).state,"unknown",label);
      const [[slot,value]] = f.saved;
      f.saved.set(slot,JSON.stringify({...JSON.parse(value),[field]:changed}));
      assert.equal(f.load().open(asked),null,label);
    }
});

test("an answer that differs slightly from the sent one is refused", async () => {
  for (const [sent,other] of lookalikes("main").flatMap(pair => [pair,pair.toReversed()])) {
    const f = pages(), view = f.replies.open(target), label = JSON.stringify([sent,other]);
    assert.equal(await view.submit(sent),"accepted",label);
    assert.equal(f.sent[0].input.answers.q,sent,label);
    assert.equal(await view.submit(other),"denied",label);
    assert.equal(await view.submit(sent),"accepted",label);
    assert.equal(f.sent.length,1,label);
  }
});

test("a lost grant neither reads the store nor waits for a save", async () => {
  const f = pages(), views = [0,1].map(() => f.replies.open(target));
  f.store.claim = () => new Promise(() => {});
  views[0].submit("same");
  f.grant.authorized = false;
  assert.equal(await views[1].submit("same"),"denied");
  const other = pages(), stale = other.replies.open(target);
  let reads = 0;
  other.store.read = () => { reads++; return null; };
  other.grant.authorized = false;
  assert.equal(await stale.submit("answer"),"denied");
  assert.equal(reads,0);
});

test("a view claims an answer only once it is handed to the transport", async () => {
  const f = pages(), gate = Promise.withResolvers(), {claim} = f.store;
  f.store.claim = async (...args) => { await gate.promise; return claim(...args); };
  const view = f.replies.open(target), peer = f.replies.open(target);
  const sending = view.submit("answer");
  assert.equal(view.claimed(),false);
  gate.resolve();
  const respond = f.options.respondToUserInput;
  f.options.respondToUserInput = command => respond(command);
  assert.equal(await sending,"accepted");
  assert.deepEqual([view.claimed(),peer.claimed()],[true,false]);
});

test("a store that cannot be read is shown as blocked and recovers", async () => {
  const f = await unresolved(), {read} = f.store;
  f.store.read = () => { throw Error("private"); };
  const replies = f.load(), view = replies.open(target);
  assert.equal(view.state,"blocked");
  assert.equal(await view.submit("private answer"),"blocked");
  assert.equal(await view.check(),"blocked");
  f.grant.authorized = false;
  assert.equal(await view.submit("private answer"),"denied");
  assert.equal(replies.open(target),null);
  f.grant.authorized = true;
  f.grant.open = false;
  assert.equal(replies.open(target),null);
  f.store.read = read;
  assert.equal(replies.open(target).state,"unknown");
  assert.equal(f.checked.length,0);
  assert.equal(await view.check(),"accepted");
  assert.equal(f.sent.length,1);
});

test("another person's save neither delays nor answers a submit", async () => {
  const f = pages();
  f.store.claim = () => new Promise(() => {});
  const first = f.replies.open(target);
  Object.assign(f.grant,{actor:"second",owner:"second"});
  const second = f.replies.open(target);
  Object.assign(f.grant,{actor:"owner",owner:"owner"});
  first.submit("same");
  Object.assign(f.grant,{actor:"second",owner:"second"});
  for (const asking of [second.submit("same"),second.submit("other"),second.check()])
    assert.equal(await Promise.race([asking,new Promise(resolve => setImmediate(resolve,"waits"))]),"denied");
  assert.equal(f.sent.length+f.checked.length,0);
});

test("after another page saved first, the remaining views look up its operation", async t => {
  const f = pages(), gate = Promise.withResolvers(), {claim} = f.store;
  const slow = f.load({...f.store,claim:async (...args) => { await gate.promise; return claim(...args); }});
  const one = screen(t,slow), two = screen(t,slow), view = slow.open(target);
  one.input.value = two.input.value = "main";
  const clicked = [one.send.onclick(),two.send.onclick()], same = view.submit("main");
  one.panel.revoke();
  f.lost = true;
  f.offline = true;
  assert.equal(await f.load().open(target).submit("other"),"unknown");
  f.lost = f.offline = false;
  gate.resolve();
  await Promise.all(clicked);
  assert.equal(await same,"denied"); // The accepted answer is not this one.
  two.panel.update([row],true);
  assert.equal(two.send.textContent,"受理を照会");
  assert.equal(two.input.value,"main");
  f.checked.length = 0;
  await two.send.onclick();
  assert.match(two.result.textContent,/受理しました/);
  assert.deepEqual(f.checked,[f.sent[0].input.commandId]);
  assert.equal(f.sent.length,1);
});

test("a reloaded screen offers the lookup only, and another page's answer keeps a draft", async t => {
  const f = await unresolved();
  const reloaded = screen(t,f.load());
  assert.equal(reloaded.send.textContent,"受理を照会");
  assert.equal(reloaded.input.disabled,true);
  assert.equal(reloaded.input.value,"");
  await reloaded.send.onclick();
  assert.match(reloaded.result.textContent,/受理しました/);
  assert.equal(f.sent.length,1);

  const shared = pages(), here = screen(t,shared.load());
  here.input.value = "kept";
  shared.lost = shared.offline = true;
  assert.equal(await shared.load().open(target).submit("elsewhere"),"unknown");
  await here.send.onclick();
  assert.equal(here.input.value,"kept");
  assert.match(here.result.textContent,/別の画面.*未確認/);
  shared.offline = false;
  await here.send.onclick();
  assert.match(here.result.textContent,/受理しました/);
  assert.equal(here.input.value,"");
  assert.equal(shared.sent.length,1);
});

test("an answer that was saved but never sent is not reported as sent", async t => {
  for (const samePage of [true,false]) {
    const f = pages(), gate = Promise.withResolvers(), {claim} = f.store;
    const replies = f.load({...f.store,claim:async (...args) => { await gate.promise; return claim(...args); }});
    const view = screen(t,samePage ? replies : f.load());
    const saving = replies.open(target).submit("first");
    f.grant.open = false;
    gate.resolve();
    assert.equal(await saving,"blocked");
    f.grant.open = true;
    view.input.value = "second";
    await view.send.onclick();
    assert.equal(view.result.textContent,"別の画面の回答の受理が未確認のため、この内容は送れません。下書きは残しています。");
    assert.equal(view.input.value,"second");
    assert.equal(view.send.textContent,"受理を照会");
    assert.equal(f.sent.length,0);
  }
});

test("text that another page kept from being saved is a draft again", async t => {
  const f = pages(), gate = Promise.withResolvers(), {claim} = f.store;
  const view = screen(t,f.load({...f.store,claim:async (...args) => { await gate.promise; return claim(...args); }}));
  view.input.value = "mine";
  const clicked = view.send.onclick();
  f.lost = f.offline = true;
  assert.equal(await f.load().open(target).submit("other"),"unknown");
  gate.resolve();
  await clicked;
  assert.match(view.result.textContent,/別の画面.*送れません/);
  view.panel.update([],false);
  view.panel.update([row],true);
  assert.equal(view.input.value,"mine");
  assert.equal(view.send.textContent,"受理を照会");
  assert.equal(f.sent.length,1);
});

// The connection drops while the answer is being saved, and returns before or after the end.
for (const end of ["failed","refused","saved"]) for (const early of [true,false])
  test(`a disconnect during a save keeps only text that was never sent, ${end}, early=${early}`, async t => {
    const f = pages(), gate = Promise.withResolvers(), {claim} = f.store;
    const view = screen(t,f.load({...f.store,claim:async (...args) => {
      await gate.promise;
      if (end === "failed") throw Error("private");
      return claim(...args);
    }}));
    view.input.value = "mine";
    const clicked = view.send.onclick();
    f.lost = f.offline = true;
    if (end === "refused") assert.equal(await f.load().open(target).submit("other"),"unknown");
    view.panel.update([],false);
    assert.equal(view.input.value,"");
    if (early) {
      view.panel.update([row],true);
      assert.deepEqual([view.input.value,view.input.disabled,view.send.disabled],["mine",true,true]);
    }
    gate.resolve();
    await clicked;
    if (!early) view.panel.update([row],true);
    assert.equal(view.input.value,end === "saved" ? "" : "mine");
    assert.equal(view.input.disabled,end !== "failed");
    assert.equal(view.send.textContent,end === "failed" ? "返信する" : "受理を照会");
    assert.equal(f.sent.length,end === "failed" ? 0 : 1);
  });

test("an answer already sent does not cost the next question its draft", async t => {
  const f = screen(t);
  f.input.value = "first";
  await f.send.onclick();
  f.grant.version = "v2";
  f.panel.update([row],true);
  f.input.value = "next draft";
  f.panel.update([],false);
  f.panel.update([row],true);
  assert.equal(f.input.value,"next draft");
  assert.equal(f.sent.length,1);
});

// The connection stays up. The store fails once and recovers.
for (const broken of ["claim","read","refused"]) for (const lasting of [true,false])
  test(`a failed ${broken} on a connected screen keeps the text, lasting=${lasting}`, async t => {
    const f = pages(), store = {...f.store};
    const view = screen(t,f.load(f.store));
    view.input.value = "never sent";
    f.store[broken === "read" ? "read" : "claim"] = broken === "refused" ? async () => false
      : () => { throw Error("private"); };
    const clicked = view.send.onclick();
    if (!lasting) Object.assign(f.store,store);
    await clicked;
    assert.match(view.result.textContent,/送信していません.*下書きは残しています/);
    assert.equal(view.input.value,"never sent");
    assert.equal(view.elements["#reply"].hidden,false);
    view.panel.update([row],true);
    const unreadable = broken === "read" && lasting;
    assert.equal(view.input.value,"never sent");
    assert.deepEqual([view.input.disabled,view.send.disabled],[unreadable,unreadable]);
    if (unreadable) {
      const fresh = screen(t,f.load());
      assert.match(fresh.result.textContent,/記録を確認できない/);
      assert.deepEqual([fresh.input.disabled,fresh.send.disabled],[true,true]);
    }
    Object.assign(f.store,store);
    view.panel.update([row],true);
    assert.equal(view.input.value,"never sent");
    assert.equal(view.input.disabled,false);
    await view.send.onclick();
    assert.match(view.result.textContent,/受理しました/);
    assert.equal(view.input.value,"");
    assert.equal(f.sent.length,1);
  });

for (const offline of [true,false]) for (const patch of [{open:false},{authorized:false}])
  test(`text stopped after its save, offline=${offline} ${JSON.stringify(patch)}`, async t => {
    const f = pages(), gate = Promise.withResolvers(), {claim} = f.store;
    const view = screen(t,f.load({...f.store,claim:async (...args) => { await gate.promise; return claim(...args); }}));
    view.input.value = "never sent";
    const clicked = view.send.onclick(), original = {...f.grant};
    if (offline) view.panel.update([],false);
    Object.assign(f.grant,patch);
    gate.resolve();
    await clicked;
    if (!offline && "open" in patch) assert.match(view.result.textContent,/送信していません.*下書きは残しています/);
    Object.assign(f.grant,original);
    view.panel.update([row],true);
    // A live screen that lost its grant drops the draft, as without a store.
    const dropped = !offline && "authorized" in patch;
    assert.equal(view.input.value,dropped ? "" : "never sent");
    assert.equal(view.send.textContent,"受理を照会");
    assert.equal(f.sent.length,0);
  });

test("a failed save keeps the text when another view starts its own at once", async t => {
  const f = pages(), gate = Promise.withResolvers(), {claim} = f.store;
  let claims = 0, other;
  const shared = f.load({...f.store,claim:async (...args) => {
    if (!claims++) throw Error("private");
    await gate.promise;
    return claim(...args);
  }});
  const view = screen(t,{...shared,open:(...args) => {
    const reply = shared.open(...args);
    return reply && {...reply,submit:async text => {
      const value = await reply.submit(text);
      other = shared.open(target).submit("other");
      return value;
    }};
  }});
  view.input.value = "mine";
  await view.send.onclick();
  assert.equal(shared.open(target).state,"pending");
  assert.match(view.result.textContent,/送信していません.*下書きは残しています/);
  assert.deepEqual([view.input.value,view.input.disabled,view.send.disabled],["mine",true,true]);
  gate.resolve();
  assert.equal(await other,"accepted");
  assert.equal(f.sent.length,1);
});

test("a failed save for a question that closed meanwhile closes the editor", async t => {
  const f = pages(), gate = Promise.withResolvers();
  const view = screen(t,f.load({...f.store,claim:async () => { await gate.promise; return false; }}));
  view.input.value = "late";
  const clicked = view.send.onclick();
  f.grant.open = false;
  gate.resolve();
  await clicked;
  assert.equal(view.elements["#reply"].hidden,true);
  assert.match(view.elements["#notice"].textContent,/返信できません/);
  assert.equal(f.sent.length,0);
});
