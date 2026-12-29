import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {readFileSync} from "node:fs";
import {chromium} from "playwright-core";
import axe from "axe-core";
import {answer,demoPage,feed} from "./fixture.mjs";

// Run a copy from the isolated development directory, with the repository root as cwd.
const read = name => readFileSync("uncode/"+name,"utf8");
const pages = {feed,demo:demoPage(read("demo.mjs"))};
// Operational assertions throw. Accessibility findings are reported separately.
const browser = await chromium.launch(process.env.BROWSER_PATH
  ? {executablePath: process.env.BROWSER_PATH}
  : {channel: process.env.BROWSER_CHANNEL || "msedge"});
try {
  console.log(browser.version(),axe.version);
  const page = await browser.newPage({serviceWorkers:"block"});
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  page.setDefaultTimeout(3500);
  await page.route("**/*", route => {
    const reply = answer(route.request().url(),pages,read);
    return reply ? route.fulfill(reply) : route.abort();
  });
  const loc = s => page.locator(s);
  const key = s => page.keyboard.press(s);
  const focus = async s => assert.ok(await loc(s).evaluate(e=>e.matches(":focus")),s);
  async function scan(stage){
   const result = await page.evaluate(async()=>{
     const {violations,incomplete,passes} = await axe.run(document);
     return {passes:passes.length,incomplete:incomplete.map(v=>v.id),violations:violations.map(v=>[v.id,v.impact,v.nodes.map(n=>n.target)])};
   });
   console.log(stage,JSON.stringify(result));
  }
  for (const name of ["feed","demo"]) {
   await page.goto("https://fixture.invalid/"+name);
   await page.addScriptTag({content:axe.source});
   await loc("#launch").waitFor();
   const original = loc("textarea[aria-label]");
   await original.fill("未送信の目印");
   await key("Tab"); await focus("#launch"); await key("Enter");
   await focus("nav button");
   await scan(name+" list");
   await key("Tab"); await focus(".row"); await key("Enter");
   await focus("article"); await scan(name+" detail");
   await key("Tab"); await focus("article a"); await key("Enter"); await focus(".row");
   await key("Escape"); await loc("dialog").waitFor({state:"hidden"}); await focus("#launch");
   assert.equal(await original.inputValue(),"未送信の目印");
   await key("Enter"); await key("Tab"); await focus(".row"); await key("Enter");
   if(name==="feed"){
     await page.evaluate(()=>push(3,"completed"));
     assert.match(await loc("article").innerText(),/完了/);
     await page.evaluate(()=>push(2));
     assert.match(await loc("article").innerText(),/完了/);
     await page.evaluate(()=>connect({generation:1,phase:"offline"}));
     assert.equal(await loc("article").count(),0);
     await page.evaluate(()=>{connect({generation:2,phase:"connected"});old(5);push(3)});
     assert.equal(await loc("article").count(),0);
     assert.equal(await original.inputValue(),"未送信の目印");
     await page.evaluate(()=>push(4,"completed"));
     assert.match(await loc("article").innerText(),/完了/);
     await page.evaluate(()=>startQuestion());
     await loc(".row").press("Enter");
     const draft = loc("#reply textarea");
     await draft.fill("一時中断前の下書き");
     await page.evaluate(()=>feed.setOffline(true));
     assert.equal(await draft.inputValue(),"");
     await page.evaluate(()=>{feed.setOffline(false);push(5)});
     assert.equal(await draft.inputValue(),"一時中断前の下書き");
     await page.evaluate(()=>{
       feed.setOffline(true);
       connect({phase:"blocked",generation:2,lastFailure:{reason:"authentication"}});
       push(6);
     });
     assert.equal(await loc("#launch,dialog,#reply").count(),0);
     await page.evaluate(()=>{mount(3);push(5)});
     assert.equal(await loc(".row").count(),0);
     await page.evaluate(()=>push(6));
     await loc("#launch").press("Enter");
     await loc(".row").press("Enter");
     assert.equal(await draft.isVisible(),true);
     assert.equal(await draft.inputValue(),"");
     assert.equal(await page.evaluate(()=>window.sent),0);
     await page.evaluate(()=>{connect({generation:3,lastFailure:{failureCause:"session_revoked"}});push(7)});
   } else {
     await loc("#reply textarea").fill("未送信の返信");
     await key("Escape"); await loc("dialog").waitFor({state:"hidden"});
     await key("Enter"); await key("Tab"); await focus(".row"); await key("Enter");
     assert.equal(await loc("#reply textarea").inputValue(),"未送信の返信");
     await key("1");
     assert.equal(await loc("article").count(),0);
     assert.equal(await original.inputValue(),"未送信の目印");
     assert.equal(await loc("#reply").isVisible(),false);
     await key("2"); await loc("article").waitFor();
     assert.equal(await loc("#reply textarea").inputValue(),"未送信の返信");
     await key("1"); await key("9"); await key("2");
     assert.equal(await loc("#reply textarea").inputValue(),"");
     await loc("#reply textarea").fill("失効直前の入力");
     await key("Tab"); await key("1"); await key("5"); await key("2");
     assert.match(await loc("#count").innerText(),/ 0$/);
   }
   assert.equal(await loc("#launch,dialog,#reply").count(),0);
   assert.equal(await original.inputValue(),"未送信の目印");
   console.log(name,"roundtrip, revoke, original OK");
  }
  assert.deepEqual(errors,[]);
  // Only this isolated browser's live processes. Never enumerate desktop profiles.
  const cdp = await browser.newBrowserCDPSession();
  const {processInfo} = await cdp.send("SystemInfo.getProcessInfo");
  const ids = processInfo.map(p => p.id).filter(id => Number.isSafeInteger(id) && id > 0);
  if (process.platform === "win32" && ids.length) {
    const peak = execFileSync("powershell.exe", ["-NoProfile","-Command",
      `(Get-Process -Id ${ids.join(",")} | Measure-Object PeakWorkingSet64 -Maximum).Maximum`],
      {encoding:"utf8"}).trim();
    console.log("browser live processes",ids.length,"CPU seconds",processInfo.reduce((n,p)=>n+p.cpuTime,0),
      "largest individual peak working set bytes",peak);
  }
} finally { await browser.close() }
