import test from "node:test";
import assert from "node:assert/strict";
import {mountPanel} from "./panel.mjs";
import {followPanel} from "./subscription.mjs";
import {reconcileTrip} from "./receipt.mjs";

const key = {environmentId:"east", projectId:"demo", threadId:"same"};
const row = {environmentId:"east", projectId:"demo", id:"same", title:"private",
  updatedAt:"2026-01-01T00:00:00Z", latestRun:{runId:"first", status:"running"}};
const other = {...row, latestRun:{runId:"replacement", status:"failed"}};
const snapshot = (sequence, shells = [row], generation = 1) =>
  ({kind:"snapshot", generation, sequence, shells});
const change = (sequence, shells) => ({...snapshot(sequence, shells), kind:"update"});
const connected = {phase:"connected", generation:1};
const denied = {phase:"blocked", lastFailure:{failureCause:"session_revoked"}};

function fixture(t, initial = connected, floor) {
  const elements = {};
  const root = {querySelector: name => elements[name] ??= {
    querySelector: name => root.querySelector(name), scrollTop:0, focus() {},
    toggleAttribute(_, value) { this.open = value; },
    replaceChildren() { this.innerHTML = ""; },
    showModal() { this.open = true; },
    close() { this.open = false; this.onclose?.(); },
  }};
  const host = {attachShadow:() => root, remove() { this.removed = true; }};
  globalThis.document = {createElement:() => host};
  t.after(() => delete globalThis.document);
  const screen = {edit:"unsaved", append() {}};
  const panel = mountPanel(screen, key);
  const content = elements["#content"];
  const f = {host, screen, elements, content, watched:0, detached:0,
    open() { elements["#launch"].onclick(); },
    select() { content.onclick({preventDefault() {},
      target:{closest:() => ({classList:{contains:() => true}})}}); }};
  f.follow = followPanel(panel, key, {
    floor, onBoundary:value => { f.boundary = value; },
    watchConnection(callback) {
      f.connection = callback;
      if (initial !== "silent") callback(initial);
      return () => f.detached++;
    },
    watchShell(callback) {
      f.watched++;
      f.push = callback;
      return () => f.detached++;
    },
  });
  t.after(f.follow.close);
  return f;
}

test("gap hides both views until a full snapshot, late updates never roll the run back", t => {
  const f = fixture(t);
  f.push(snapshot(4));
  f.open();
  f.select();
  f.push(change(6, [other]));
  assert.equal(f.content.innerHTML, "");
  f.push(change(5));
  f.push(snapshot(5));
  assert.equal(f.content.innerHTML, "");
  f.push(snapshot(8));
  assert.equal(f.elements.article.open, true);
  f.push(change(9, [other]));
  assert.equal(f.elements.article.open, false);
  f.select();
  f.push(change(9, [other]));
  f.push(snapshot(8));
  assert.equal(f.elements.article.open, true);
  assert.match(f.content.innerHTML, /実行失敗/);
  f.push(snapshot(1, [row], 2));
  f.push(snapshot(99, [other]));
  assert.equal(f.elements.article.open, false);
  assert.match(f.content.innerHTML, /実行中/);
});

test("disconnect retires callbacks, temporary absence restores only the selected target", t => {
  const f = fixture(t);
  const old = f.push;
  old(snapshot(3));
  f.open();
  f.select();
  f.connection({phase:"offline", generation:1});
  assert.equal(f.content.innerHTML, "");
  f.connection({...connected, generation:2});
  old(snapshot(30, [other]));
  assert.equal(f.content.innerHTML, "");
  f.push(snapshot(4, [{...other,environmentId:"west"}]));
  assert.equal(f.content.innerHTML, "");
  f.push(snapshot(5));
  assert.equal(f.elements.article.open, true);
  f.push(snapshot(6, [{...other,projectId:"elsewhere"}]));
  f.push(snapshot(7));
  assert.ok(f.host.removed);
  assert.equal(f.content.innerHTML, "");
});

function liveDetail(t) {
  t.mock.timers.enable({apis:["Date","setTimeout"], now:Date.parse(row.updatedAt)});
  const schedule = globalThis.setTimeout;
  const fired = t.mock.fn();
  const timer = t.mock.method(globalThis, "setTimeout", (callback, delay) =>
    schedule(() => { fired(); callback(); }, delay));
  t.after(() => timer.mock.restore());
  const f = fixture(t);
  f.push(snapshot(1));
  f.open();
  f.select();
  return Object.assign(f, {fired, timer, tick:ms => t.mock.timers.tick(ms)});
}

test("a live connection does not refresh a silent shell or lose the selected detail", t => {
  const f = liveDetail(t);
  f.tick(60000);
  f.connection(connected);
  assert.doesNotMatch(f.content.innerHTML, /観測が古く/);
  f.tick(1);
  assert.match(f.content.innerHTML, /観測が古く.*実行の停止を示すものではありません/);
  assert.equal(f.follow.status(), "live");
  assert.equal(f.follow.runId(), "first");
  assert.equal(f.elements.article.open, true);
  f.push(snapshot(2, [{...row, updatedAt:new Date().toISOString()}]));
  assert.doesNotMatch(f.content.innerHTML, /観測が古く/);
});

