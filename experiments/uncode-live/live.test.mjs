import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";

// The three entry points normally run in separate T3 directories. Exercise
// their actual callbacks with synchronous stream and page doubles, without IO.
function section(file,start,end,bindings,result) {
  const source = readFileSync(new URL(file,import.meta.url),"utf8");
  const from = source.indexOf(start), to = source.indexOf(end,from);
  assert.ok(from >= 0 && to > from,file);
  return Function(...Object.keys(bindings),source.slice(from,to)+"\nreturn "+result)(...Object.values(bindings));
}

const initial = {kind:"snapshot",snapshot:{eventLogId:"L",snapshotSequence:1,
  threads:[{id:"same",status:"running"}]}};
const marker = {kind:"synchronized",eventLogId:"L",throughSequence:1};
const done = {kind:"thread.updated",sequence:2,thread:{id:"same",status:"completed"}};

function stream(scenario) {
  const items = [initial,marker,done];
  const subscribe = section("host.mjs","const handlers =","const protocol =",{
    group:{toLayer:x=>x},rpc:{_tag:"shell"},sequence:1,
    process:{argv:[,,,,scenario],send:()=>{}},
    subscribeOrchestrationV2Shell:()=>({pipe:f=>f(items)}),
    Stream:{unwrap:x=>x,make:(...args)=>args,flatMap:f=>xs=>xs.flatMap(f),filter:f=>xs=>xs.filter(f)},
  },"handlers.shell");
  return subscribe({});
}

function receiver(positions=new Map()) {
  const frames = [];
  const receive = section("client.mjs","let snapshot, live","yield* client[rpc._tag]",{
    positions,current:1,generation:1,abort:new AbortController(),ledger:null,epoch:0,
    key:{environmentId:"east"},window:{markers:0,updates:0,observations:[]},
    follow:{runId:()=>"first"},deliver:frame=>frames.push(frame),scopeThreadShell:(_,row)=>row,
    applyShellStreamEvent:(snapshot,event)=>({...snapshot,snapshotSequence:event.sequence,
      threads:snapshot.threads.map(row=>row.id===event.thread.id ? event.thread : row)}),
  },"receive");
  return {frames,receive};
}

test("late snapshot and unrelated update cannot rewind the target, even on reconnect",()=>{
  const positions = new Map(), first = receiver(positions);
  const events = stream("late");
  assert.deepEqual(events,[initial,marker,done,initial,
    {...done,sequence:3,thread:{...done.thread,id:"other"}}]);
  events.forEach(first.receive);
  assert.deepEqual(first.frames.map(f=>[f.sequence,f.shells[0].status]),
    [[1,"running"],[2,"completed"],[3,"completed"]]);
  const retry = receiver(positions);
  [initial,marker,done].forEach(retry.receive);
  assert.deepEqual(retry.frames,[]);
});

test("a second snapshot at the same cursor cannot replace the completed row",()=>{
  const client = receiver();
  [initial,marker,done,{...initial,snapshot:{...initial.snapshot,snapshotSequence:2}}].forEach(client.receive);
  assert.equal(client.frames.length,2);
  assert.equal(client.frames.at(-1).shells[0].status,"completed");
});

test("without a snapshot neither a marker nor a delta is displayable",()=>{
  const events = stream("missing"), client = receiver();
  assert.deepEqual(events,[marker,done]);
  events.forEach(client.receive);
  assert.deepEqual(client.frames,[]);
});

test("the runner rejects stale text and lost detail after a matching observation",async()=>{
  let text = "完了", visible = true;
  const page = {waitForFunction:async(_,expected)=>assert.deepEqual(expected,[2,"synchronized",3,"first"]),
    locator:selector=>selector==="#content" ? {innerText:()=>text} : {isVisible:()=>visible}};
  const expectState = section("run.mjs","async function expectState","async function offline",
    {assert,page},"expectState");
  const check = ()=>expectState(2,"synchronized",3);
  await check();
  text = "実行中";
  await assert.rejects(check,assert.AssertionError);
  text = "完了";
  visible = false;
  await assert.rejects(check,assert.AssertionError);
});
