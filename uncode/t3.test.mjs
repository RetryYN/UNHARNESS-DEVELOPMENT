import {test} from "node:test";
import assert from "node:assert/strict";
import {openThread} from "./t3.mjs";

const target = {contract:"demo", projectId:"p", environmentId:"east", threadId:"mcp:t"};
function response(env = "east") {
  return {thread:{title:"private-title", threadId:"mcp:t", projectId:"p", latestRunId:"private-run",
    link:`[private-title](t3-thread://v2/${env}/mcp:t)`, status:"running", worktreePath:"private-path"},
    recentRuns:[{runId:"private-run", executedModel:"model-1"}], items:[{text:"private-message"}]};
}
function fixture() {
  const host = {allowed:true, reads:0, html:"", result:response()};
  host.view = openThread(target, {
    authorized: key => host.allowed && key.projectId === "p",
    async read(args) {
      assert.deepEqual(args, {environmentId:"east",threadId:"mcp:t",runLimit:1,limit:1,maxCharsPerItem:1});
      host.reads++;
      return host.result;
    },
    replace: html => { host.html = html; }
  });
  return host;
}

test("one scoped thread, no conversation, paths, run substitution or write calls", async () => {
  const h = fixture();
  await h.view.refresh();
  assert.match(h.html, /href="t3-thread:\/\/v2\/east\/mcp:t"/);
  assert.match(h.html, /実行中/);
  assert.match(h.html, /model-1/);
  assert.match(h.html, /実行ID<\/dt><dd>.*未確認/);
  assert.doesNotMatch(h.html, /private-|合格|残枠 0/);
  assert.equal(h.reads, 1);
});

test("identical title and thread in another environment, project, or moved copy never shown", async () => {
  for (const change of [{link:response("west").thread.link}, {projectId:"q"}, {threadId:"other"},
    {movedTo:{threadId:"new"}}, {archived:true}, {link:null}]) {
    const h = fixture();
    await h.view.refresh();
    Object.assign(h.result.thread, change);
    await h.view.refresh();
    assert.doesNotMatch(h.html, /mcp:t|private-|model-1|1件/);
  }
});

test("disconnect clears detail, reconnect checks the same run and rejects a replacement", async () => {
  const h = fixture();
  await h.view.refresh();
  const detail = h.html.match(/href="#run-[^"]+"/)[0];
  h.result = Promise.reject(new Error("private-error"));
  await h.view.refresh();
  assert.match(h.html, /一覧は未取得/);
  assert.doesNotMatch(h.html, /停止済み|private-|mcp:t/);
  h.result = response();
  await h.view.refresh();
  assert.ok(h.html.includes(detail));
  h.result.thread.latestRunId = "other";
  await h.view.refresh();
  assert.doesNotMatch(h.html, /mcp:t/);
  assert.match(h.html, /実行が切り替わりました/);
});

test("first run after idle is not a transport failure", async () => {
  const h = fixture();
  h.result.thread.latestRunId = null;
  await h.view.refresh();
  h.result = response();
  await h.view.refresh();
  assert.match(h.html, /実行が切り替わりました/);
  assert.doesNotMatch(h.html, /一覧は未取得|取得できませんでした/);
});

test("revocation clears rendered detail and denies subsequent reads", async () => {
  const h = fixture();
  await h.view.refresh();
  h.view.revoke();
  assert.equal(h.html, "");
  await h.view.refresh();
  assert.equal(h.reads, 1);
  assert.equal(h.html, "");
});

test("permission loss during read cannot publish stale content", async () => {
  const h = fixture();
  const pending = h.view.refresh();
  h.allowed = false;
  await pending;
  await h.view.refresh();
  assert.equal(h.html, "");
  assert.equal(h.reads, 1);
});

test("a late response cannot reopen a cleared screen or override a newer read", async () => {
  const h = fixture();
  let finish;
  h.result = new Promise(resolve => { finish = resolve; });
  const pending = h.view.refresh();
  h.result = null;
  await h.view.refresh();
  finish(response());
  await pending;
  assert.doesNotMatch(h.html, /mcp:t/);
  assert.match(h.html, /一覧は未取得/);
});

test("missing model and run stay unknown on repeated reads", async () => {
  const h = fixture();
  delete h.result.thread.latestRunId;
  h.result.thread.status = "waiting";
  await h.view.refresh();
  await h.view.refresh();
  assert.match(h.html, /mcp:t/);
  assert.doesNotMatch(h.html, /model-1|回答待ち 1件/);
});

test("only host-bound provider events can supply a missing executed model", async () => {
  const h = fixture();
  const binding = {environmentId:"east", threadId:"mcp:t", runId:"private-run", runAttemptId:"a",
    nodeId:"root", providerThreadId:"pt", providerInstanceId:"pi", driver:"d", stage:"review"};
  const event = {type:"provider-turn.updated", id:"event", threadId:"mcp:t", occurredAt:"2026-12-01T00:00:00Z",
    payload:{id:"turn", ordinal:1, nodeId:"root", runAttemptId:"a", providerThreadId:"pt",
      startedAt:null, completedAt:null, status:"running", model:"model-2"}};
  Object.assign(h.result, {recentRuns:[], binding, events:[{kind:"event", sequence:1, event}]});
  await h.view.refresh();
  assert.match(h.html, /model-2/);
  binding.environmentId = "west";
  await h.view.refresh();
  assert.doesNotMatch(h.html, /model-2/);
});
