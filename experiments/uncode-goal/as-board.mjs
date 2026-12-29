// Feeds the shared record to plan A (the existing list parts), to find what A cannot take.
import {classify} from "./classify.mjs";

// The existing list has no code for recovery, dependency waits or unobserved work: they stay null.
const STATE = {human: "waiting_reply", running: "running", returned: "completed", unstarted: "queued"};

export function toBoard(record) {
  return {contract: "demo", scope: {contract: "demo", projects: ["demo"]}, now: record.now,
    stale_after_seconds: record.stale_after_seconds,
    sessions: record.works.map(w => {
      const {state} = classify(w, record), q = w.facts?.question;
      // The record has no project, environment or session. These are visible stand-ins, not observations.
      return {project: "demo", environment: "記録なし", session: w.id, run: null, title: w.title, worker: w.owner,
        model: null, state: STATE[state] ?? null, verdict: null, connection: null, observed_at: w.observed_at,
        question: state === "human" ? {open: true, id: q.id, version: q.version, text: q.text} : null,
        stop: null, revision: null, usage: null, origin: null};
    })};
}
