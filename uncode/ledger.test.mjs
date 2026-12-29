import test from "node:test";
import assert from "node:assert/strict";
import {followPanel} from "./subscription.mjs";

const key = {environmentId:"east",projectId:"demo",threadId:"same"};
function fixture() {
  let floor, connect, push, follow, visible, c = 1;
  const panel = {update(rows) { visible = rows[0]?.latestRun ?? null; }, revoke() { visible = null; }};
  function mount() {
    follow = followPanel(panel,key,{floor,onBoundary:b=>{ floor=b; },
      watchConnection(cb) { connect=cb; cb({phase:"connected",generation:c}); return ()=>{}; },
      watchShell(cb) { push=cb; return ()=>{}; }});
  }
  mount();
  return {
    notify(frame) { push(frame); },
    step(action) {
      if (action === "reconnect") {
        connect({phase:"offline",generation:c});
        connect({phase:"connected",generation:++c});
      } else {
        if (action === "revoked") connect({generation:c,phase:"blocked",lastFailure:{failureCause:"session_revoked"}});
        else if (action === "unavailable") connect(null);
        else follow.close();
        if (action !== "navigate") c++;
        mount();
      }
    },
    send(ledger,generation,sequence,status,extra={}) {
      const runId = ledger === "B" ? "second" : "first";
      const shells = status ? [{...key,id:key.threadId,title:"private",latestRun:{runId,status},
        updatedAt:generation > 2 && sequence > 8 ? "2026-01-02T00:00:00Z" : "2026-01-01T00:00:00Z"}] : [];
      push({kind:"snapshot",ledger,generation,sequence,shells,session:c,connection:c,...extra});
    },
    read() { return [follow.status(),follow.runId(),visible]; }
  };
}

// 2 x 2 x 2 x 2 x 2 = 32 complete reprojections at the saved cursor.
for (const via of [false,true]) for (const error of [false,true])
for (const sync of [false,true]) for (const session of [1,null])
for (const http of [false,true])
test("refresh "+JSON.stringify({via,error,sync,session,http}), () => {
  const f=fixture();
  f.send("A",1,8,"completed");
  if (error) f.notify(null);
  if (via) f.send("B",2,1,"running");
  if (sync) f.notify({kind:"synchronizing",generation:3,connection:1,session:1});
  f.send("A",3,8,"completed",{session,rewind:http ? {generation:3,bootstrap:false} : undefined});
  const accepted = sync ? session === 1 : !http && !error;
  if (accepted) assert.deepEqual(f.read(),["live","first",{runId:"first",status:"completed"}]);
  else {
    assert.deepEqual(f.read().slice(1),[null,null]);
    if (sync && !session) assert.equal(f.read()[0],"synchronizing");
  }
});

for (const mode of ["confirm","same connection","replacement","return"])
test("unseen candidate "+mode, () => {
  const f=fixture();
  f.send("A",1,8,"completed");
  f.step("reconnect");
  f.send("B",1,8,"running");
  assert.deepEqual(f.read(),["conflict",null,null]);
  if (mode === "replacement") {
    f.send("D",1,8,"running",{shells:[{...key,id:key.threadId,latestRun:{runId:"third",status:"running"}}]});
    assert.equal(f.read()[0],"conflict");
  }
  if (mode === "return") {
    f.send("A",1,8,"completed");
    assert.equal(f.read()[1],"first");
  }
  if (mode !== "same connection") f.step("reconnect");
  f.send("B",1,9,"running");
  assert.deepEqual(f.read().slice(1),mode === "confirm" ? ["second",{runId:"second",status:"running"}] : [null,null]);
});

test("same generation return to an empty ledger rejects a lower cursor", () => {
  const f=fixture();
  f.send("A",1,8,null);
  f.send("B",2,1,"running");
  f.step("reconnect");
  f.send("A",2,4,"running");
  assert.deepEqual(f.read(),["rollback",null,null]);
  f.send("A",2,9,"running");
  assert.deepEqual(f.read(),["rollback",null,null]);
  f.send("A",3,9,"running");
  assert.equal(f.read()[1],"first");
});

test("equal cursors resume independently in both directions", () => {
  const f=fixture();
  f.send("A",1,8,"completed");
  f.send("B",2,1,"running");
  f.step("reconnect");
  f.send("A",3,8,"completed");
  assert.equal(f.read()[1],"first");
  f.send("B",4,1,"running");
  assert.equal(f.read()[1],"second");
});

