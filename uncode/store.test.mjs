import test from "node:test";
import assert from "node:assert/strict";
import {createReplies} from "./reply.mjs";
import {openReplyStore} from "./store.mjs";

// A minimal IndexedDB: asynchronous requests, serialized write transactions that
// work on a copy, and a commit separate from the last request. Each open() is a page.
// The real engine is covered by experiments/uncode-browser/reload.mjs.
function database() {
  const disk = {version:0, tables:{}, connections:new Set(), writes:[], strict:[]};
  let tail = Promise.resolve();
  const turn = () => new Promise(resolve => setImmediate(resolve));
  const failure = name => Object.assign(Error("private"),{name});
  function connection() {
    const db = {closed:false, close() { db.closed = true; disk.connections.delete(db); },
      createObjectStore(name) { disk.tables[name] = new Map(); },
      transaction(name, mode, options) {
        if (db.closed) throw failure("InvalidStateError");
        if (!disk.tables[name]) throw failure("NotFoundError");
        const queue = [], ended = Promise.withResolvers();
        let rows, state = "active";
        const tx = {
          abort() {
            if (state !== "active") throw failure("InvalidStateError");
            state = "aborted";
            ended.resolve();
            setImmediate(() => tx.onabort?.());
          },
          objectStore() {
            const request = work => { const r = {}; queue.push([r,work]); return r; };
            return {
              getAllKeys:() => request(() => [...rows.keys()]),
              getAll:() => request(() => [...rows.values()]),
              get:key => request(() => rows.get(key)),
              delete:key => request(() => { rows.delete(key); }),
              add(value,key) {
                if (disk.refuse) throw failure(disk.refuse);
                return request(() => {
                  if (rows.has(key)) throw failure("ConstraintError");
                  if (disk.full === "request") throw failure("QuotaExceededError");
                  rows.set(key,value);
                });
              },
            };
          },
        };
        async function work() {
          await turn();
          rows = new Map(disk.tables[name]);
          while (state === "active" && (queue.length || disk.hang)) {
            await (disk.hang ? ended.promise : turn());
            if (state !== "active") break;
            const [r,step] = queue.shift();
            try { r.result = step(); } catch (error) { r.error = error; }
            if (!r.error) r.onsuccess?.({target:r});
            else {
              let prevented = false;
              r.onerror?.({target:r, preventDefault() { prevented = true; }});
              if (!prevented && state === "active") tx.abort();
            }
          }
          if (state !== "active") return;
          if (mode === "readwrite" && disk.full === "commit") return tx.abort();
          if (mode === "readonly" && disk.unreadable) return tx.abort();
          state = "committing";
          if (disk.committing) await disk.committing;
          if (mode === "readwrite") {
            disk.tables[name] = rows;
            disk.strict.push(options?.durability);
          }
          state = "done";
          tx.oncomplete?.();
        }
        if (mode === "readwrite") tail = tail.then(work); else void work();
        return tx;
      }};
    return db;
  }
  disk.indexedDB = {open(name, version) {
    if (disk.denied) throw failure("SecurityError");
    const r = {};
    void (async () => {
      await turn();
      if (disk.opening) await disk.opening;
      if (disk.broken || version < disk.version) {
        r.error = failure(disk.broken ?? "VersionError");
        return r.onerror?.();
      }
      if (version > disk.version) {
        for (const db of [...disk.connections]) db.onversionchange?.();
        assert.equal(disk.connections.size,0,"an old page blocks the upgrade");
        r.result = connection();
        disk.version = version;
        r.onupgradeneeded?.();
      }
      r.result ??= connection();
      disk.connections.add(r.result);
      r.onsuccess?.();
    })();
    return r;
  }};
  return disk;
}
const target = {environmentId:"east",projectId:"p",threadId:"thread",runId:"run"};
function setup(t) {
  const disk = database(), previous = Object.getOwnPropertyDescriptor(globalThis,"indexedDB");
  Object.defineProperty(globalThis,"indexedDB",{value:disk.indexedDB,configurable:true,writable:true});
  t.after(() => previous ? Object.defineProperty(globalThis,"indexedDB",previous) : delete globalThis.indexedDB);
  const f = {disk, sent:[], checked:[], lost:true};
  f.page = async options => {
    const store = await openReplyStore(options);
    const replies = createReplies({
      current:asked => ({...asked,contract:"demo",actor:"owner",owner:"owner",device:"one",generation:1,
        authorized:true,expiresAt:Date.now()+60000,open:true,kind:"user_input",requestId:"req",
        questionId:"q",version:"v1",text:"Which branch?"}),
      async respondToUserInput(command) {
        f.sent.push({command,saved:f.rows()});
        if (f.lost) throw Error("private");
        return f.receipt(command.input.commandId);
      },
      lookup(id) { f.checked.push(id); return !f.lost && f.sent.some(({command}) => command.input.commandId === id) ? f.receipt(id) : null; },
      store,
    });
    return {store,open:(patch = {}) => replies.open({...target,...patch})};
  };
  f.rows = () => [...disk.tables.operations ?? []];
  f.receipt = commandId => ({commandId,environmentId:"east",threadId:"thread",requestId:"req",accepted:true});
  return f;
}

