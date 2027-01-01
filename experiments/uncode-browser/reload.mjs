// Run a copy from the isolated development directory, with the repository root as cwd.
// Uses the real IndexedDB of an empty profile: reloads, two pages and a newer version.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {freemem} from "node:os";
import {chromium} from "playwright-core";
import {answer,stored} from "./fixture.mjs";

const GiB = 1024 ** 3;
assert.ok(freemem() >= 3*GiB, "not enough free memory");
const browser = await chromium.launch(process.env.BROWSER_PATH
  ? {executablePath: process.env.BROWSER_PATH}
  : {channel: process.env.BROWSER_CHANNEL || "msedge"});
const monitor = setInterval(() => {
  if (freemem() < 2*GiB) {
    clearInterval(monitor);
    console.error("Stopping the browser: less than 2 GiB of free memory");
    process.exitCode = 1;
    void browser.close();
  }
}, 500);
try {
  const context = await browser.newContext({serviceWorkers:"block"});
  context.setDefaultTimeout(5000);
  await context.route("**/*", route => {
    const reply = answer(route.request().url(),{stored},name => readFileSync("uncode/"+name));
    return reply ? route.fulfill(reply) : route.abort();
  });
  // The receiver accepts the command, but the page never learns of it.
  const sent = [], lookups = [];
  await context.exposeFunction("respond", ({environmentId,input:{commandId,threadId,requestId}}) => {
    sent.push({commandId,threadId,requestId,environmentId,accepted:true});
    throw Error("lost response");
  });
  let reachable = false;
  await context.exposeFunction("lookup", id => {
    lookups.push(id);
    return reachable ? sent.find(row => row.commandId === id) : null;
  });
  const errors = [];
  const load = page => page.waitForFunction(() => window.ready);
  async function open() {
    const page = await context.newPage();
    page.on("pageerror", error => errors.push(error.message));
    await page.goto("https://fixture.invalid/stored");
    await load(page);
    assert.equal(await page.evaluate(() => store.status()),"ready");
    return page;
  }
  const submit = (page,thread) => page.evaluate(id => reply(id).submit("送る回答"),thread);
  const state = (page,thread) => page.evaluate(id => reply(id)?.state,thread);
  const a = await open(), b = await open();

  assert.equal(await submit(a,"reload"),"unknown");
  await a.reload();
  await load(a);
  assert.equal(await state(a,"reload"),"unknown");
  assert.equal(await submit(a,"reload"),"denied");
  reachable = true;
  assert.equal(await a.evaluate(() => reply("reload").check()),"accepted");
  assert.equal(sent.length,1);
  assert.ok(lookups.length && lookups.every(id => id === sent[0].commandId));
  console.log("reload: one dispatch, accepted by lookup");

  // b loaded before a saved, so it still offers the question, but cannot send.
  assert.equal(await state(b,"reload"),"ready");
  assert.equal(await submit(b,"reload"),"denied");
  assert.equal(await state(b,"reload"),"unknown");
  assert.equal(sent.length,1);
  console.log("stale page: refused, then lookup only");

  reachable = false;
  for (let i = 0; i < 50; i++) {
    const thread = "race-"+i;
    const results = await Promise.all([a,b].map(page => submit(page,thread)));
    assert.deepEqual(results.sort(),["denied","unknown"]);
    assert.equal(sent.filter(row => row.threadId === thread).length,1);
  }
  console.log("two pages: 50 races, one dispatch each");

  assert.equal(await a.evaluate(() => store.forget(target("race-0"))),1);
  await b.reload();
  await load(b);
  assert.deepEqual([await state(b,"race-0"),await state(b,"race-1")],["ready","unknown"]);
  console.log("forget: only the named run");

  // A newer page upgrades the database. Older pages close and stop sending.
  const count = sent.length;
  await a.evaluate(() => new Promise((resolve,reject) => {
    const request = indexedDB.open("uncode-replies",2);
    request.onsuccess = () => { request.result.close(); resolve(); };
    request.onerror = () => reject(request.error);
  }));
  for (const page of [a,b]) {
    assert.equal(await page.evaluate(() => store.status()),"version");
    assert.equal(await state(page,"new"),"blocked");
    await page.reload();
    await load(page);
    assert.equal(await page.evaluate(() => store.status()),"version");
    assert.equal(await state(page,"new"),"blocked");
  }
  assert.equal(sent.length,count);
  assert.deepEqual(errors,[]);
  console.log(browser.version(),"newer version: nothing sent");
} finally { clearInterval(monitor); await browser.close() }
