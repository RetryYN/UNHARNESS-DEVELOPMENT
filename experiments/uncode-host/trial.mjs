// Run a copy from a new isolated directory. See README.md.
import {cleanup} from "./cleanup.mjs";
import {errorCodes,inspect,pairing,seed} from "./fixture.mjs";
import {spawn} from "node:child_process";
import {once} from "node:events";
import {createServer} from "node:net";
import {join} from "node:path";
import {mkdirSync,writeFileSync,existsSync,readFileSync} from "node:fs";
import {DatabaseSync} from "node:sqlite";
import assert from "node:assert/strict";

const root=import.meta.dirname, base=join(root,"isolated"), data=join(base,"userdata");
const project=join(root,"sample"), dbFile=join(data,"statev2.sqlite");
const env={USERPROFILE:root,HOME:root,APPDATA:join(root,"roaming"),LOCALAPPDATA:join(root,"local"),
  TEMP:join(root,"tmp"),TMP:join(root,"tmp"),T3CODE_HOME:base,CODEX_HOME:join(root,"empty"),
  T3CODE_TELEMETRY_ENABLED:"false",T3CODE_LAN:"false",T3CODE_TAILSCALE_SERVE:"false",
  SystemRoot:process.env.SystemRoot,PATH:join(process.env.SystemRoot,"System32"),CI:"true",NO_COLOR:"1"};
// This child has no child-process permission. Only its private HOME and the
// machine-wide policy check are readable. No host profile or API keys are inherited.
const drivers="codex claudeAgent cursor fx opencode githubCopilot antigravity kiro pi muse".split(" ");
function init(){
  mkdirSync(base);
  mkdirSync(data); mkdirSync(project);
  writeFileSync(join(data,"settings.json"),JSON.stringify({providerInstances:
    Object.fromEntries(drivers.map(driver=>[driver,{driver,enabled:false}]))}),{flag:"wx"});
}
let host, port;
async function start(bootstrap=false){
  if(!port){
    const net=createServer().listen(0,"127.0.0.1");
    await once(net,"listening");
    port=net.address().port;
    await new Promise(r=>net.close(r));
  }
  const bin=join(root,"t3/apps/server/src/bin.ts");
  host=spawn(process.execPath,["--experimental-transform-types","--permission","--allow-worker","--allow-addons",
    "--allow-fs-read="+root,"--allow-fs-read="+join(process.env.ProgramFiles,"T3Code","policy.json"),"--allow-fs-write="+root,bin,"start","--no-browser",
    "--host","127.0.0.1","--port",String(port),"--base-dir",base],{
    cwd:project,windowsHide:true,stdio:["ignore","pipe","pipe"],
    env:{...env,T3CODE_AUTO_BOOTSTRAP_PROJECT_FROM_CWD:String(bootstrap)}});
  return new Promise((resolve,reject)=>{
    let output="",done=false;
    const timer=setTimeout(()=>fail("timeout"),60000);
    function fail(reason){
      clearTimeout(timer);
      reject(Error(reason+" "+errorCodes(output)));
    }
    host.once("exit",code=>fail("exit "+code));
    const collect=data=>{
      if(done) return;
      output=(output+data).slice(-30000);
      let url;
      try{url=pairing(output,port)} catch {return fail("unexpected origin")}
      if(url){
        clearTimeout(timer);
        done=true; output=""; resolve(url);
      }
    };
    host.stdout.on("data",collect);
    host.stderr.on("data",collect);
  });
}
async function stop(){
  if(!host || host.exitCode!==null || host.signalCode) return;
  const exited=once(host,"exit");
  host.kill(); await exited;
}
if(process.argv[2]==="prepare"){
  init();
  try{await start(true)} finally {await stop()}
  const db=new DatabaseSync(dbFile);
  try{
    const ids=seed(db);
    writeFileSync(join(root,"target.json"),JSON.stringify([readFileSync(join(data,"environment-id"),"utf8").trim(),...ids]),{flag:"wx"});
  } finally {db.close()}
  console.log("Prepared a new disposable database");
  process.exit(0);
}
if(process.argv[2]!=="check" || !existsSync(join(root,"target.json")))
  throw Error("prepare a new isolated directory first");
