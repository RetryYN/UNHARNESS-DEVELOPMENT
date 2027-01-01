// Runs the page scripts of the browser trials without a browser. The panel's DOM is replaced by a recorder.
import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import {createReplies} from "../../uncode/reply.mjs";
import {followPanel} from "../../uncode/subscription.mjs";
import {answer,demoPage,feed,host,origin,stored,view} from "./fixture.mjs";

const read = name => readFileSync(new URL("../../uncode/"+name,import.meta.url),"utf8");
const demo = demoPage(read("demo.mjs"));
const AsyncFunction = (async () => {}).constructor;
const script = html => html.split('<script type="module">')[1].split("</script>")[0];
async function run(html,bindings) {
  const window = {}, source = script(html).replace(/^import .*$/gm,"").replaceAll("await import(","await load(");
  // Page globals such as push and update are properties of window.
  await AsyncFunction("window",...Object.keys(bindings),"with (window) {"+source+"\n}")(window,...Object.values(bindings));
  return window;
}
function recorder() {
  const seen = {rows:[],live:null,revoked:false};
  const mountPanel = (_,key,options) => {
    Object.assign(seen,{key,options,revoked:false});
    return {update(rows,live) { Object.assign(seen,{rows:structuredClone(rows),live}); },
      revoke() { Object.assign(seen,{rows:[],revoked:true}); }};
  };
  return {seen,mountPanel};
}
const target = {environmentId:"east",projectId:"demo",threadId:"first",runId:"one"};
const openHost = search => run(host,{createReplies,location:{search}});

test("only named pages and their imports are served",() => {
  const pages = {host,view,follow:view,feed,demo,stored};
  for (const [name,html] of Object.entries(pages)) {
    assert.equal(answer(`${origin}/${name}`,pages,read).body,html);
    const imports = [...html.matchAll(/(?:from |import\()"\.\/([^"]+)"/g)].map(m => m[1]);
    assert.ok(imports.length,name);
    for (const file of imports) assert.ok(answer(`${origin}/${file}`,pages,read).body,file);
    assert.doesNotMatch(html,/https?:/);
  }
  for (const url of ["https://example.org/host","http://fixture.invalid/host",origin+"/t3.mjs",origin+"/toString",origin+"/"])
    assert.equal(answer(url,pages,read),null,url);
});

test("a changed demo page is reported instead of being cut short",() => {
  for (const source of ["","const page = `<p>`;","const page = `<!doctype html>${name}`;"])
    assert.throws(() => demoPage(source),/unexpected demo page/);
});

test("two screens share one dispatch, and different questions stay separate",async () => {
  const window = await openHost("?accepted");
  const [a,b] = [0,0].map(() => window.replies.open(target));
  assert.equal(await a.submit("送る回答"),"accepted");
  assert.equal(await b.submit("送らない下書き"),"denied");
  const other = window.replies.open({...target,threadId:"other"});
  assert.equal(await other.submit("別の回答"),"accepted");
  assert.deepEqual(window.audit.sent.map(r => [r.threadId,r.answers.color]),[["first","送る回答"],["other","別の回答"]]);
  assert.equal(new Set(window.audit.sent.map(r => r.commandId)).size,2);
  assert.deepEqual(window.audit.lookups,[]);
});

test("a lost response is looked up with the same operation and never sent again",async () => {
  const window = await openHost("?lost");
  const sending = window.replies.open(target).submit("送る回答");
  assert.equal(window.replies.open(target).state,"pending");
  window.release();
  assert.equal(await sending,"unknown");
  const peer = window.replies.open(target);
  assert.equal(peer.state,"unknown");
  assert.equal(await peer.check(),"accepted");
  const {sent,lookups} = window.audit;
  assert.equal(sent.length,1);
  assert.deepEqual(lookups,[sent[0].commandId,sent[0].commandId]);
});

test("the direct and subscribed views report the same rows, disconnects and stop proof",async () => {
  for (const pathname of ["/view","/follow"]) {
    const {seen,mountPanel} = recorder();
    const window = await run(view,{mountPanel,parent:{replies:{}},location:{search:"?first",pathname},
      document:{querySelector:() => null},load:async () => ({followPanel})});
    const shown = () => [seen.rows.length,seen.live];
    assert.deepEqual(shown(),[1,true],pathname);
    window.update(false);
    assert.equal(seen.live,false,pathname);
    window.update(true);
    assert.deepEqual(shown(),[1,true],pathname);
    window.stop(false);
    assert.equal(seen.rows[0].source.latestRunStopRequested,true);
    assert.equal(seen.options.stopFor(),undefined);
    window.stop(true);
    assert.equal(seen.options.stopFor().terminated,true);
  }
});

test("the feed ignores old subscriptions and late positions, then closes on revocation",async () => {
  const {seen,mountPanel} = recorder();
  const window = await run(feed,{mountPanel,followPanel,createReplies,document:{body:null}});
  const status = () => seen.rows[0]?.latestRun.status;
  assert.equal(status(),"running");
  window.push(3,"completed");
  window.push(2);
  assert.equal(status(),"completed");
  window.connect({generation:1,phase:"offline"});
  assert.equal(status(),undefined);
  window.connect({generation:2,phase:"connected"});
  window.old(5);
  window.push(3);
  assert.equal(status(),undefined);
  window.push(4,"completed");
  assert.equal(status(),"completed");
  window.startQuestion();
  assert.equal(seen.rows[0].latestRun.runId,"second");
  window.feed.setOffline(true);
  window.connect({phase:"blocked",generation:2,lastFailure:{reason:"authentication"}});
  window.push(6);
  assert.ok(seen.revoked);
  window.mount(3);
  window.push(5);
  assert.equal(status(),undefined);
  window.push(6);
  assert.equal(status(),"running");
  window.connect({generation:3,lastFailure:{failureCause:"session_revoked"}});
  window.push(7);
  assert.ok(seen.revoked);
  assert.equal(window.sent,0);
});
