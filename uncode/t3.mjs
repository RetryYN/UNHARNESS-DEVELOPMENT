// Node host only. The host owns the grant, transport and replaceable display.
import {readTurns} from "../experiments/shadow/t3.mjs";
import {readBoard, render} from "./view.mjs";

import {t3State} from "./board.mjs";
const tag = value => typeof value === "string" && /^[a-zA-Z0-9._:-]{1,160}$/.test(value);

function observedModel(result, key, runId) {
  const runs = result.recentRuns?.filter(r => r.runId === runId);
  if (runs?.length === 1 && tag(runs[0].executedModel)) return runs[0].executedModel;
  // Optional host-selected provider events. Never guess an attempt from thread titles.
  const {binding, events} = result;
  if (!binding || binding.runId !== runId || binding.environmentId !== key.environmentId ||
      binding.threadId !== key.threadId) return null;
  const model = readTurns(binding, events).at(-1)?.observedModel;
  return tag(model) ? model : null;
}

export function openThread({contract, projectId, environmentId, threadId}, {authorized, read, replace}) {
  const key = Object.freeze({contract, projectId, environmentId, threadId});
  if (!Object.values(key).every(tag)) throw new Error("invalid host binding");
  const origin = `t3-thread://v2/${environmentId}/${threadId}`;
  let revoked = false, generation = 0, pinnedRun;
  function revoke() {
    revoked = true;
    generation++;
    replace("");
  }
  function permitted() {
    if (revoked) return false;
    try {
      if (authorized(key) === true) return true;
    } catch { /* Treat an unavailable grant as revoked. */ }
    revoke();
    return false;
  }
  function page(now, sessions) {
    return render(readBoard({contract, scope:{contract, projects:[projectId]}, now,
      stale_after_seconds:60, sessions}));
  }
  async function refresh() {
    if (!permitted()) return;
    const ticket = ++generation;
    let result;
    try {
      result = await read({environmentId, threadId, runLimit:1, limit:1, maxCharsPerItem:1});
    } catch { /* Never send transport details to the page. */ }
    if (ticket !== generation || !permitted()) return;
    const now = new Date().toISOString();
    const t = result?.thread;
    if (!t || t.threadId !== threadId || t.projectId !== projectId || t.movedTo || t.archived ||
        (t.environmentId !== undefined && t.environmentId !== environmentId) ||
        typeof t.link !== "string" || !t.link.endsWith(`](${origin})`)) {
      replace(page(now, null));
      return;
    }
    if (pinnedRun !== undefined && pinnedRun !== (t.latestRunId ?? null)) {
      replace(render({now, rows:null, switched:true}));
      return;
    }
    pinnedRun = t.latestRunId ?? null;
    let model = null;
    try {
      if (pinnedRun) model = observedModel(result, key, pinnedRun);
    } catch { /* An unusable model observation gives no model. */ }
    replace(page(now, [{project:projectId, environment:environmentId, session:threadId,
      title:"T3 の作業", origin, connection:"connected", observed_at:now,
      state:t3State(t.status), model, worker:null, run:null, verdict:null,
      question:null, stop:null, revision:null, usage:null}]));
  }
  return {refresh, revoke};
}
