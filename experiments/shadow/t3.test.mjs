import { test } from "node:test";
import assert from "node:assert/strict";
import { readTurns, callRows } from "./t3.mjs";

const host = {environmentId:"desk",threadId:"T",runId:"R",runAttemptId:"A",nodeId:"root",
  providerThreadId:"PT",providerInstanceId:"worker-1",driver:"codex",stage:"review"};
const complete = {usageScope:"main_agent", usageStatus:"complete", hasSubagents:false,
  inputTokens:120, cachedInputTokens:45, cacheCreationTokens:8, outputTokens:18, reasoningTokens:12};

function item(n, patch = {}, h = host) {
  const {threadId,runId,nodeId,providerInstanceId,driver,runAttemptId,providerThreadId} = h;
  const start = "2026-12-24T02:36:00Z", end = "2026-12-24T02:36:20Z";
  return {kind:"event",sequence:n,event:{id:"event-" + n,occurredAt:end,threadId,runId,nodeId,
    driver,providerInstanceId,type:"provider-turn.updated",payload:{
      id:"turn-x",ordinal:1,runAttemptId,providerThreadId,nodeId,nativeTurnRef:null,status:"completed",
      startedAt:start,completedAt:end,model:"reported",turnTokenUsage:complete,...patch}}};
}

test("One result per turn even with replay, intermediate updates and late usage correction", () => {
  const running = item(9,{status:"running",completedAt:null});
  const done = item(12);
  const revised = item(30,{turnTokenUsage:{...complete,inputTokens:126}});
  const batch = [done, running, revised, done];
  const [r] = readTurns(host,batch);
  assert.equal(r.mainTokens,144);
  const rows = callRows(host,batch,{requested_model:"different",rating:"hit",matched:true});
  assert.equal(rows.length,1);
  assert.equal(rows[0].call_tokens,144);
  assert.equal(rows[0].seconds,20);
  assert.equal(rows[0].actual_model,"reported");
  assert.equal(rows[0].requested_model,"different");
  assert.ok(!("matched" in rows[0]) && !("rating" in rows[0]));
  assert.equal(rows[0].call_id,callRows(host,[done])[0].call_id);
  assert.deepEqual(callRows(host,[running]),[]);
});

test("Cache, reasoning and child/compaction quantities are never added to main twice", () => {
  const record = { ...complete, hasSubagents:true, otherUsage:{inputTokens:35,outputTokens:9} };
  const input = [item(1,{turnTokenUsage:record})];
  const [r] = readTurns(host,input);
  assert.deepEqual(r.otherUsage,record.otherUsage);
  assert.equal(r.hasSubagents,true);
  assert.equal(callRows(host,input)[0].call_tokens,138);
});

test("Context counters, mixed models and unknowns cannot provide missing per-turn evidence", () => {
  const absent = item(1,{model:undefined,turnTokenUsage:undefined,tokenUsage:{usedTokens:500}});
  const [x] = callRows(host,[absent],{requested_model:"desired"});
  assert.equal(x.actual_model,null);
  assert.equal(x.call_tokens,null);
  const mixed = item(1,{turnTokenUsage:{...complete, models:["reported","second"]}});
  assert.equal(callRows(host,[mixed])[0].actual_model,null);
  assert.equal(readTurns(host,[mixed])[0].models.length,2);
  const unavailable = item(4,{turnTokenUsage:{usageScope:"main_agent",hasSubagents:false,
    usageStatus:"unavailable",models:["reported"]}});
  assert.equal(callRows(host,[unavailable])[0].call_tokens,null);
});

test("Failed / interrupted attempts stay in the denominator. Partial usage is not a complete cost", () => {
  const partial = item(3,{status:"interrupted",turnTokenUsage:{...complete,usageStatus:"partial"}});
  const failed = item(5,{id:"turn-y",ordinal:2,status:"failed"});
  const cancelled = item(6,{id:"turn-z",ordinal:3,status:"cancelled"});
  const rows = callRows(host,[partial,failed,cancelled]);
  assert.deepEqual(rows.map(r=>r.call_tokens),[null,138,138]);
  assert.equal(new Set(rows.map(r=>r.call_id)).size,3);
  assert.equal(readTurns(host,[partial])[0].inputTokens,120);
});

test("Neither local commands nor dropped prompts are scored as model calls", () => {
  const input = [item(1,{turnTokenUsage:{...complete,localCommand:true}}),
    item(2,{ordinal:2,id:"turn-y",promptDropped:true})];
  assert.deepEqual(readTurns(host,input).map(r=>r.mainTokens),[null,null]);
  assert.deepEqual(callRows(host,input),[]);
});

test("Distinct attempts and nine authorized environment/thread pairs stay separate", () => {
  const keys = new Set();
  for (let a = 1; a <= 3; a++) for (let b = 1; b <= 3; b++) {
    const h = {...host,environmentId:"pc-"+a,threadId:"T-"+b};
    const rows = callRows(h,[item(1,{},h),item(1,{},h)]);
    assert.equal(rows.length,1);
    keys.add(rows[0].call_id);
  }
  assert.equal(keys.size,9);
  const again = {...host, runAttemptId:"A2"};
  assert.notEqual(callRows(host,[item(1)])[0].call_id,
    callRows(again,[item(1,{},again)])[0].call_id);
});

test("Unverified attempts, another provider and non-root node are isolated", () => {
  for (const k of ["threadId","runId","runAttemptId","providerInstanceId","driver","providerThreadId","nodeId"]) {
    assert.throws(()=>callRows(host,[item(7,{},{...host,[k]:"foreign"})]));
  }
  assert.throws(()=>readTurns(host,[item(1,{runAttemptId:null})]));
  assert.throws(()=>readTurns(host,[{kind:"snapshot"}]));
  assert.throws(()=>readTurns(host,[{kind:"unknown-event",sequence:5,eventType:"future"}]));
});

test("Malformed records and same ID with inconsistent values fail without overwriting evidence", () => {
  for (const patch of [{reasoningTokens:44},{inputTokens:20},{outputTokens:undefined},{outputTokens:-1},
    {inputTokens:0.5},{usageScope:"all_agents"},{usageStatus:"other"}])
    assert.throws(()=>readTurns(host,[item(1,{turnTokenUsage:{...complete,...patch}})]));
  assert.throws(()=>readTurns(host,[item(1),item(1,{model:"different"})]));
  assert.throws(()=>readTurns(host,[item(1),item(2,{status:"running"})]));
});

test("Transcript, native session, request and arbitrary host metadata are stripped", () => {
  for (const driver of ["codex","claude","antigravity","opencode"]) {
    const h = {...host,driver,secret:"never-forward"};
    const row = item(1,{transcript:"never-forward",nativeTurnRef:{id:"never-forward"}},h);
    const result = callRows(h,[row],{prompt:"never-forward"});
    assert.equal(result[0].provider,driver);
    assert.ok(!JSON.stringify([result,readTurns(h,[row])]).includes("never-forward"));
  }
});

test("Pre-start cancellation remains visible but does not count as model execution", () => {
  const message = item(12, {status:"cancelled",startedAt:null,completedAt:null,turnTokenUsage:undefined});
  assert.equal(readTurns(host,[message])[0].status,"cancelled");
  assert.deepEqual(callRows(host,[message]),[]);
  const measured = item(13, {status:"cancelled",startedAt:null,completedAt:null});
  assert.equal(callRows(host,[measured])[0].call_tokens,138);
});