test("a reload finds the operation that was on disk before the send", async t => {
  const f = setup(t), first = await f.page();
  assert.equal(first.store.status(),"ready");
  assert.equal(await first.open().submit("private answer"),"unknown");
  const [{command,saved}] = f.sent;
  assert.equal(saved.length,1);
  assert.deepEqual(f.disk.strict,["strict"]);
  assert.deepEqual(JSON.parse(saved[0][1]),{commandId:command.input.commandId,contract:"demo",...target,
    requestId:"req",questionId:"q",version:"v1",actor:"owner",device:"one",generation:1});
  assert.doesNotMatch(JSON.stringify(f.rows()),/private answer|Which branch/);
  f.checked.length = 0;
  const reloaded = await f.page(), view = reloaded.open();
  assert.equal(view.state,"unknown");
  assert.equal(await view.submit("private answer"),"denied");
  f.lost = false;
  assert.equal(await view.check(),"accepted");
  assert.deepEqual(f.checked,[command.input.commandId]);
  assert.equal(f.sent.length,1);
  // An acceptance is not saved, and nothing is deleted by itself.
  assert.deepEqual(f.rows(),saved);
});

test("only one of several pages sends, and the others can look it up", async t => {
  const f = setup(t), pages = await Promise.all([f.page(),f.page(),f.page()]);
  const views = pages.map(page => page.open());
  assert.ok(views.every(view => view.state === "ready"));
  const results = await Promise.all(views.map((view,i) => view.submit("answer "+i)));
  assert.deepEqual(results.toSorted(),["denied","denied","unknown"]);
  assert.equal(f.sent.length,1);
  assert.equal(f.rows().length,1);
  f.lost = false;
  for (const page of pages) {
    assert.equal(page.open().state,"unknown");
    assert.equal(await page.open().check(),"accepted");
  }
  assert.equal(f.sent.length,1);
});

test("a page loaded before another page's save cannot send again", async t => {
  const f = setup(t), stale = await f.page(), other = await f.page();
  assert.equal(await other.open().submit("first"),"unknown");
  assert.equal(stale.open().state,"ready");
  assert.equal(await stale.open().submit("second"),"denied");
  assert.equal(f.sent.length,1);
  assert.equal(stale.open().state,"unknown");
  // Another question on the same page is unaffected.
  assert.equal(await stale.open({threadId:"other"}).submit("new"),"unknown");
  assert.equal(f.sent.length,2);
});

test("a store that cannot be opened in time sends nothing", async t => {
  const never = new Promise(() => {});
  for (const [patch,status] of [[{denied:true},"unavailable"],[{broken:"UnknownError"},"unavailable"],
    [{version:2},"version"],[{version:1},"unavailable"],[{opening:never},"timeout"],
    [{hang:true},"timeout"],[{unreadable:true},"unavailable"]]) {
    const f = setup(t);
    Object.assign(f.disk,patch);
    const page = await f.page({timeout:60}), label = JSON.stringify(patch);
    assert.equal(page.store.status(),status,label);
    assert.equal(page.open().state,"blocked",label);
    assert.throws(() => page.store.read("slot"),label);
    assert.equal(await page.store.claim("slot","value"),false,label);
    await assert.rejects(page.store.forget(target),{message:"reply store: "+status},label);
    assert.equal(f.sent.length+f.rows().length+f.disk.connections.size,0,label);
  }
  setup(t);
  delete globalThis.indexedDB;
  assert.equal((await openReplyStore()).status(),"unavailable");
});