test("a disconnect hides a fresh shell immediately and cancels its deadline", t => {
  const f = liveDetail(t);
  f.tick(59000);
  const fresh = {...row, updatedAt:new Date().toISOString()};
  f.push(snapshot(2, [fresh]));
  assert.match(f.content.innerHTML, /実行中/);
  f.connection({phase:"offline", generation:1});
  assert.equal(f.content.innerHTML, "");
  assert.match(f.elements["#notice"].textContent, /接続/);
  f.push(snapshot(3, [fresh]));
  f.tick(60001);
  assert.equal(f.fired.mock.callCount(), 0);
  assert.equal(f.content.innerHTML, "");
  assert.equal(f.follow.status(), "offline");
});

test("independent revocation cancels the clock and both subscriptions", t => {
  const f = liveDetail(t);
  const scheduled = f.timer.mock.callCount();
  assert.ok(scheduled > 0);
  f.connection(denied);
  assert.ok(f.host.removed);
  assert.equal(f.elements.dialog.open, false);
  assert.equal(f.detached, 2);
  f.push(snapshot(2));
  f.connection(connected);
  f.tick(60001);
  assert.equal(f.fired.mock.callCount(), 0);
  assert.equal(f.timer.mock.callCount(), scheduled);
  assert.equal(f.content.innerHTML, "");
  assert.equal(f.watched, 1);
  assert.equal(f.follow.status(), "revoked");
});

test("a conflicting cursor or incomplete run cannot silently substitute a new selection", t => {
  const f = fixture(t);
  f.push(snapshot(1));
  f.open();
  f.select();
  f.push(snapshot(1, [other]));
  assert.equal(f.follow.status(), "conflict");
  assert.equal(f.content.innerHTML, "");
  f.push(snapshot(2, [{...row, latestRun:{status:"running"}}]));
  assert.equal(f.follow.runId(), null);
  assert.equal(f.content.innerHTML, "");
  f.push(change(4, [other]));
  f.push(snapshot(4, [other]));
  assert.equal(f.elements.article.open, false);
  assert.equal(f.follow.runId(), "replacement");
});

test("no notification, unavailable connection and inaccessible shell are distinct", t => {
  const f = fixture(t, "silent");
  assert.equal(f.follow.status(), "pending");
  assert.equal(f.watched, 0);
  f.connection(connected);
  f.push(null);
  assert.equal(f.follow.status(), "unavailable");
  f.connection(null);
  assert.equal(f.follow.status(), "connection-unavailable");
  assert.ok(f.host.removed);
  const refused = fixture(t, denied);
  assert.equal(refused.watched, 0);
  assert.equal(refused.detached, 1);
});

const binding = {...key, contract:"local", operation:"op", generation:1, target:"v1",
  run:"host-run", runId:"first"};
const receipt = () => ({...binding, starts:["initial"], sends:["sent"], reservations:["held"],
  postings:[{id:"posted", usage:"turn"}]});
test("list, detail and return match separate receiver observations and preserve the draft", t => {
  const f = fixture(t);
  const receiver = receipt();
  const before = structuredClone(receiver);
  const display = [];
  function observe(stage) {
    display.push({...binding, runId:f.follow.runId(), stage, edit:f.screen.edit});
  }
  f.push(snapshot(1));
  observe("origin");
  f.open();
  assert.ok(f.elements.dialog.open);
  assert.match(f.content.innerHTML, /実行中/);
  observe("list");
  f.select();
  f.push(change(2, [{...row,latestRun:{runId:"first",status:"completed"}}]));
  assert.equal(f.elements.article.open, true);
  assert.match(f.content.innerHTML, /完了/);
  observe("detail");
  f.elements["nav button"].onclick();
  assert.equal(f.elements.dialog.open, false);
  observe("return");
  const after = structuredClone(receiver);
  assert.deepEqual(reconcileTrip(display, before, after),
    {matched:true, starts:0, sends:0, reservations:0, additionalPostings:0,
      duplicatePostings:0, viewPostings:0, lostEdits:0});
});

const trace = () => ["origin","list","detail","return"].map(stage => ({...binding,stage,edit:"v1"}));
test("a conflicting cursor stays hidden even when the original snapshot is replayed", t => {
  const f = fixture(t);
  f.push(snapshot(1));
  f.push(snapshot(1,[other]));
  f.push(snapshot(1));
  assert.equal(f.follow.status(),"conflict");
  assert.equal(f.content.innerHTML,"");
  f.push(snapshot(2));
  assert.equal(f.follow.status(),"live");
});

test("late running frames cannot undo completion in either view of the same run", t => {
  const f = fixture(t);
  f.push(snapshot(1));
  f.open();
  f.select();
  f.push(change(2, [{...row,latestRun:{...row.latestRun,status:"completed"}}]));
  const completed = f.content.innerHTML;
  assert.match(completed,/完了/);
  for (const late of [snapshot(1),change(1,[row])]) {
    f.push(late);
    assert.equal(f.content.innerHTML,completed);
    assert.equal(f.elements.article.open,true);
  }
});

test("a contradictory stop request at the same cursor hides the stale status", t => {
  const f = fixture(t);
  f.push(snapshot(1));
  f.push(snapshot(1,[{...row,source:{latestRunId:"first",latestRunStopRequested:true}}]));
  assert.equal(f.follow.status(),"conflict");
  assert.equal(f.content.innerHTML,"");
});

