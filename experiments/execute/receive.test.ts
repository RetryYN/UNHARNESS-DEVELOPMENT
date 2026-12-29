import {test, type TestContext} from "node:test";
import {deepStrictEqual as same, equal, throws} from "node:assert/strict";
import {once} from "node:events";
import {mkdtempSync, rmSync} from "node:fs";
import {tmpdir} from "node:os";
import {join} from "node:path";
import {DatabaseSync} from "node:sqlite";
import {Worker, isMainThread, parentPort, workerData} from "node:worker_threads";
import {contribute, issue, read, type Input} from "../issuer/trial.ts";
import {reviewRevision} from "../../unharness/review.ts";
import {admissionRevision} from "../../unharness/admission.ts";
import {publish, receive, type Evidence, type Order} from "./receive.ts";

function setup(t: TestContext, reviewer = "b") {
  const dir = mkdtempSync(join(tmpdir(),"execute-"));
  t.after(() => rmSync(dir,{recursive:true,force:true}));
  const file = join(dir,"issuer.db");
  const current: Input["current"] = {
    tenantId:"fixture", projectId:"test", contractId:"local", requestId:"one", operation:"check",
    inputDigest:"1".repeat(64), policyDigest:"2".repeat(64), packDigest:"3".repeat(64),
    allowedDiffDigest:"4".repeat(64), scopeDigest:"5".repeat(64), contracts:[],
    repositories:[{name:"fixture/repo",base:"a".repeat(40),head:"b".repeat(40),mergeTree:"c".repeat(40)}],
    requiredChecks:["isolated-component","isolated-composition"],
  };
  const run = {revision:reviewRevision(current), workerId:"worker", runId:"run", controlEpoch:1, assignmentEpoch:1};
  const input: Input = {current,run,machine:{...run,state:"completed",
    checks:current.requiredChecks.map(name => ({name,result:"pass",evidenceId:name}))}};
  contribute(file,input,"author","a");
  const decision = issue(file,input,"judge",reviewer,"pass").id;
  const order: Order = {operation:"op",actor:"integrator",action:"merge",generation:1,revision:run.revision,decision};
  const evidence: Evidence = {input,grant:{...order,revoked:false,expires:Date.now()+60000},
    history:{...order,revoked:false,expires:Date.now()+60000},
    review:{id:decision,revoked:false,openFindings:0}};
  let version = 0;
  const update = (next:Evidence) => publish(file,next,++version);
  update(evidence);
  const count = () => {
    const db = new DatabaseSync(file,{readOnly:true});
    try { return db.prepare("SELECT count(*) AS n FROM receipts").get()!.n; }
    finally { db.close(); }
  };
  return {file,order,evidence,update,count,attempt:()=>receive(file,order,"integrator")};
}