test("a connection that opens after the deadline is closed and stays unused", async t => {
  const f = setup(t), gate = Promise.withResolvers();
  f.disk.opening = gate.promise;
  const page = await f.page({timeout:20});
  gate.resolve();
  await new Promise(resolve => setTimeout(resolve,20));
  assert.equal(page.store.status(),"timeout");
  assert.equal(f.disk.connections.size,0);
  assert.equal(page.open().state,"blocked");
});

test("a save that fails or hangs sends nothing, and a later attempt can succeed", async t => {
  for (const patch of [{full:"request"},{full:"commit"},{refuse:"DataError"},{hang:true}]) {
    const f = setup(t), page = await f.page({timeout:60}), label = JSON.stringify(patch);
    Object.assign(f.disk,patch);
    assert.equal(await page.open().submit("answer"),"blocked",label);
    assert.equal(f.sent.length+f.rows().length,0,label);
    Object.assign(f.disk,{full:undefined,refuse:undefined,hang:undefined});
    await new Promise(resolve => setTimeout(resolve,10));
    assert.equal(page.open().state,"ready",label);
    assert.equal(await page.open().submit("answer"),"unknown",label);
    assert.equal(f.sent.length,1,label);
  }
});

test("a save confirmed too late is not sent, and then blocks the question", async t => {
  const f = setup(t), page = await f.page({timeout:30}), gate = Promise.withResolvers();
  f.disk.committing = gate.promise;
  assert.equal(await page.open().submit("answer"),"blocked");
  gate.resolve();
  await new Promise(resolve => setTimeout(resolve,20));
  assert.equal(f.rows().length,1);
  assert.equal(page.open().state,"unknown");
  assert.equal(await page.open().submit("answer"),"denied");
  assert.equal(f.sent.length,0);
});

test("a first read that ends after the deadline leaves the store unused", async t => {
  const f = setup(t);
  await (await f.page()).open().submit("answer");
  const gate = Promise.withResolvers();
  f.disk.committing = gate.promise;
  const page = await f.page({timeout:30});
  assert.equal(page.store.status(),"timeout");
  gate.resolve();
  await new Promise(resolve => setTimeout(resolve,20));
  assert.equal(page.store.status(),"timeout");
  assert.equal(page.open().state,"blocked");
  assert.equal(f.sent.length,1);
});

test("a connection lost during the first read ends the wait at once", async t => {
  for (const [event,status] of [["onclose","unavailable"],["onversionchange","version"]]) {
    const f = setup(t), gate = Promise.withResolvers();
    f.disk.committing = gate.promise;
    const opening = f.page({timeout:60_000});
    while (!f.disk.connections.size) await new Promise(setImmediate);
    const [connection] = f.disk.connections;
    connection[event]();
    const page = await Promise.race([opening,new Promise(resolve => setTimeout(resolve,500))]);
    assert.equal(page?.store.status(),status);
    assert.equal(connection.closed,true);
    gate.resolve();
    await new Promise(setImmediate);
    assert.equal(page.store.status(),status);
    assert.equal(page.open().state,"blocked");
  }
});

test("the first reason for stopping stays", async t => {
  for (const event of ["onclose","onversionchange"]) {
    const f = setup(t), page = await f.page(), [connection] = f.disk.connections;
    page.store.close();
    connection[event]();
    assert.equal(page.store.status(),"closed",event);
  }
  const f = setup(t), page = await f.page(), [connection] = f.disk.connections;
  connection.onversionchange();
  connection.onclose();
  assert.equal(page.store.status(),"version");
});

test("a connection that is already closing refuses without an error", async t => {
  const f = setup(t), page = await f.page();
  [...f.disk.connections][0].closed = true; // Its close event has not arrived yet.
  assert.equal(page.store.status(),"ready");
  assert.equal(await page.store.claim("slot","value"),false);
  await assert.rejects(page.store.forget(target),/not deleted/);
  assert.equal(await page.open().submit("answer"),"blocked");
  assert.equal(f.sent.length+f.rows().length,0);
});