test("same cursor cannot rewind completion, including a conflicting update", t => {
  const f = fixture(t);
  const completed = {...row,latestRun:{...row.latestRun,status:"completed"}};
  for (const send of [snapshot,change]) {
    const n = send === snapshot ? 1 : 2;
    f.push(snapshot(n,[completed]));
    f.push(send(n));
    assert.equal(f.follow.status(),"conflict");
    f.push(snapshot(n,[completed]));
    assert.equal(f.content.innerHTML,"");
  }
  f.push(snapshot(0,[row],2));
  assert.equal(f.follow.status(),"live");
});

test("temporary offline resumes only an identical full snapshot from the active watcher", t => {
  const f = fixture(t);
  f.push(snapshot(5));
  const old = f.push;
  f.follow.setOffline(true);
  f.follow.setOffline(false);
  old(snapshot(6,[other]));
  f.push(change(5,[row]));
  assert.equal(f.content.innerHTML,"");
  f.push(snapshot(5));
  assert.equal(f.follow.status(),"live");
  f.follow.setOffline(true);
  f.follow.setOffline(false);
  f.push(snapshot(5,[other]));
  assert.equal(f.follow.status(),"conflict");
  f.follow.setOffline(true);
  f.follow.setOffline(false);
  f.push(snapshot(5));
  assert.equal(f.content.innerHTML,"");
});

test("real reconnect during temporary offline still seals the old cursor", t => {
  const f = fixture(t);
  f.push(snapshot(5));
  f.follow.setOffline(true);
  f.connection({...connected,generation:2});
  f.follow.setOffline(false);
  f.push(snapshot(5));
  assert.equal(f.content.innerHTML,"");
  f.push(snapshot(6));
  assert.equal(f.follow.status(),"live");
});

test("blocked retires even a generation which never finished connecting", t => {
  const f = fixture(t,{phase:"connecting",generation:1});
  f.connection({phase:"blocked",generation:1});
  f.connection(connected);
  assert.equal(f.watched,0);
  f.connection({...connected,generation:2});
  assert.equal(f.watched,1);
});

test("restart needs a synchronized snapshot, not an old watcher, old session or delta", t => {
  const f = fixture(t);
  const confirmed = (connection,session,frame=snapshot(5)) => ({...frame,connection,session});
  f.push(confirmed(1,1));
  const old = f.push;
  f.connection({phase:"offline",generation:1});
  f.connection({...connected,generation:2});
  old(confirmed(2,2));
  f.push(confirmed(1,1));
  f.push(confirmed(2,1));
  f.push(confirmed(2,2,change(5,[row])));
  assert.equal(f.content.innerHTML,"");
  f.push(confirmed(2,2));
  assert.equal(f.follow.status(),"live");
  assert.equal(f.follow.runId(),"first");
  f.connection({phase:"offline",generation:2});
  f.connection({...connected,generation:3});
  f.push(confirmed(3,3,change(6,[row])));
  assert.equal(f.content.innerHTML,"");
  f.push(confirmed(3,3,snapshot(6)));
  assert.equal(f.follow.status(),"live");
});

test("resynchronization never clears conflicting evidence at the same position", t => {
  const f = fixture(t);
  f.push({...snapshot(5),connection:1,session:1});
  f.push(snapshot(5,[other]));
  f.connection({...connected,generation:2});
  f.push({...snapshot(5),connection:2,session:2});
  assert.equal(f.content.innerHTML,"");
});

test("wake cannot restore an unverified cursor, stale session or conflicting row", t => {
  const f = fixture(t);
  const id = {connection:1,session:1,ledger:"L"};
  const wake = {...id,kind:"synchronizing"};
  const live = {...snapshot(5),...id};
  f.push(live);
  f.push(wake);
  f.push({...live,kind:"update"});
  f.push({...live,session:0});
  assert.equal(f.content.innerHTML,"");
  f.push({...live,shells:[other]});
  assert.equal(f.follow.status(),"conflict");
  f.push(wake);
  f.push(live);
  assert.equal(f.content.innerHTML,"");
  f.push({...live,sequence:6});
  f.push(wake);
  f.connection({phase:"offline",generation:1});
  f.connection({...connected,generation:2});
  f.push({...wake,connection:2});
  f.push({...live,sequence:6,connection:2});
  assert.equal(f.content.innerHTML,"");
});

test("a rejected generation stays hidden when unrelated updates advance its cursor", t => {
  const f = fixture(t);
  const done = {...row,latestRun:{...row.latestRun,status:"completed"}};
  const send = (generation,n,item) => f.push({...snapshot(n,[item],generation),
    connection:1,session:1,ledger:"L"});
  send(1,1,row);
  send(1,2,done);
  assert.match(f.content.innerHTML,/完了/);
  send(2,1,row);
  assert.equal(f.follow.status(),"rollback");
  send(2,3,row);
  assert.equal(f.content.innerHTML,"");
  send(3,2,done);
  assert.match(f.content.innerHTML,/完了/);
});

const run = (runId,status,stopping=false) => ({...row,latestRun:{runId,status},
  source:{latestRunId:runId,latestRunStopRequested:stopping}});
const completed = run("first","completed"), running = run("first","running");
const second = run("second","running"), stopped = run("first","running",true);
const rolled = run("first","rolled_back"), absent = {...row,latestRun:null};
const later = item => ({...item,updatedAt:"2026-01-01T00:00:01Z"});

