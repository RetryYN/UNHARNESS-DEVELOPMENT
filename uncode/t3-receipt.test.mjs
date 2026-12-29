import test from "node:test";
import assert from "node:assert/strict";
import {readT3Receipt, reconcileTrip} from "./receipt.mjs";

const key = {contract:"demo", projectId:"p", environmentId:"east", threadId:"same",
  operation:"op", generation:1, target:"v1", run:"host", runId:"t3:run%3A1"};
const display = ["origin","list","detail","return"].map(stage => ({...key,stage}));
const item = (position, type = "user_message") =>
  ({position, type, itemId:"item-" + position, text:"private-body", commandOutput:"private-output"});
function page(items = [item(2),item(4,"assistant_message")], hasMore = false) {
  return {thread:{projectId:"p", threadId:"same", latestRunId:key.runId, runCount:4,
    title:"private-title", link:"[private-title](t3-thread://v2/east/same)", worktreePath:"/private/path"},
    recentRuns:[{runId:key.runId}], items, hasMore, nextPosition:items.at(-1)?.position ?? null};
}
const read = (...pages) => readT3Receipt(key, async () => pages.shift());

test("a failed continuation invalidates the whole observation, including the run count", async () => {
  for (const end of [() => null, () => {throw Error("private");}]) {
    const partial = await readT3Receipt(key, args => args.afterPosition < 0 ? page([item(1)],true) : end());
    assert.equal(partial,null);
    const result = reconcileTrip(display,await read(page()),partial);
    assert.equal(result.matched,false);
    assert.deepEqual(result.t3,{runs:null,received:null});
  }
});

test("thread counts do not imply operation receipts or disclose read payloads", async () => {
  const before = await readT3Receipt({...key, text:"private", sends:["private"]}, async args => {
    assert.deepEqual(args, {environmentId:"east",threadId:"same",view:"messages",afterPosition:-1,
      limit:100,runLimit:1,maxCharsPerItem:1});
    return page();
  });
  assert.deepEqual(before, {...key,starts:null,sends:null,reservations:null,postings:null,
    t3:{runs:4,received:1}});
  const after = await read(page());
  assert.deepEqual(reconcileTrip(display,before,after), {matched:true,starts:null,sends:null,
    reservations:null,additionalPostings:null,duplicatePostings:null,viewPostings:null,
    lostEdits:null,t3:{runs:0,received:0}});
  const extra = await read(page([item(2),item(5)]));
  assert.equal(reconcileTrip(display,before,extra).t3.received, 1);
  assert.equal(reconcileTrip(display,extra,before).t3.received, null);
});

test("missing metadata, incomplete pages or failed reads never become zero", async () => {
  const missing = page();
  delete missing.thread.runCount;
  delete missing.items;
  assert.deepEqual((await read(missing)).t3, {runs:null,received:null});
  assert.deepEqual((await read(page([]))).t3, {runs:4,received:0});
  for (const p of [{...page(),hasMore:undefined}, page([item(1),item(1)]), page([{}])]) {
    assert.deepEqual((await read(p)).t3, {runs:4,received:null});
  }
  assert.equal(await read(page([item(1)],true)),null);
  assert.equal(await read({...page([item(1)],true),nextPosition:-1}),null);
  assert.equal(await readT3Receipt(key, () => { throw Error("private"); }), null);
  const incomplete = await read(page([item(1)],true),page([]));
  assert.equal(incomplete,null);
  const report = reconcileTrip(display,incomplete,await read(page()));
  assert.deepEqual(report.t3,{runs:null,received:null});
});

test("unmapped host runs retain thread facts without matching an operation", async () => {
  const unbound = {...key, run:null};
  const before = await readT3Receipt(unbound, () => page());
  assert.deepEqual(before.t3, {runs:4,received:1});
  assert.equal(before.run, null);
  const report = reconcileTrip(display,before,await read(page()));
  assert.equal(report.matched,false);
  assert.deepEqual(report.t3,{runs:null,received:null});
  let reads = 0;
  assert.equal(await readT3Receipt({...key,target:"/private/path"},() => reads++),null);
  assert.equal(reads,0);
});

test("only a complete cursor chain counts messages, without inherited or synthetic entries", async () => {
  const cursors = [];
  const result = await readT3Receipt(key, ({afterPosition}) => {
    cursors.push(afterPosition);
    return afterPosition === -1 ? page([item(1),item(3,"assistant_message")],true) :
      page([item(4),{...item(5),visibility:"inherited"},{...item(8),visibility:"synthetic"}]);
  });
  assert.deepEqual(cursors, [-1,3]);
  assert.deepEqual(result.t3, {runs:4,received:2});
  assert.equal(await read(page([item(2)],true), page([item(2)])), null);
  assert.equal((await read(page([item(3),item(1)]))).t3.received, 2);
  const first = page([item(1)],true), last = page([item(2)]);
  first.thread.itemCount = 2;
  last.thread.itemCount = 3;
  assert.equal(await read(first,last),null);
});

test("foreign, moved and switched runs invalidate the observation even on a later page", async () => {
  for (const change of [{threadId:"other"}, {projectId:"other"}, {environmentId:"west"},
    {link:"[same](t3-thread://v2/west/same)"}, {movedTo:{}}, {archived:true},
    {latestRunId:"new"}, {latestRunId:null}]) {
    const invalid = page([item(4)]);
    Object.assign(invalid.thread,change);
    assert.equal(await read(page([item(1)],true), invalid), null);
  }
  const before = await read(page());
  const switched = display.map(entry => entry.stage === "detail" ? {...entry,runId:"other"} : entry);
  assert.equal(reconcileTrip(switched,before,await read(page())).matched,false);
});
