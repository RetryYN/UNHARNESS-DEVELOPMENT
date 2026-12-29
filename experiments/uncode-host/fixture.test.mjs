import assert from "node:assert/strict";
import {DatabaseSync} from "node:sqlite";
import test from "node:test";
import {errorCodes,inspect,pairing,seed} from "./fixture.mjs";

// Minimal tables containing only the columns this trial writes or reads. Not the host's schema.
function database(projects = ["sample-project"]) {
  const db = new DatabaseSync(":memory:");
  db.exec(`
    CREATE TABLE projection_projects(project_id);
    CREATE TABLE orchestration_events(event_id UNIQUE,aggregate_kind,stream_id,stream_version,event_type,
      occurred_at,actor_kind,payload_json,metadata_json,application_event_version);
    CREATE TABLE orchestration_v2_projection_threads(thread_id,project_id,title,default_provider,
      provider_instance_id,runtime_mode,interaction_mode,created_at,updated_at,payload_json);
    CREATE TABLE orchestration_v2_projection_runs(run_id,thread_id,ordinal,provider,provider_instance_id,
      status,requested_at,completed_at,payload_json);
    CREATE TABLE orchestration_v2_projection_provider_sessions(id);
    CREATE TABLE orchestration_v2_projection_messages(id);
  `);
  for (const id of projects) db.prepare("INSERT INTO projection_projects VALUES(?)").run(id);
  return db;
}
const now = Date.parse("2026-01-01T00:02:00Z");

test("seeded events and the displayed rows describe the same completed run", t => {
  const db = database();
  t.after(() => db.close());
  const [project,thread] = seed(db,now);
  assert.deepEqual([project,thread],["sample-project","sample-thread"]);
  inspect(db,thread);
  const events = db.prepare("SELECT event_type,occurred_at,payload_json FROM orchestration_events ORDER BY stream_version").all();
  assert.deepEqual(events.map(e => [e.event_type,e.occurred_at]),
    [["thread.created","2026-01-01T00:00:00.000Z"],["run.created","2026-01-01T00:00:00.000Z"]]);
  const row = db.prepare("SELECT * FROM orchestration_v2_projection_threads").get();
  assert.deepEqual([row.project_id,row.title,row.payload_json],[project,"Isolated sample",events[0].payload_json]);
  assert.throws(() => seed(db,now),assert.AssertionError); // A used database is never seeded again.
});

test("a database that is not freshly prepared is refused", t => {
  for (const projects of [[],["one","two"]]) {
    const db = database(projects);
    t.after(() => db.close());
    assert.throws(() => seed(db,now),assert.AssertionError);
    assert.equal(db.prepare("SELECT count(*) AS n FROM orchestration_events").get().n,0);
  }
});

test("inspection rejects an extra run, session or message, a changed state and another thread", t => {
  for (const change of [
    "INSERT INTO orchestration_v2_projection_runs(run_id) VALUES('extra')",
    "INSERT INTO orchestration_v2_projection_provider_sessions VALUES('extra')",
    "INSERT INTO orchestration_v2_projection_messages VALUES('extra')",
    "UPDATE orchestration_v2_projection_runs SET status='running'",
    "UPDATE orchestration_v2_projection_runs SET thread_id='other'",
  ]) {
    const db = database();
    t.after(() => db.close());
    const [,thread] = seed(db,now);
    db.exec(change);
    assert.throws(() => inspect(db,thread),assert.AssertionError,change);
  }
});

test("a pairing address is accepted only when complete and from the isolated host", () => {
  const line = "ready\npairingUrl: http://127.0.0.1:4100/pair#fictional";
  assert.equal(pairing(line,4100),null); // The next chunk may continue the address.
  assert.equal(pairing(line+"\n",4100).hash,"#fictional");
  assert.equal(pairing("ready\n",4100),null);
  for (const url of ["http://127.0.0.1:4101/","https://127.0.0.1:4100/","http://example.org:4100/"])
    assert.throws(() => pairing(`pairingUrl: ${url}\n`,4100),/^Error: unexpected origin$/);
});

test("startup failures expose error names, not addresses or paths", () => {
  const output = "TypeError: http://127.0.0.1:4100/pair#fictional\nERR_ACCESS_DENIED /isolated/state\nTypeError";
  assert.equal(errorCodes(output),"TypeError ERR_ACCESS_DENIED");
  assert.equal(errorCodes("no known name"),"");
});