function bootstrap(t,history,boundary) {
  let f = fixture(t);
  history.forEach((item,i)=>f.push({...snapshot(6-history.length+i,[item]),
    ledger:"L",connection:1,session:1}));
  assert.equal(f.follow.status(),"live");
  const ready = {...connected,generation:2};
  if (boundary) {
    f.connection(boundary==="revoked" ? {...denied,generation:1} : null);
    assert.ok(f.host.removed);
    f = fixture(t,ready,f.boundary);
  } else {
    f.connection({phase:"offline",generation:1});
    f.connection(ready);
  }
  const identity = {ledger:"L",connection:2,session:2};
  f.push({...identity,kind:"synchronizing",generation:2});
  const send = (n,item,generation=2)=>f.push({...snapshot(n,[item],generation),...identity,
    rewind:{generation:2,bootstrap:true}});
  return {f,send};
}

// All ten non-idle projection statuses in T3 v0.1.18, including waiting.
const statuses = ["queued","preparing","starting","running","waiting",
  "completed","interrupted","failed","cancelled","rolled_back"];
for (const boundary of ["","revoked","unavailable"]) {
  test("older thread timestamps never replace a known or unseen run across "+(boundary || "reconnect"),t=>{
    const accepted = [];
    for (const id of ["first","unseen"]) for (const before of statuses) for (const after of statuses) {
      const current = later(run("first",before));
      const {f,send} = bootstrap(t,[current],boundary);
      send(6,run(id,after));
      if (f.content.innerHTML || f.follow.status()!=="rollback") {
        accepted.push([id,before,after]);
        continue;
      }
      send(7,current);
      assert.equal(f.content.innerHTML,"");
      send(7,current,3);
      assert.equal(f.follow.runId(),"first");
      assert.equal(f.follow.status(),"live");
    }
    assert.equal(accepted.length,0,JSON.stringify(accepted.slice(0,3)));
  });
}

test("an invalid timestamp cannot erase a known time, but a new ledger has its own clock",t=>{
  const {f,send} = bootstrap(t,[later(completed)]);
  send(6,{...second,updatedAt:"invalid"});
  assert.equal(f.follow.status(),"unconfirmed");
  assert.equal(f.content.innerHTML,"");
  f.push({...snapshot(1,[second],3),ledger:"M",connection:2,session:2});
  assert.equal(f.follow.runId(),"second");
});

test("a new run at an equal or newer timestamp is not an older selection",t=>{
  for (const item of [second,later(second)]) {
    const {f,send} = bootstrap(t,[completed]);
    send(6,item);
    assert.equal(f.follow.runId(),"second");
    assert.match(f.content.innerHTML,/実行中/);
  }
});

test("repeated rewinds cannot prove a skipped retry or a same-time queue change",t=>{
  for (const [history,item,recovery] of [
    [[run("first","failed")],later(running),later(completed)],
    [[completed,run("second","queued")],completed,later(completed)],
  ]) {
    const {f,send} = bootstrap(t,history);
    send(6,item);
    for (const generation of [3,4,5]) {
      assert.equal(f.content.innerHTML,"");
      f.connection({phase:"offline",generation:generation-1});
      f.connection({...connected,generation});
      f.push({...snapshot(generation+4,[generation===5 ? recovery : item],generation),
        rewind:{generation,bootstrap:true},
        ledger:"L",connection:generation,session:generation});
    }
    assert.match(f.content.innerHTML,/完了/);
  }
});

test("an unmarked reconnect must still verify a retry or queue change held during rewind",t=>{
  for (const [history,item,confirmed] of [
    [[run("first","failed")],later(running),later(run("first","preparing"))],
    [[completed,run("second","queued")],completed,later(completed)],
  ]) {
    const {f,send} = bootstrap(t,history);
    send(6,item);
    assert.equal(f.follow.status(),"unconfirmed");
    f.connection({phase:"offline",generation:2});
    f.connection({...connected,generation:3});
    f.push({...snapshot(7,[item],3),ledger:"L",connection:3,session:3});
    assert.equal(f.follow.status(),"unconfirmed");
    assert.equal(f.content.innerHTML,"");
    f.push({...snapshot(8,[confirmed],3),ledger:"L",connection:3,session:3});
    assert.equal(f.follow.status(),"live");
    assert.equal(f.follow.runId(),item.latestRun.runId);
  }
});

// Expected results are explicit for ordinary delivery, reconnect and rewind.
// Each case includes an independent follow-up at a higher cursor.
const failed = run("first","failed"), interrupted = run("first","interrupted");
const preparing = run("first","preparing"), queued = run("first","queued");
const show = "live", wait = "unconfirmed", reject = "rollback";

const marked = {generation:2,bootstrap:true};
const frame = (generation,n,item,rewind,connection=1) => ({
  ...snapshot(n,item ? [item] : [],generation),ledger:"L",connection,session:connection,rewind,
});