import {chromium} from "playwright";
const browser=await chromium.launch({channel:process.env.BROWSER_CHANNEL || "msedge",env});
const context=await browser.newContext({serviceWorkers:"block"});
const page=await context.newPage();
page.setDefaultTimeout(12000);
const marker="isolated-unsent";
const composer=page.locator('[data-testid="composer-editor"]:visible').first();
const launch=page.locator("#launch");
const sample=page.getByText("Isolated sample",{exact:true}).first();
const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
async function open(){
  const link=await start(false);
  await context.route("**/*",route=>{
    const url=new URL(route.request().url());
    return url.origin===link.origin ? route.continue() : route.abort();
  });
  await page.goto(link.href).catch(()=>{throw Error("isolated navigation failed")});
}
import {cpSync} from "node:fs";
const row=page.locator("#content .row"), detail=page.locator("#content article");
let loaded=0, frames=0, subscriptions=0, resumes=0, synced=0, stage="auth";
page.on("websocket",ws=>{
  if(new URL(ws.url()).host!=="127.0.0.1:"+port) return;
  ws.on("framesent",({payload})=>{
    if(String(payload).includes("orchestration.subscribeShell")){
      subscriptions++;
      if(String(payload).includes("afterSequence")) resumes++;
    }
  });
  ws.on("framereceived",({payload})=>{
    frames++;
    if(String(payload).includes("synchronized")) synced++;
  });
});
page.on("load",()=>loaded++);
const hasDraft=async()=>await composer.isVisible() && (await composer.innerText()).includes(marker);
const [environment,projectId,thread]=JSON.parse(readFileSync(join(root,"target.json"),"utf8"));
async function checkView(locator,ids) {
  const text=await locator.innerText();
  for(const item of [...ids,"完了","観測が古く"]) assert.ok(text.includes(item));
}
async function inspectDB(){
  const db=new DatabaseSync(dbFile,{readOnly:true});
  try{inspect(db,thread)} finally {db.close()}
}
try{
  await open();
  await sample.click({timeout:25000});
  await launch.waitFor();
  stage="draft";
  await composer.fill(marker);
  assert.ok(await hasDraft());
  await launch.click();
  stage="list";
  await row.waitFor();
  await checkView(row,[environment,projectId]);
  await row.click();
  stage="detail";
  await detail.waitFor();
  await checkView(detail,[environment,projectId,thread]);
  await page.keyboard.press("Escape");
  stage="return";
  await detail.waitFor({state:"hidden"});
  assert.ok(await hasDraft());
  console.log("PASS authenticated list, detail, stale warning, return and draft");
  await launch.click();
  await row.click();
  await detail.waitFor();
  stage="offline";
  await stop();
  await row.waitFor({state:"detached",timeout:15000});
  assert.equal(await detail.count(),0);
  assert.ok(await hasDraft());
  await inspectDB();
  console.log("PASS offline clears rows, keeps draft and isolated database");
  const before={loaded,frames,subscriptions,resumes,synced};
  stage="restart";
  await start(false);
  const restored=await row.waitFor({timeout:30000}).then(()=>true,()=>false);
  const connected=loaded===before.loaded && frames>before.frames && subscriptions>before.subscriptions && synced>before.synced;
  console.log("automatic reconnect",{connected,restored,loads:loaded-before.loaded,frames:frames-before.frames,
    subscriptions:subscriptions-before.subscriptions,resumes:resumes-before.resumes,synced:synced-before.synced,
    draft:await hasDraft(),connectionNotice:(await page.locator("#notice").textContent({timeout:1000}).catch(()=>"")).includes("接続")});
  if(restored) {
    await checkView(row,[environment,projectId]);
    await detail.waitFor();
    await checkView(detail,[environment,projectId,thread]);
  }
  assert.ok(await hasDraft());
  stage="reload";
  await page.reload();
  await launch.waitFor({timeout:20000});
  await launch.click();
  await row.waitFor();
  await checkView(row,[environment,projectId]);
  await row.click();
  await checkView(detail,[thread]);
  await page.keyboard.press("Escape");
  assert.ok(await hasDraft());
  console.log("PASS reload restores same thread with stale warning",{draft:await hasDraft()});
  stage="standard";
  await stop();
  await inspectDB();
  const bundled=join(root,"t3/apps/server/src/client");
  assert.ok(!existsSync(bundled));
  cpSync(join(root,"standard"),bundled,{recursive:true,errorOnExist:true,force:false});
  await start(false);
  const response=await page.reload();
  const index=readFileSync(join(root,"standard/index.html"),"utf8");
  assert.ok((await response.text()).includes(index.match(/src="([^"]+\.js)"/)[1]));
  await composer.waitFor({timeout:25000});
  await sample.waitFor();
  assert.ok(page.url().includes(thread));
  assert.equal(await launch.count(),0);
  assert.ok(await hasDraft());
  console.log("PASS standard web, same thread, no launch",{draft:await hasDraft()});
  await stop();
  await inspectDB();
  if(!connected || !restored) process.exitCode=1;
} catch(e){ console.log("failed",stage,e.name);process.exitCode=2 }
finally{await cleanup(browser,stop)}
