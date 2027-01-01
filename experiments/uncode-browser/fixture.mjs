// Synthetic pages and the complete network surface of both browser trials.
const modules = ["board.mjs","panel.mjs","reply.mjs","store.mjs","subscription.mjs"];
export const origin = "https://fixture.invalid";

// The demo page lives in a template literal without escapes or substitutions.
export function demoPage(source) {
  const page = source.split("const page = `")[1]?.split("`;")[0];
  if (!page?.startsWith("<!doctype html>") || /\\|\$\{/.test(page)) throw Error("unexpected demo page");
  return page;
}
// null means blocked. Only named pages and the five UNCODE modules are served.
export function answer(input, pages, read) {
  const url = new URL(input), name = url.pathname.slice(1);
  if (url.origin !== origin) return null;
  if (Object.hasOwn(pages,name)) return {contentType:"text/html; charset=utf-8",body:pages[name]};
  return modules.includes(name) ? {contentType:"text/javascript; charset=utf-8",body:read(name)} : null;
}

export const host = `<!doctype html><html lang="ja"><title>合成の受理側</title>
<script type="module">
import {createReplies} from "./reply.mjs";
const sent = [], lookups = [];
window.audit = {sent, lookups};
const gate = Promise.withResolvers();
window.release = gate.resolve;
window.replies = createReplies({
  current: target => ({...target, contract:"demo", actor:"owner", owner:"owner", device:"test",
    generation:1, authorized:true, expiresAt:Date.now()+60000, kind:"user_input", open:true,
    requestId:"request-"+target.threadId, questionId:"color", version:"1", text:"合成の質問"}),
  async respondToUserInput({environmentId,input:{commandId,threadId,requestId,answers}}) {
    const receipt = {commandId,threadId,requestId,environmentId,accepted:true};
    sent.push({...receipt,answers});
    if (location.search === "?lost") {
      await gate.promise;
      throw Error("lost response");
    }
    return receipt;
  },
  lookup(id) {
    lookups.push(id);
    return lookups.length === 1 ? null : sent.find(row => row.commandId === id);
  }
});
</script></html>`;

export const view = `<!doctype html><html lang="ja"><title>合成の返信画面</title>
<body><main></main><script type="module">
import {mountPanel} from "./panel.mjs";
const key = {environmentId:"east",projectId:"demo",threadId:location.search.slice(1)};
const row = {...key,id:key.threadId,updatedAt:new Date().toISOString(),
  latestRun:{runId:"one",status:"running"}};
let proof;
const panel = mountPanel(document.querySelector("main"),key,{replies:parent.replies,stopFor:()=>proof});
window.update = (live=true) => panel.update([row],live);
// "/follow" drives the same panel through the subscription used by the detail screen.
if (location.pathname === "/follow") {
  const {followPanel} = await import("./subscription.mjs");
  let session = 1, sequence = 0, shown, online = true, connection, push;
  const frame = kind => ({kind,generation:1,ledger:"A",session,connection:session,sequence,shells:[row]});
  followPanel(panel,key,{
    watchConnection(cb) { connection = cb; cb({phase:"connected",generation:session}); return ()=>{}; },
    watchShell(cb) { push = cb; return ()=>{}; }
  });
  window.update = (live=true) => {
    if (!live) { online = false; return connection({phase:"offline",generation:session}); }
    if (!online) {
      online = true;
      connection({phase:"connected",generation:++session});
      push(frame("synchronizing"));
    }
    // An unchanged row keeps its position, as when only the shared receipt changed.
    if (shown !== JSON.stringify(row)) { shown = JSON.stringify(row); sequence++; }
    push(frame("snapshot"));
  };
}
window.stop = confirmed => {
  row.source = {latestRunId:"one",latestRunStopRequested:true};
  if (confirmed) proof = {...key,runId:"one",terminated:true,childrenTerminated:true,
    editsSaved:true,evidence:"synthetic"};
  update();
};
update();
</script></body></html>`;

export const feed = `<!doctype html><html lang="ja"><meta charset="utf-8"><title>UNCODE</title>
<main><h1>合成画面</h1><textarea aria-label="元の入力"></textarea></main>
<script type="module">
import {mountPanel} from "./panel.mjs";
import {followPanel} from "./subscription.mjs";
import {createReplies} from "./reply.mjs";
const key = {environmentId:"east",projectId:"demo",threadId:"same"};
const row = {environmentId:"east",projectId:"demo",id:"same",updatedAt:new Date().toISOString()};
const grant = {...key,contract:"test",actor:"owner",owner:"owner",device:"test",generation:1,
  authorized:true,expiresAt:Date.now()+60000,kind:"user_input",open:true,runId:"second",
  requestId:"request",questionId:"color",version:"1",text:"合成の質問"};
window.sent = 0;
const replies = createReplies({current:()=>grant,respondToUserInput(){window.sent++}});
let floor, runId = "first";
window.startQuestion = () => {runId="second"; push(5)};
window.mount = generation => {
  grant.generation = generation;
  window.feed = followPanel(mountPanel(document.body,key,{replies}),key,{
  floor,onBoundary:value=>{floor=value},
  watchConnection(cb){window.connect = cb; cb({generation,phase:"connected"}); return ()=>{}},
  watchShell(cb){window.push = (sequence,status="running")=>cb({kind:"snapshot",generation:1,sequence,
    shells:[{...row,latestRun:{runId,status}}]});return ()=>{}}
  });
};
mount(1);
window.old = push;
push(1);
</script></html>`;

// A page whose only memory across reloads is the store. The trial provides the
// receiver as respond() and lookup(), outside every page.
export const stored = `<!doctype html><html lang="ja"><title>合成の保存先</title>
<script type="module">
import {createReplies} from "./reply.mjs";
import {openReplyStore} from "./store.mjs";
window.store = await openReplyStore();
const replies = createReplies({
  current: target => ({...target, contract:"demo", actor:"owner", owner:"owner", device:"test",
    generation:1, authorized:true, expiresAt:Date.now()+60000, kind:"user_input", open:true,
    requestId:"request-"+target.threadId, questionId:"color", version:"1", text:"合成の質問"}),
  respondToUserInput: command => window.respond(command),
  lookup: id => window.lookup(id),
  store: window.store
});
window.target = threadId => ({environmentId:"east",projectId:"demo",threadId,runId:"one"});
window.reply = threadId => replies.open(target(threadId));
window.ready = true;
</script></html>`;