for (const mode of ["navigate","reconnect","revoked","unavailable"]) {
  test("inactive ledger retains its own cursor and completion across "+mode,t=>{
    const f = fixture(t);
    f.push(frame(1,8,completed));
    f.open();
    f.select();
    f.push({...frame(2,1,second),ledger:"M"});
    assert.equal(f.follow.runId(),"second");
    assert.equal(f.elements.article.open,false);
    const late = f.push;
    const id = mode === "navigate" ? 1 : 2;
    const ready = {...connected,generation:id};
    let next = f;
    if (mode === "reconnect") f.connection(ready);
    else {
      if (mode === "navigate") f.follow.close();
      else f.connection(mode === "revoked" ? denied : null);
      next = fixture(t,ready,structuredClone(f.boundary));
    }
    late(frame(8,100,running));
    next.push(frame(3,4,running,undefined,id));
    assert.equal(next.content.innerHTML,"");
    assert.equal(next.follow.runId(),null);
    next.push(frame(4,9,running,undefined,id));
    assert.equal(next.follow.status(),"unconfirmed");
    next.push(frame(4,10,completed,undefined,id));
    assert.match(next.content.innerHTML,/完了/);
    next.push({...frame(5,0,running,undefined,id),ledger:"M"});
    assert.equal(next.content.innerHTML,"");
    next.push({...frame(6,0,running,undefined,id),ledger:"new"});
    assert.match(next.content.innerHTML,/実行中/);
  });
}

test("navigation cannot restore an older generation, lower cursor or a completed run as active",t=>{
  const f = fixture(t);
  f.push(frame(2,8,completed));
  f.follow.close();
  for (const stale of [frame(1,100,running),frame(2,4,running),frame(2,8,running),frame(3,9,running)]) {
    const next = fixture(t,connected,f.boundary);
    next.push(stale);
    assert.equal(next.content.innerHTML,"");
    next.push(frame(4,10,second));
    assert.equal(next.follow.runId(),"second");
  }
  const same = fixture(t,connected,f.boundary);
  same.push(frame(2,8,completed));
  assert.match(same.content.innerHTML,/完了/);
});

// g1 accepts a target. g2 is either observed or skipped. The marker can
// persist into g3, even when g3 did not itself rewind the upstream cursor.
for (const [outcome,first,middle,candidate,withoutMark,withMark] of [
  [show,failed,failed,later(running),show,show],
  [reject,later(completed),running,running,wait,reject],
  [reject,later(second),completed,completed,wait,reject],
  [wait,failed,later(running),later(running),wait,wait],
  ["unseen",later(run("second","completed")),null,running,show,reject],
]) for (const marker of [undefined,marked]) for (const path of ["direct","gap","missing"]) {
  test([outcome,first.latestRun.runId,marker ? "retained" : "absent",path].join(" "),t=>{
    for (const remount of [false,true]) {
      let f = fixture(t);
      f.push(frame(1,5,first));
      if (middle) {
        f.push(frame(2,6,middle,marked));
        assert.equal(f.follow.status(),outcome);
      }
      if (remount) {
        f.connection(denied);
        f = fixture(t,{...connected,generation:2},f.boundary);
      }
      const send = (g,n,item)=>frame(g,n,item,marker,remount ? 2 : 1);
      if (path !== "direct") {
        f.push({...send(3,7,null),kind:path === "gap" ? "update" : "snapshot"});
        assert.equal(f.content.innerHTML,"");
      }
      f.push(send(3,path === "missing" ? 8 : 7,candidate));
      const expected = marker ? withMark : withoutMark;
      assert.equal(f.follow.status(),expected);
      assert.equal(!!f.content.innerHTML,expected===show);
      f.push(send(expected===reject ? 4 : 3,9,later(run("third","running"))));
      assert.equal(f.follow.runId(),"third");
    }
  });
}

test("a gap position cannot confirm a target during or before a rewind",t=>{
  for (const [before,pending,gapGeneration] of [[failed,true,2],[later(second),false,2],[later(second),false,1]]) {
    const f = fixture(t);
    f.push(frame(1,5,before));
    if (pending) f.push(frame(2,6,later(running),marked));
    const n = pending || gapGeneration===1 ? 7 : 6;
    f.push({...frame(gapGeneration,n,null,gapGeneration===2 ? marked : undefined),kind:"update"});
    assert.equal(f.follow.status(),"gap");
    f.push({kind:"synchronizing",connection:1,session:1,generation:2});
    f.push(frame(2,n,pending ? later(running) : running,marked));
    assert.equal(f.content.innerHTML,"");
    assert.equal(f.follow.status(),pending ? wait : reject);
    f.push(frame(3,n+1,later(completed),marked));
    assert.equal(f.follow.status(),show);
  }
});

test("a missing snapshot or a delta cannot discharge a rewind before the marker disappears",t=>{
  for (const missing of [frame(2,6,null,marked),{...frame(2,6,later(second),marked),kind:"update"}]) {
    const f = fixture(t);
    f.push(frame(1,5,later(second)));
    f.push(missing);
    assert.equal(f.content.innerHTML,"");
    f.push(frame(3,7,running));
    assert.equal(f.follow.status(),wait);
    f.push(frame(3,8,later(second)));
    assert.equal(f.follow.status(),show);
  }
});

test("a generation jump alone does not prove a rewind after a tab resumes",t=>{
  for (const marker of [undefined,{generation:1,bootstrap:true}]) {
    for (const [history,next] of [[[failed],later(running)],[[completed,run("second","queued")],completed],
      [[later(running)],completed]]) {
      const f = fixture(t);
      history.forEach((item,i)=>f.push(frame(1,4+i,item)));
      f.follow.setOffline(true);
      f.follow.setOffline(false);
      f.push(frame(3,7,next,marker));
      assert.equal(f.follow.status(),show);
    }
  }
});

