// Run a copy from the isolated development directory, with the repository root as cwd.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import {chromium} from "playwright-core";
import axe from "axe-core";
import {freemem} from "node:os";
import {answer,host,view} from "./fixture.mjs";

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
  const page = await browser.newPage({serviceWorkers:"block",viewport:{width:1560,height:720}});
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", route => {
    const reply = answer(route.request().url(),{host,view,follow:view},name => readFileSync("uncode/"+name));
    return reply ? route.fulfill(reply) : route.abort();
  });
  async function checkDispatches(expected) {
    const {sent,lookups} = await page.evaluate(()=>window.audit);
    assert.equal(sent.length,expected.length);
    assert.equal(new Set(sent.map(r=>r.commandId)).size,expected.length);
    for (const [i,[thread,answer]] of expected.entries()) {
      const {commandId, ...payload} = sent[i];
      assert.match(commandId,/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i);
      assert.deepEqual(payload,{threadId:thread,requestId:"request-"+thread,environmentId:"east",
        answers:{color:answer},accepted:true});
    }
    return {sent,lookups};
  }
  const first = ["first","送る回答"];
  const modes = ["accepted","lost","race","offline-accepted","offline-lost","unrelated"];
  for (const [screen,mode] of ["view","follow"].flatMap(screen => modes.map(mode => [screen,mode]))) {
    const lost = mode.endsWith("lost"), offline = mode.startsWith("offline-");
    await page.goto("https://fixture.invalid/host?"+(lost ? "lost" : mode));
    // Two separate documents and dialogs share one host.
    async function open(name, thread, draft) {
      await page.evaluate(({name,thread,screen}) => {
        const frame = document.createElement("iframe");
        frame.name = name;
        frame.src = "/"+screen+"?"+thread;
        frame.width = 720;
        frame.height = 480;
        document.body.append(frame);
      },{name,thread,screen});
      await page.frameLocator('iframe[name="'+name+'"]').locator("#launch").click();
      const frame = page.frame({name});
      await frame.locator(".row").click();
      const input = frame.locator("#reply textarea"), send = frame.locator("#send");
      await input.fill(draft);
      return {frame,input,send,result:frame.locator("#result")};
    }
    const a = await open("sender",...first);
    if (mode === "unrelated") {
      const c = await open("control","other","別の質問の下書き");
      await a.send.click();
      assert.match(await a.result.innerText(),/返信を受理/);
      await c.frame.evaluate(()=>{update();update(false);update(true)});
      assert.equal(await c.input.inputValue(),"別の質問の下書き");
      assert.ok(await c.send.isEnabled());
      await c.send.click();
      assert.match(await c.result.innerText(),/返信を受理/);
      assert.deepEqual((await checkDispatches([first,["other","別の質問の下書き"]])).lookups,[]);
      assert.deepEqual(errors,[]);
      console.log(screen,mode,"draft preserved");
      continue;
    }
    const b = await open("peer","first","送らない下書き");
    await b.frame.evaluate(()=>update());
    assert.equal(await b.input.inputValue(),"送らない下書き");
    if (offline) {
      await b.frame.evaluate(()=>update(false));
      assert.ok(await b.input.isHidden());
    }
    await a.send.click();
    if (!lost) assert.match(await a.result.innerText(),/返信を受理/);
    if (mode === "race") {
      // No update() on the peer: the confirmed acceptance alone closes its editor.
      // A retained stale handle is refused in fixture.test.mjs.
      assert.match(await b.result.innerText(),/返信を受理/);
      assert.ok(await b.input.isDisabled() && await b.send.isDisabled());
      assert.equal(await b.input.inputValue(),"");
      assert.deepEqual((await checkDispatches([first])).lookups,[]);
      assert.deepEqual(errors,[]);
      console.log(screen,mode,"peer closed without update");
      continue;
    }
    if (lost) {
      if (!offline) {
        await b.frame.evaluate(()=>update());
        assert.equal(await b.result.innerText(),"確認中");
        assert.ok(await b.input.isDisabled() && await b.send.isDisabled());
        assert.equal(await b.input.inputValue(),"送らない下書き");
      }
      await page.evaluate(()=>window.release());
      await a.frame.getByText(/受理は未確認/).waitFor();
    }
    await b.frame.evaluate(()=>update());
    assert.ok(await b.input.isDisabled(),"peer still editable after dispatch");
    // An unconfirmed send keeps the peer's text. A confirmed one removes it.
    assert.equal(await b.input.inputValue(),lost ? "送らない下書き" : "");
    if (lost) {
      assert.match(await b.result.innerText(),/未確認/);
      assert.equal(await b.send.innerText(),"受理を照会");
      await b.send.click();
      await a.frame.evaluate(()=>update());
    }
    for (const v of [a,b]) {
      for (const reconnect of [false,true]) {
        if (reconnect) await v.frame.evaluate(()=>{update(false);update(true)});
        assert.match(await v.result.innerText(),/返信を受理/);
        assert.ok(await v.input.isDisabled() && await v.send.isDisabled());
        assert.equal(await v.input.inputValue(),"");
        assert.doesNotMatch(await v.frame.locator("article").innerText(),/回答待ち/);
      }
    }
    await b.frame.addScriptTag({content:axe.source});
    const findings = await b.frame.evaluate(async()=>{
      const {violations,incomplete} = await axe.run(document);
      return {violations:violations.map(x=>x.id),incomplete:incomplete.map(x=>x.id)};
    });
    for (const confirmed of [false,true]) {
      await b.frame.evaluate(value=>stop(value),confirmed);
      assert.ok(await b.frame.locator("#reply").isHidden());
      assert.match(await b.frame.locator(".row").innerText(),confirmed ? /停止済み/ : /停止確認中/);
    }
    const {sent,lookups} = await checkDispatches([first]);
    assert.deepEqual(lookups,lost ? [sent[0].commandId,sent[0].commandId] : []);
    assert.deepEqual(errors,[]);
    console.log(browser.version(),screen,mode,"dispatches",sent.length,"lookups",lookups.length,"axe",axe.version,findings);
  }
} finally { clearInterval(monitor); await browser.close() }
