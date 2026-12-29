// Synthetic host records and output checks. Kept apart from the trial so they can be tested offline.
import assert from "node:assert/strict";

// Accept a pairing address only from the loopback host started by this trial.
// The trailing space matters: a chunk may end in the middle of the address.
export function pairing(output,port){
  const value=output.match(/pairingUrl:\s*(https?:\/\/\S+)\s/)?.[1];
  if(!value) return null;
  const url=new URL(value);
  if(url.origin!=="http://127.0.0.1:"+port) throw Error("unexpected origin");
  return url;
}
// Host output may contain tokens or paths. Report the known shapes of error names only.
export const errorCodes=output=>
  [...new Set(output.match(/ERR_[A-Z_]+|SQLITE_[A-Z_]+|[A-Za-z]+Error|[A-Za-z]+Defect/g))].join(" ");

// One completed run in an otherwise empty database. Returns the project and thread IDs.
export function seed(db,now=Date.now()){
  const projects=db.prepare("SELECT project_id FROM projection_projects").all();
  assert.equal(projects.length,1);
  const projectId=projects[0].project_id;
  assert.equal(db.prepare("SELECT count(*) AS n FROM orchestration_events WHERE aggregate_kind='thread'").get().n,0);
  const id="sample-thread", time=new Date(now-120000).toISOString();
  const modelSelection={instanceId:"codex",model:"default"};
  const thread={id,projectId,title:"Isolated sample",createdBy:"system",creationSource:"server",
    providerInstanceId:"codex",modelSelection,runtimeMode:"approval-required",interactionMode:"default",
    branch:null,worktreePath:null,activeProviderThreadId:null,
    lineage:{parentThreadId:null,relationshipToParent:null,rootThreadId:id},forkedFrom:null,
    createdAt:time,updatedAt:time,archivedAt:null,deletedAt:null};
  const run={id:"sample-run",threadId:id,ordinal:1,providerInstanceId:"codex",modelSelection,
    providerThreadId:null,userMessageId:"sample-input",rootNodeId:null,activeAttemptId:null,
    status:"completed",requestedAt:time,startedAt:time,completedAt:time,checkpointId:null,contextHandoffId:null};
  const insert=db.prepare("INSERT INTO orchestration_events (event_id,aggregate_kind,stream_id,stream_version,event_type,occurred_at,actor_kind,payload_json,metadata_json,application_event_version) VALUES (?,'thread',?,?,?,?,'server',?,'{}',2)");
  db.exec("BEGIN IMMEDIATE");
  insert.run("sample-created",id,1,"thread.created",time,JSON.stringify(thread));
  insert.run("sample-done",id,2,"run.created",time,JSON.stringify(run));
  db.exec(`
    INSERT INTO orchestration_v2_projection_threads
      (thread_id,project_id,title,default_provider,provider_instance_id,runtime_mode,interaction_mode,created_at,updated_at,payload_json)
      SELECT stream_id,json_extract(payload_json,'$.projectId'),json_extract(payload_json,'$.title'),
        'codex','codex','approval-required','default',occurred_at,occurred_at,payload_json
      FROM orchestration_events WHERE event_id='sample-created';
    INSERT INTO orchestration_v2_projection_runs
      (run_id,thread_id,ordinal,provider,provider_instance_id,status,requested_at,completed_at,payload_json)
      SELECT 'sample-run',stream_id,1,'codex','codex','completed',occurred_at,occurred_at,payload_json
      FROM orchestration_events WHERE event_id='sample-done';
  `);
  db.exec("COMMIT");
  return [projectId,id];
}
export function inspect(db,thread){
  const count=table=>db.prepare("SELECT count(*) AS n FROM orchestration_v2_projection_"+table).get().n;
  assert.deepEqual([count("runs"),count("provider_sessions"),count("messages")],[1,0,0]);
  const run=db.prepare("SELECT thread_id,status FROM orchestration_v2_projection_runs WHERE run_id='sample-run'").get();
  assert.ok(run?.thread_id===thread && run.status==="completed");
}