const transitions = [
  // history, candidate, rewind expectations for later / equal / earlier / invalid
  [[failed],running,wait,reject,reject,wait],
  [[interrupted],running,wait,reject,reject,wait],
  [[failed],preparing,show,wait,reject,wait],
  [[completed,run("second","queued")],completed,show,wait,reject,wait],
  [[queued],absent,show,wait,reject,wait],
  [[stopped],running,wait,reject,reject,wait],
  [[running],completed,show,show,reject,wait],
  [[running],queued,show,reject,reject,wait],
  [[running],preparing,show,reject,reject,wait],
  [[running],run("first","starting"),show,reject,reject,wait],
  [[completed],failed,show,reject,reject,wait],
  [[failed],completed,show,reject,reject,wait],
  [[preparing],running,show,show,reject,wait],
  [[completed],rolled,show,show,reject,wait],
  [[completed],second,show,show,reject,wait],
];
const times = [later(row).updatedAt,row.updatedAt,"2025-12-31T23:59:59Z","invalid",null];
for (const path of ["ordinary","reconnect","rewind"]) {
  test(path+" transitions and subsequent confirmed updates",t=>{
    for (const [history,candidate,...marked] of transitions) for (const [i,updatedAt] of times.entries()) {
      const f = fixture(t);
      const push = (n,value,g,rewind) => f.push({...snapshot(n,[value],g),ledger:"L",
        connection:g,session:g,rewind:rewind ? {generation:g,bootstrap:true} : undefined});
      history.forEach((value,index)=>push(6-history.length+index,value,1));
      const g = path==="ordinary" ? 1 : 2;
      if (g===2) {
        f.connection({phase:"offline",generation:1});
        f.connection({...connected,generation:g});
      }
      push(6,{...candidate,updatedAt},g,path==="rewind");
      const expected = path==="rewind" ? marked[Math.min(i,3)] : show;
      const label = JSON.stringify([history.at(-1).latestRun,candidate.latestRun,updatedAt]);
      assert.equal(f.follow.status(),expected,label);
      assert.equal(!!f.content.innerHTML,expected===show,label);
      const fresh = later(run("third","running"));
      push(7,fresh,g);
      if (expected===reject) {
        assert.equal(f.content.innerHTML,"");
        f.connection({...connected,generation:3});
        push(8,fresh,3);
      }
      assert.equal(f.follow.runId(),"third",label);
      assert.match(f.content.innerHTML,/実行中/);
    }
  });
}

test("ordinary repeated reconnects can resume a retry or a clock correction",t=>{
  for (const [start,item] of [[failed,later(running)],[later(running),completed]]) {
    const f = fixture(t);
    f.push({...snapshot(5,[start]),ledger:"L",connection:1,session:1});
    for (const g of [2,3,4]) {
      f.connection({...connected,generation:g});
      f.push({...snapshot(6,[item],g),ledger:"L",connection:g,session:g});
      assert.equal(f.follow.status(),"live");
    }
  }
});

test("a remount does not write into the previous boundary",t=>{
  const f = fixture(t);
  f.push({...snapshot(5,[completed]),ledger:"L",connection:1,session:1});
  f.connection(denied);
  const next = fixture(t,{...connected,generation:2},f.boundary);
  next.push({...snapshot(6,[second],2),ledger:"L",connection:2,session:2});
  assert.equal(next.follow.runId(),"second");
  assert.deepEqual([...f.boundary.history.runs.keys()],["first"]);
  assert.equal(f.boundary.history.latest,"first");
});

test("a pending rewind needs a later snapshot, not an equal cursor or lone delta",t=>{
  const {f,send} = bootstrap(t,[failed]);
  send(6,later(running));
  assert.equal(f.follow.status(),"unconfirmed");
  const id = {connection:2,session:2,ledger:"L",generation:2};
  f.push({...snapshot(6,[completed]),...id});
  assert.equal(f.content.innerHTML,"");
  f.push({...change(7,[completed]),...id});
  assert.equal(f.content.innerHTML,"");
  f.push({...snapshot(8,[completed]),...id});
  assert.equal(f.follow.status(),"unconfirmed");
  f.push({...snapshot(9,[later(completed)]),...id});
  assert.match(f.content.innerHTML,/完了/);
});

test("a retained marker does not turn later live updates into another rewind",t=>{
  const {f,send} = bootstrap(t,[failed]);
  send(6,failed);
  send(7,later(running));
  assert.match(f.content.innerHTML,/実行中/);
  send(8,completed);
  assert.match(f.content.innerHTML,/完了/);
});

test("normal updates keep the same generation live through retry, queue and stop changes",t=>{
  for (const items of [[failed,preparing,later(running),later(completed),later(second)],
    [interrupted,later(running),later(completed),later(second)],
    [completed,run("second","queued"),completed,run("third","running")],
    [stopped,later(running),later(completed)]]) {
    const f = fixture(t);
    items.forEach((item,i)=>{
      f.push({...snapshot(5+i,[item]),ledger:"L",connection:1,session:1});
      assert.equal(f.follow.status(),"live");
      assert.equal(f.follow.runId(),item.latestRun.runId);
    });
  }
});