for (const mode of ["alias","rollback","direct"]) test("resume A after "+mode, () => {
  const f=fixture();
  f.send("A",1,8,"completed");
  f.step("reconnect");
  if (mode === "rollback") f.send("A",2,4,"running");
  if (mode === "alias") {
    f.send("C",1,8,"completed");
    assert.equal(f.read()[1],"first");
    f.send("C",1,9,"running",{shells:[{...key,id:key.threadId,latestRun:{runId:"second",status:"running"}}]});
  } else f.send("B",3,1,"running");
  assert.equal(f.read()[1],"second");
  f.send("A",4,8,"completed");
  assert.deepEqual(f.read(),["live","first",{runId:"first",status:"completed"}]);
});

for (const mode of ["revoked","unavailable","conflict","missing"]) test("clear foreign display after "+mode, () => {
  const f=fixture();
  const status = mode === "missing" ? null : "completed";
  f.send("A",1,8,status);
  if (mode === "conflict") f.send("A",1,8,"running");
  f.send("B",2,1,"running");
  if (["revoked","unavailable"].includes(mode)) {
    f.step(mode);
    f.send("B",3,2,"running");
  }
  assert.equal(f.read()[1],"second");
  f.send("A",4,8,status,mode === "missing" ? {kind:"update"} : {});
  assert.deepEqual(f.read().slice(1),[null,null]);
});

for (const mode of ["direct","conflict","B","remount"]) test("no free start for C after "+mode, () => {
  const f=fixture();
  f.send("A",1,8,"completed");
  if (mode === "conflict") f.send("A",1,8,"running");
  if (mode === "B") f.send("B",2,1,"running");
  f.step(mode === "remount" ? mode : "reconnect");
  f.send("C",mode === "B"?2:1,mode === "B"?2:9,"running");
  assert.deepEqual(f.read().slice(1),[null,null]);
});

for (const marked of [true,false]) test("missing cursor rejects rollback generation "+marked, () => {
  const f=fixture();
  f.send("A",1,8,null);
  f.send("B",2,1,"running");
  f.send("A",3,marked?9:4,"running",marked ? {rewind:{generation:3,bootstrap:false}} : {});
  assert.deepEqual(f.read(),["rollback",null,null]);
  f.send("A",3,10,"running");
  assert.deepEqual(f.read(),["rollback",null,null]);
  f.send("A",4,10,"running");
  assert.equal(f.read()[1],"first");
});

// Independent truth table for full snapshots with a fresh timestamp on advance.
// Fixed prefix A8, optional boundary and B1, then a single probe.
const states = [null,"completed","cancelled","rolled_back","failed","interrupted"];
function expected(before,boundary,via,probe,after) {
  if (probe === "new C") return after;
  if (probe === "late C") return null;
  if (probe === "equal A") return ["revoked","unavailable","conflict"].includes(boundary) ? null : before;
  if (before === "rolled_back" && after !== before) return null;
  if (["completed","cancelled"].includes(before) && ["running","preparing"].includes(after)) return null;
  if (via && ["failed","interrupted"].includes(before) && after === "running") return null;
  return after;
}
for (const before of states) test("snapshot matrix from "+before, () => {
  for (const boundary of ["none","navigate","reconnect","revoked","unavailable","conflict"])
  for (const via of [false,true])
  for (const probe of ["new C","late C","equal A","advance A"])
  for (const after of (probe === "equal A" ? [before] : ["preparing","running","completed","rolled_back"])) {
    const f=fixture();
    f.send("A",1,8,before);
    if (boundary === "conflict") f.send("A",1,8,"running");
    else if (boundary !== "none") f.step(boundary);
    if (via) f.send("B",2,1,"running");
    if (probe === "late C") {
      f.step("reconnect");
      f.send("C",via?2:1,via?2:9,after);
    } else f.send(probe === "new C"?"C":"A",3,probe === "equal A"?8:9,after);
    const status = expected(before,boundary,via,probe,after);
    assert.deepEqual(f.read().slice(1),status ? ["first",{runId:"first",status}] : [null,null],
      JSON.stringify({before,boundary,via,probe,after}));
  }
});

for (const before of ["cancelled","rolled_back"]) for (const path of ["normal","navigate"])
test("terminal guard "+before+" "+path, () => {
  const f=fixture();
  f.send("A",1,8,before);
  if (path === "navigate") f.step(path);
  f.send("A",3,9,"running");
  assert.deepEqual(f.read(),["unconfirmed",null,null]);
  if (before === "rolled_back") {
    f.send("A",3,10,"completed");
    assert.deepEqual(f.read(),["unconfirmed",null,null]);
  }
});

test("malformed frames cannot replace the ledger or move its cursor", () => {
  const f=fixture();
  f.send("A",1,8,"completed");
  f.send("B",9,99,"running",{kind:"unknown"});
  f.send("A",8,98,"running",{shells:null});
  f.send("A",2,9,"completed");
  assert.equal(f.read()[1],"first");
});