if (!isMainThread) {
  if (workerData.hold) {
    // receive reads actor after BEGIN IMMEDIATE. Widen that interval only in this worker.
    const {order} = workerData;
    const actor = order.actor;
    Object.defineProperty(order, "actor", {configurable:true, get() {
      Object.defineProperty(order,"actor",{value:actor});
      parentPort!.postMessage("locked");
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)),0,0,500);
      return actor;
    }});
    parentPort!.postMessage(receive(workerData.file,order,actor));
  } else {
    parentPort!.once("message", () => {
      const result = receive(workerData.file,workerData.order,"integrator");
      if (!workerData.drop) parentPort!.postMessage(result);
    });
    parentPort!.postMessage("ready");
  }
} else {
  async function race(file:string, order:Order, n:number, drop=false) {
    const workers = Array.from({length:n},()=>new Worker(new URL(import.meta.url),{workerData:{file,order,drop}}));
    const replies: {state:string;id:string}[] = [];
    const ready = workers.map(w=>new Promise<void>((resolve,reject)=>{
      w.once("error",reject);
      w.once("message", () => resolve());
    }));
    const done = workers.map(w=>new Promise<void>((resolve,reject)=>{
      w.on("message", msg=>{ if (msg !== "ready") replies.push(msg); });
      w.on("error",reject);
      w.on("exit", code=>code ? reject(Error(String(code))) : resolve());
    }));
    await Promise.all(ready);
    workers.forEach(w=>w.postMessage("go"));
    await Promise.all(done);
    return replies;
  }

  for (const action of ["revoke","contribute"]) {
    test("concurrent writer waits for receive: " + action, async t => {
      const {file,order,evidence,count} = setup(t);
      const worker = new Worker(new URL(import.meta.url),{workerData:{file,order,hold:true}});
      const done = once(worker,"exit");
      try {
        const [signal] = await once(worker,"message");
        equal(signal,"locked");
        const result = once(worker,"message");
        if (action === "revoke") {
          evidence.grant.revoked = true;
          equal(publish(file,evidence,2),"published");
          const db = new DatabaseSync(file,{readOnly:true});
          try {
            const current = db.prepare("SELECT body FROM authority WHERE version=2").get()!;
            equal(JSON.parse(String(current.body)).grant.revoked,true);
          } finally { db.close(); }
        } else {
          contribute(file,evidence.input,"child","c");
          equal(read(file,evidence.input)?.writers.some(w=>w.actor==="c"),true);
        }
        equal((await result)[0].state,"received");
        equal(count(),1);
      } finally { await done; }
    });
  }

  test("publish reports lock timeout without advancing the version", t => {
    const {file,evidence,attempt} = setup(t);
    evidence.grant.revoked=true;
    const lock = new DatabaseSync(file);
    try {
      lock.exec("BEGIN IMMEDIATE");
      throws(()=>publish(file,evidence,2),/database is locked/);
    } finally { lock.close(); }
    equal(publish(file,evidence,2),"published");
    equal(attempt().reason,"authority");
  });

  test("old and conflicting publications cannot undo revocation; a new grant can", t => {
    const {file,evidence,attempt,count} = setup(t);
    const revoked = structuredClone(evidence);
    revoked.grant.revoked=true;
    publish(file,revoked,2);
    publish(file,evidence,1);
    equal(attempt().reason,"authority");
    equal(publish(file,evidence,2),"rejected");
    equal(publish(file,revoked,2),"unchanged");
    equal(publish(file,evidence,1),"rejected");
    for (const version of [0,1.5,NaN,Number.MAX_SAFE_INTEGER+1])
      equal(publish(file,evidence,version),"rejected");
    equal(attempt().reason,"authority");
    equal(count(),0);
    equal(publish(file,evidence,3),"published");
    equal(attempt().state,"received");
    equal(count(),1);
  });

  test("two simultaneous attempts produce one durable receipt", async t => {
    const {file,order,count} = setup(t);
    const results = await race(file,order,2);
    same(results.map(r=>r.state).sort(),["received","replay"]);
    equal(results[0].id,results[1].id);
    equal(count(),1);
  });

  test("lost reply and retry; a changed operation binding is not a replay", async t => {
    const {file,order,count,attempt,evidence,update} = setup(t);
    same(await race(file,order,1,true),[]);
    equal(count(),1);
    const prior = attempt();
    equal(prior.state,"replay");
    same(attempt(),prior);
    for (const mutate of [
      (e:Evidence)=>e.grant.revoked=true, (e:Evidence)=>e.grant.expires=0,
      (e:Evidence)=>e.input.current.repositories=[{...e.input.current.repositories[0],head:"d".repeat(40)}],
    ]) {
      const e = structuredClone(evidence);
      mutate(e);
      update(e);
      same(attempt(),prior);
      equal(receive(file,order,"other").reason,"authority");
    }
    for (const history of [undefined, {...evidence.history!,revoked:true}, {...evidence.history!,expires:0}]) {
      update({...evidence,history});
      equal(attempt().reason,"authority");
    }
    evidence.grant.actor = "different";
    evidence.history!.actor = "different";
    update(evidence);
    equal(receive(file,{...order,actor:"different"},"different").reason,"authority");
    equal(count(),1);
  });

  test("self, coauthor and child family are not independent", t => {
    for (const role of ["author","coauthor","child"] as const) {
      const f = setup(t,role === "author" ? "a" : "b");
      if (role !== "author") contribute(f.file,f.evidence.input,role,"b-alt");
      equal(f.attempt().reason,"review");
      equal(f.count(),0);
    }
  });

  test("a later denial or replaced decision invalidates the earlier approval", t => {
    for (const result of ["fail","pass"] as const) {
      const f = setup(t);
      issue(f.file,f.evidence.input,"later","c",result,{previous:f.order.decision});
      equal(f.attempt().reason,"review");
      equal(f.count(),0);
    }
  });

  test("base, head and planned tree are rechecked independently", t => {
    const f = setup(t);
    for (const field of ["base","head","mergeTree"]) {
      const repo = f.evidence.input.current.repositories[0];
      const changed = structuredClone(f.evidence);
      changed.input.current.repositories = [{...repo,[field]:"f".repeat(40)}];
      f.update(changed);
      equal(f.attempt().reason,"target");
      equal(f.count(),0);
    }
    f.update(f.evidence);
    equal(f.attempt().state,"received");
  });

  test("review, findings, checks, actor, grant and deadline are independent gates", t => {
    const f = setup(t);
    equal(receive(f.file,f.order,"other").reason,"authority");
    for (const change of [
      (e:Evidence)=>e.review.revoked=true, (e:Evidence)=>e.review.openFindings=1,
      (e:Evidence)=>e.grant.revoked=true, (e:Evidence)=>e.grant.expires=Date.now()-1,
      (e:Evidence)=>e.grant.generation++, (e:Evidence)=>delete e.input.machine,
    ]) {
      const e = structuredClone(f.evidence);
      change(e);
      f.update(e);
      equal(f.attempt().state,"held");
      equal(f.count(),0);
    }
    f.update(f.evidence);
    equal(f.attempt().state,"received");
  });

  function admission(t: TestContext) {
    const f = setup(t);
    const {evidence:e,order,update} = f;
    const current = {...e.input.current, artifactDigest:"6".repeat(64), provenanceDigest:"7".repeat(64),
      dependenciesDigest:"8".repeat(64),compositionDigest:"9".repeat(64),destinationsDigest:"a".repeat(64),
      environmentDigest:"b".repeat(64)};
    const run = {...e.input.run,revision:admissionRevision(current)};
    order.action="admit";
    order.auditRevision=run.revision;
    Object.assign(e.grant,order);
    Object.assign(e.history!,order);
    const independent = {...run,actorId:"c",family:"gamma",result:"pass" as const,evidenceId:"audit",
      priorVerdictsHidden:true,mission:"red-team" as const,issuedAtMs:0,expiresAtMs:e.grant.expires,
      revoked:false,openFindings:0};
    e.audit = {current,run,nowMs:0,machine:{...e.input.machine!,...run},independent,
      contributors:{...run,complete:true,writers:[{actorId:"a",family:"alpha"}]}};
    update(e);
    return f;
  }

  test("audit must exclude current issuer contributors", t => {
    for (const role of ["coauthor","child"] as const) {
      const f = admission(t);
      contribute(f.file,f.evidence.input,role,"c");
      equal(f.attempt().reason,"audit");
      equal(f.count(),0);
    }
  });

  test("a consistent audit of a different run cannot authorize admission", t => {
    const f = admission(t);
    for (const change of [{assignmentEpoch:2},{controlEpoch:2},{runId:"other"},{workerId:"other"}]) {
      const e = structuredClone(f.evidence);
      const a = e.audit!;
      for (const record of [a.run,a.machine!,a.independent!,a.contributors!]) Object.assign(record,change);
      f.update(e);
      equal(f.attempt().reason,"audit");
      equal(f.count(),0);
    }
  });

  test("component admission requires the current pinned independent audit", t => {
    const {evidence:e,update,attempt,count} = admission(t);
    update({...e,audit:undefined});
    equal(attempt().reason,"audit");
    const revoked = structuredClone(e);
    revoked.audit!.independent!.revoked=true;
    update(revoked);
    equal(attempt().reason,"audit");
    equal(count(),0);
    update(e);
    equal(attempt().state,"received");
    equal(count(),1);
  });
}