for (const [name,history,stale] of [
  ["older ended run",[completed,run("second","completed")],later(running)],
  ["older run still active",[completed,second],later(running)],
  ["checkpoint reversal",[completed,rolled],later(completed)],
  ["older selection",[completed,second],completed],
  ["ended run",[completed],running],
  ["missing run",[completed],absent],
  ["lost stop request",[stopped],running],
]) for (const boundary of ["","revoked","unavailable"]) {
  test("reject "+name+" across "+(boundary || "reconnect")+" until a fresh snapshot",t=>{
    const {f,send} = bootstrap(t,history,boundary);
    send(6,stale);
    assert.equal(f.content.innerHTML,"");
    assert.equal(f.follow.runId(),null);
    send(7,history.at(-1));
    assert.equal(f.content.innerHTML,"");
    send(7,history.at(-1),3);
    assert.equal(f.follow.runId(),history.at(-1).latestRun.runId);
    assert.equal(f.follow.status(),"live");
  });
}

for (const previous of [running,completed]) test("bootstrap conflict seals generation after "+previous.latestRun.status,t=>{
  const {f,send} = bootstrap(t,[previous]);
  const failed = run("first","failed");
  send(5,failed);
  assert.equal(f.content.innerHTML,"");
  send(6,failed);
  assert.equal(f.content.innerHTML,"");
  send(5,previous,3);
  assert.equal(f.follow.status(),"live");
});

test("a newer queue change can reveal a previous run or hide the only held run",t=>{
  for (const [history,item] of [[[completed,second],completed],
    [[completed,run("second","queued")],completed],[[run("first","queued")],absent]]) {
    const {f,send} = bootstrap(t,history);
    send(6,later(item));
    assert.equal(f.follow.status(),"live");
    assert.equal(f.follow.runId(),item.latestRun?.runId ?? null);
  }
});

test("workspace preparation retry can cancel a previous interrupt on the same run",t=>{
  const {f,send} = bootstrap(t,[run("first","interrupted",true)]);
  send(6,later(run("first","preparing")));
  assert.equal(f.follow.status(),"live");
  send(7,later(running));
  assert.match(f.content.innerHTML,/実行中/);
});

function reconnectCompleted(t, syncing) {
  const f = fixture(t);
  const done = {...row,latestRun:{...row.latestRun,status:"completed"}};
  f.push({...snapshot(5,[done]),ledger:"L",connection:1,session:1});
  f.open();
  f.select();
  assert.match(f.content.innerHTML,/完了/);
  f.connection({phase:"offline",generation:1});
  f.connection({...connected,generation:2});
  const identity = {ledger:"L",connection:2,session:2};
  if (syncing) f.push({...identity,kind:"synchronizing",generation:2});
  const send = (n,item,generation=2) => f.push({...snapshot(n,[item],generation),...identity,
    rewind:{generation:2,bootstrap:true}});
  return {f,send,done};
}

// A stale HTTP row followed only by a completion marker and a batched
// unrelated update have the same projection at the subscription boundary.
for (const syncing of [true,false]) test("bootstrap cannot reopen a completed run at a later cursor, sync="+syncing,t=>{
  const {f,send,done} = reconnectCompleted(t,syncing);
  send(6,row);
  assert.equal(f.content.innerHTML,"");
  assert.equal(f.follow.runId(),null);
  send(7,row);
  assert.equal(f.content.innerHTML,"");
  send(5,done,3);
  assert.match(f.content.innerHTML,/完了/);
});

for (const status of ["failed","cancelled","interrupted","rolled_back"]) {
  test("a bootstrap cannot restart the same run after "+status,t=>{
    const f = fixture(t);
    const ended = {...row,latestRun:{...row.latestRun,status}};
    f.push({...snapshot(5,[ended]),ledger:"L",connection:1,session:1});
    assert.equal(f.follow.runId(),"first");
    assert.ok(f.content.innerHTML);
    f.connection({phase:"offline",generation:1});
    f.connection({...connected,generation:2});
    f.push({...snapshot(6,[row],2),ledger:"L",connection:2,session:2,
      rewind:{generation:2,bootstrap:true}});
    assert.equal(f.follow.status(),"rollback");
    assert.equal(f.content.innerHTML,"");
  });
}

test("checkpoint rollback keeps the row and allows the next run in the same generation",t=>{
  const f = fixture(t);
  for (const [n,runId,status] of [[5,"first","completed"],[6,"first","rolled_back"],
    [7,"second","running"],[8,"second","completed"]]) {
    f.push({...snapshot(n,[{...row,latestRun:{runId,status}}]),ledger:"L",connection:1,session:1});
    assert.equal(f.follow.status(),"live");
    assert.equal(f.follow.runId(),runId);
    assert.ok(f.content.innerHTML);
    if (status==="rolled_back") assert.doesNotMatch(f.content.innerHTML,/実行中|完了|停止済み/);
    else assert.match(f.content.innerHTML,status==="running" ? /実行中/ : /完了/);
  }
});

test("an equal-position bootstrap conflict cannot escape through the next update",t=>{
  const {f,send} = reconnectCompleted(t,true);
  send(5,row);
  assert.equal(f.content.innerHTML,"");
  send(6,row);
  assert.equal(f.content.innerHTML,"");
});

for (const n of [5,6]) test("a synchronized bootstrap restores completion at position "+n,t=>{
  const {f,send,done} = reconnectCompleted(t,true);
  send(n,done);
  assert.match(f.content.innerHTML,/完了/);
  assert.equal(f.elements.article.open,true);
  send(n+1,{...row,latestRun:{runId:"second",status:"running"}});
  assert.equal(f.follow.runId(),"second");
  assert.match(f.content.innerHTML,/実行中/);
  assert.equal(f.elements.article.open,false);
});