test("a deletion keeps to the run it was called with", async t => {
  const f = setup(t), page = await f.page();
  for (const runId of ["ended","active"]) await page.open({runId}).submit("answer");
  const asked = {...target,runId:"ended"}, deleting = page.store.forget(asked);
  asked.runId = "active";
  assert.equal(await deleting,1);
  assert.deepEqual(f.rows().map(([slot]) => JSON.parse(slot)[4]),["active"]);
});

test("a damaged record blocks its question only", async t => {
  const f = setup(t);
  await (await f.page()).open().submit("answer");
  const [[slot,value]] = f.rows(), bytes = new TextEncoder().encode(value);
  for (const damaged of [null,undefined,1,true,false,{},[],[value],[value,value],[value,value,value],"","{",value.slice(0,-1),
    // Everything else that IndexedDB can hold and that a looser check could read as the record.
    new String(value),new Number(1),new Boolean(true),0,NaN,1n,new Date(0),/x/,Error(value),
    JSON.parse(value),{value},[...value],new Map([[slot,value]]),new Set([value]),
    bytes,bytes.buffer,new DataView(bytes.buffer),Uint16Array.from(value,c => c.charCodeAt(0)),new Blob([value]),
    "\ufeff"+value,JSON.stringify(value)].map(damaged => structuredClone(damaged))) {
    f.disk.tables.operations.delete(slot);
    const stale = (await f.page()).open();
    f.disk.tables.operations.set(slot,damaged);
    assert.equal(await stale.submit("answer"),"denied",String(damaged));
    const page = await f.page(), label = String(damaged);
    assert.equal(page.store.status(),"ready",label);
    assert.equal(page.store.read(slot),typeof damaged === "string" ? damaged : "",label);
    assert.equal(page.open(),null,label);
    assert.equal(page.open({threadId:"other"}).state,"ready",label);
  }
  assert.equal(f.sent.length,1);
});

test("a newer page is not blocked, and older pages stop sending", async t => {
  const f = setup(t), page = await f.page(), view = page.open();
  f.disk.indexedDB.open("uncode-replies",2);
  await new Promise(resolve => setTimeout(resolve,20));
  assert.equal(f.disk.version,2);
  assert.equal(page.store.status(),"version");
  assert.equal(await view.submit("answer"),"blocked");
  assert.equal(page.open().state,"blocked");
  assert.equal((await f.page()).store.status(),"version");
  assert.equal(f.sent.length,0);
});

test("a connection lost while saving, or a closed store, sends nothing", async t => {
  for (const [end,status] of [[f => [...f.disk.connections][0].onclose(),"unavailable"],
    [(f,page) => page.store.close(),"closed"]]) {
    const f = setup(t), page = await f.page(), sending = page.open().submit("answer");
    end(f,page);
    assert.equal(await sending,"blocked",status);
    assert.equal(page.store.status(),status);
    assert.equal(page.open().state,"blocked",status);
    assert.equal(f.sent.length,0,status);
    page.store.close();
    assert.equal(page.store.status(),status);
  }
});

test("only the host deletes records, for one complete run", async t => {
  const f = setup(t), page = await f.page();
  const others = [{runId:"next"},{threadId:"other"},{projectId:"other"},{environmentId:"west"}];
  for (const patch of [{},...others]) await page.open(patch).submit("answer");
  // A damaged value is still deleted with its run.
  f.disk.tables.operations.set(f.rows()[0][0],"{");
  f.disk.tables.operations.set("not a slot","{");
  for (const bad of [undefined,{},{...target,runId:undefined},{...target,runId:""},{...target,runId:"  "}])
    await assert.rejects(page.store.forget(bad),TypeError);
  assert.equal(f.rows().length,6);
  f.disk.full = "commit";
  await assert.rejects(page.store.forget(target),/not deleted/);
  f.disk.full = undefined;
  const [slot] = f.rows()[0];
  assert.equal(f.rows().length,6);
  assert.notEqual(page.store.read(slot),null);
  assert.equal(await page.store.forget(target),1);
  assert.equal(await page.store.forget(target),0);
  assert.equal(f.rows().length,5);
  assert.equal(page.store.read(slot),null);
  const reloaded = await f.page();
  for (const patch of others) assert.equal(reloaded.open(patch).state,"unknown",JSON.stringify(patch));
});
