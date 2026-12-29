import assert from "node:assert/strict";
import {fork} from "node:child_process";
import {once} from "node:events";
import {join} from "node:path";
import {chromium} from "playwright";

const root = import.meta.dirname, cwd = join(root,"t3","apps","server");
const env = {USERPROFILE:root,HOME:root,APPDATA:join(root,"roaming"),
  LOCALAPPDATA:join(root,"local"),TEMP:join(root,"tmp"),TMP:join(root,"tmp"),
  T3CODE_HOME:join(root,"state"),CI:"true",T3CODE_TELEMETRY_ENABLED:"false",
  SystemRoot:process.env.SystemRoot,PATH:process.env.SystemRoot+"\\System32"};
let host, port;
const calls = [], errors = [];
async function start(sequence,log="isolated",scenario="normal") {
  host = fork(join(cwd,"uncode-host.mjs"),[String(sequence),log,scenario],{
    cwd,env,execArgv:["--experimental-transform-types"],windowsHide:true,
  });
  host.on("message",msg=>{ if (msg.subscribed) calls.push(msg.subscribed); });
  const [ready] = await Promise.race([once(host,"message",{signal:AbortSignal.timeout(45000)}),
    once(host,"exit").then(()=>{throw Error("isolated host exited before listen")})]);
  port = ready.port;
  assert.ok(Number.isInteger(port) && port > 0);
}
async function stop() {
  if (!host || host.exitCode !== null || host.signalCode) return;
  const exited = once(host,"exit");
  host.kill();
  await exited;
}
const browser = await chromium.launch({channel:"msedge",env});
try {
  async function open() {
    const page = await browser.newPage({serviceWorkers:"block"});
    page.setDefaultTimeout(10000);
    page.on("pageerror",e=>errors.push(e.message));
    await page.route("**/*",r=>r.abort());
    await page.setContent('<!doctype html><html lang="ja"><body></body></html>');
    await page.addScriptTag({path:join(root,"client.js")});
    return page;
  }
  const page = await open(), panel = page.locator("#content");
  const subscribe = (p=page) => p.evaluate(port=>window.subscribe(port),port);
  async function expectState(connection,kind,n,p=page) {
    const expected = [connection,kind,n,"first"];
    await p.waitForFunction(expected=>JSON.stringify(window.observations.at(-1))===
      JSON.stringify(expected),expected);
    assert.match(await p.locator("#content").innerText(),n===1 ? /実行中/ : /完了/);
    if (p===page && connection>1) assert.ok(await p.locator("article").isVisible());
    console.log("observed",expected);
  }
  async function offline() {
    await page.locator("#notice").waitFor({state:"visible"});
    assert.equal(await panel.innerHTML(),"");
    assert.match(await page.locator("#notice").innerText(),/接続/);
    await page.evaluate(()=>window.replay());
    assert.equal(await panel.innerHTML(),"");
  }
  async function advance(n) {
    const ack = once(host,"message",{signal:AbortSignal.timeout(10000)});
    host.send("advance");
    assert.deepEqual((await ack)[0],{advanced:n});
  }
  await start(1,"isolated","late");
  await subscribe();
  await page.locator("#launch").click();
  await expectState(1,"synchronized",1);
  await page.locator(".row").click();
  await advance(2);
  await expectState(1,"thread.updated",3);
  assert.deepEqual(await page.evaluate(()=>window.observations),[
    [1,"synchronized",1,"first"],[1,"thread.updated",2,"first"],[1,"thread.updated",3,"first"],
  ]);
  await page.evaluate(()=>window.disconnect());
  await offline();
  await subscribe();
  await expectState(2,"synchronized",3);
  const second = await open();
  await subscribe(second);
  await second.locator("#launch").click();
  await expectState(1,"synchronized",3,second);
  await advance(4);
  await expectState(2,"thread.updated",4);
  await expectState(1,"thread.updated",4,second);
  await second.close();
  await page.evaluate(()=>window.disconnect());
  await offline();
  await advance(5);
  await subscribe();
  await expectState(3,"synchronized",5);
  await stop();
  await offline();
  await start(1);
  await subscribe();
  await page.waitForFunction(()=>window.markers===4);
  assert.equal(await panel.innerHTML(),"");
  await stop();
  await offline();
  await start(5);
  await subscribe();
  await expectState(5,"synchronized",5);
  await advance(6);
  await expectState(5,"thread.updated",6);
  await stop();
  await offline();
  await start(1,"replacement");
  await subscribe();
  await expectState(6,"synchronized",1);
  await page.evaluate(()=>{window.revoke();window.replay()});
  assert.equal(await panel.count(),0);
  assert.equal(await page.locator("#launch").count(),0);
  await stop();
  await start(1,"isolated","missing");
  const empty = await open();
  await subscribe(empty);
  await empty.waitForFunction(()=>window.markers===1);
  await advance(2);
  await empty.waitForFunction(()=>window.updates===1);
  assert.deepEqual(await empty.evaluate(()=>window.observations),[]);
  assert.equal(await empty.locator("#content").innerHTML(),"");
  assert.deepEqual(calls,[1,3,3,5,1,5,1,1]);
  assert.deepEqual(errors,[]);
  console.log("PASS: late snapshot, reconnect, multicast, offline update, rollback, restart, replacement, revoke, missing snapshot");
} finally {
  await stop();
  await browser.close();
}