test("a conflicting ledger switch can recover on a later connection", t => {
  const f = fixture(t);
  const send = (id,n,item) => f.push({...snapshot(n,[item]),connection:id,session:id,ledger:id===1?"L":"M"});
  send(1,5,row);
  f.connection({...connected,generation:2});
  send(2,5,other);
  assert.equal(f.follow.status(),"conflict");
  send(2,6,other);
  assert.equal(f.content.innerHTML,"");
  f.connection({...connected,generation:3});
  send(3,7,other);
  assert.equal(f.follow.runId(),"replacement");
});

test("a new shell generation cannot rewind the same event log", t => {
  const f = fixture(t);
  const done = {...row,latestRun:{runId:"first",status:"completed"}};
  f.push({...snapshot(8,[done]),ledger:"A",connection:1,session:1});
  f.connection({...connected,generation:2});
  f.push({...snapshot(1,[row],2),ledger:"A",connection:2,session:2});
  assert.equal(f.content.innerHTML,"");
  f.push({...snapshot(8,[done],2),ledger:"A",connection:2,session:2});
  assert.equal(f.content.innerHTML,"");
  f.push({...snapshot(8,[done],3),ledger:"A",connection:2,session:2});
  assert.match(f.content.innerHTML,/完了/);
  f.connection({...connected,generation:3});
  f.push({...snapshot(1,[row],4),ledger:"B",connection:3,session:3});
  assert.match(f.content.innerHTML,/実行中/);
});

test("a restarted server can confirm an unchanged cache under a new event log id", t => {
  const f = fixture(t);
  f.push({...snapshot(9),ledger:"A",connection:1,session:1});
  f.connection({phase:"offline",generation:1});
  f.connection({...connected,generation:2});
  f.push({...snapshot(9),ledger:"B",connection:2,session:1});
  assert.equal(f.content.innerHTML,"");
  f.push({...snapshot(9),ledger:"B",connection:2,session:2});
  assert.equal(f.follow.status(),"live");
  f.push({...snapshot(10,[other]),ledger:"B",connection:2,session:2});
  assert.equal(f.follow.runId(),"replacement");
});

test("fresh connection still needs a newer shell cursor", t => {
  const f = fixture(t);
  f.push(snapshot(5));
  f.connection({phase:"offline",generation:1});
  f.connection({...connected,generation:2});
  f.push(snapshot(5));
  assert.equal(f.content.innerHTML,"");
  f.push(snapshot(6));
  assert.equal(f.follow.status(),"live");
});

test("late connected cannot revive an offline generation; connecting may complete normally", t => {
  const f = fixture(t);
  f.push(snapshot(5));
  f.connection({phase:"offline",generation:1});
  f.connection(connected);
  f.push(snapshot(6));
  assert.equal(f.watched,1);
  assert.equal(f.follow.status(),"offline");
  f.connection({phase:"connecting",generation:2});
  f.connection({...connected,generation:2});
  f.push(snapshot(1,[row],2));
  assert.equal(f.watched,2);
  assert.equal(f.follow.status(),"live");
  f.connection({...denied,generation:1});
  f.push(snapshot(999,[other],1));
  assert.equal(f.follow.status(),"live");
  assert.equal(f.follow.runId(),"first");
});

test("new usage is an additional posting even without a duplicate usage ID", () => {
  const after = receipt();
  after.postings.push({id:"posted2",usage:"other"});
  const report = reconcileTrip(trace(),receipt(),after);
  assert.equal(report.additionalPostings,1);
  assert.equal(report.duplicatePostings,0);
  assert.equal(report.viewPostings, null);
});

test("missing or changed draft in the middle cannot prove preservation", () => {
  for (const value of [null,"corrupt"]) {
    const display = trace();
    display[1].edit = value;
    assert.equal(reconcileTrip(display,receipt(),receipt()).lostEdits,value ? 1 : null);
  }
});

test("replayed receipts are distinct from additional effects and duplicate charges", () => {
  const display = trace();
  display.at(-1).edit = "v2";
  const after = receipt();
  after.starts.push("initial","unexpected");
  after.sends.push("extra");
  after.reservations.push("extra");
  after.postings.push({id:"posted",usage:"turn"}, {id:"new",usage:"turn"}, {id:"next",usage:"second"});
  assert.deepEqual(reconcileTrip(display, receipt(), after),
    {matched:true, starts:1, sends:1, reservations:1, additionalPostings:2,
      duplicatePostings:1, viewPostings:null, lostEdits:1});
});

test("incomplete records, different revisions or an unrelated operation cannot prove zero", () => {
  const display = trace();
  delete display[0].edit;
  const after = {...receipt(), sends:null, reservations:["replaced"], postings:undefined};
  assert.deepEqual(reconcileTrip(display, receipt(), after),
    {matched:true, starts:0, sends:null, reservations:null, additionalPostings:null,
      duplicatePostings:null, viewPostings:null, lostEdits:null});
  for (const field of Object.keys(binding)) {
    const mismatch = {...receipt(), [field]:"wrong"};
    assert.equal(reconcileTrip(trace(), receipt(), mismatch).starts, null);
  }
  display[2].runId = "other";
  assert.equal(reconcileTrip(display, receipt(), receipt()).matched, false);
  assert.equal(reconcileTrip(trace().slice(1), receipt(), receipt()).matched, false);
  assert.equal(reconcileTrip(trace(), null, null).matched, false);
});
