import {project} from "./panel.mjs";

const position = n => Number.isSafeInteger(n) && n >= 0;
// T3 v0.1.18 ThreadManagementService.isTerminalRunStatus. A checkpoint
// rollback changes the outcome of an ended run without making it active.
const terminal = new Set(["completed","failed","cancelled","interrupted","rolled_back"]);

// A completion marker advances the ledger, not necessarily this thread. Keep
// only comparison data for this target, never a renderable row or RPC session.
const phases = ["queued","preparing","starting","running"];
function checkRewind(history, next, stopping, stamp) {
  // updatedAt belongs to the thread, so compare it even for unseen run IDs.
  if (Number.isFinite(history.stamp) && stamp < history.stamp) return "rollback";
  if (Number.isFinite(history.stamp) && !Number.isFinite(stamp)) return "unconfirmed";
  const current = history.runs.get(history.latest);
  const newer = stamp > history.stamp;
  // Holding the only queued run can legitimately leave no presented run.
  if (!next) {
    if (!current) return;
    if (current.status !== "queued") return "rollback";
    return newer ? undefined : "unconfirmed";
  }
  const previous = history.runs.get(next.runId);
  if (!previous) return;
  // Removing a queued message can expose an earlier run again.
  if (history.latest !== next.runId && !newer)
    return current?.status === "queued" ? "unconfirmed" : "rollback";
  const before = previous.status, after = next.status;
  if (before === "rolled_back" && after !== before) return "rollback";
  // Retrying workspace preparation reuses the run and cancels its interrupt.
  if (["failed","interrupted"].includes(before)) {
    if (after === "preparing") return newer ? undefined : "unconfirmed";
    if (newer && !terminal.has(after)) return "unconfirmed";
  }
  if (terminal.has(before) && !terminal.has(after)) return "rollback";
  if (!newer && before !== after) {
    if (terminal.has(before) && after !== "rolled_back") return "rollback";
    if (phases.includes(after) && phases.indexOf(after) < phases.indexOf(before)) return "rollback";
  }
  if (previous.stopping && !stopping && !terminal.has(after))
    return newer ? "unconfirmed" : "rollback";
}

// A route can report a failure before the first subscription or while hidden.
// Keep only the cursor at failure, even when the route has no row to project.
export function blockBoundary(floor, current, cursor) {
  const connection = Math.max(floor?.connection ?? -1, position(current) ? current : -1);
  const seal = saved => ({...saved,sealed:true,signature:undefined});
  const inactive = new Map();
  for (const [id,saved] of floor?.inactive ?? []) inactive.set(id,seal(saved));
  let boundary = seal(floor);
  if (position(cursor?.generation) && position(cursor.sequence) &&
      cursor.generation >= (boundary.generation ?? -1)) {
    if (cursor.ledger && cursor.ledger !== boundary.ledger) {
      if (boundary.ledger) {
        const {generation,sequence,rejectedThrough,history,pending} = boundary;
        inactive.set(boundary.ledger,seal({generation,sequence,rejectedThrough,history,pending}));
      }
      boundary = {...seal(inactive.get(cursor.ledger)),ledger:cursor.ledger};
      inactive.delete(cursor.ledger);
    }
    boundary.generation = cursor.generation;
    if (cursor.ledger === boundary.ledger)
      boundary.sequence = Math.max(boundary.sequence ?? -1,cursor.sequence);
  }
  return {...boundary,inactive,connection,retired:connection,blocked:true,
    lastConnection:undefined,lastSession:undefined};
}

// One mounted route. Connection notifications are independent of shell delivery.
// A watcher may notify synchronously, before returning its unsubscribe function.
export function followPanel(panel, key, {watchConnection, watchShell, offline = false, floor, onBoundary}) {
  let state = "pending", closed = false, runId = null;
  let stopConnection, stopShell, ticket = 0, connected = false;
  let connection = floor?.connection ?? -1, retired = floor?.retired ?? connection;
  let generation = floor?.generation ?? -1, sequence = floor?.sequence ?? -1;
  let needsSnapshot = true, sealed = floor?.sealed ?? true, signature = floor?.signature;

  let lastSession = floor?.lastSession, lastConnection = floor?.lastConnection, ledger = floor?.ledger;
  let rejectedThrough = floor?.rejectedThrough ?? -1;
  let acceptedConnection = floor?.acceptedConnection, acceptedSession = floor?.acceptedSession;
  let candidate;
  let syncing, pending = floor?.pending;
  const copyHistory = h => h && {...h,runs:new Map(h.runs)};
  let history = copyHistory(floor?.history);
  // Only one pinned route owns this boundary. Shell generations order the
  // stream, but cursor positions and accepted runs belong to each event log.
  const inactive = new Map(floor?.inactive);
  function checkpoint() {
    return {generation,sequence,signature,sealed,rejectedThrough,history,pending,acceptedConnection,acceptedSession};
  }
  function switchLedger(id) {
    if (ledger) inactive.set(ledger,checkpoint());
    const saved = inactive.get(id);
    inactive.delete(id);
    ledger = id;
    history = copyHistory(saved?.history);
    if (history) history.verify = true;
    acceptedConnection = saved?.acceptedConnection;
    acceptedSession = saved?.acceptedSession;
    pending = saved?.pending;
    rejectedThrough = saved?.rejectedThrough ?? -1;
    sequence = saved?.sequence ?? -1;
    signature = saved?.signature;
    sealed = saved?.sealed ?? true;
    needsSnapshot = true;
  }
  function detach() {
    ticket++;
    const stop = stopShell;
    stopShell = undefined;
    stop?.();
  }
  function close(reason = "closed") {
    if (closed) return;
    closed = true;
    state = reason;
    runId = null;
    const blocked = reason === "revoked" || reason === "connection-unavailable";
    const boundary = {...checkpoint(),ledger,inactive,connection,retired,blocked,lastSession,lastConnection};
    onBoundary?.(blocked ? blockBoundary(boundary,connection) : boundary);
    signature = undefined;
    history = undefined;
    panel.revoke();
    detach();
    stopConnection?.();
  }
  function clear(reason, temporary = false) {
    state = reason;
    runId = null;
    needsSnapshot = true;
    if (!temporary && reason !== "gap") sealed = true;
    // Absence of evidence hides the editor. A contradiction or rewind must
    // also discard its draft. Only a verified live binding can restore one.
    const keepDraft = ["synchronizing","unavailable","gap","unconfirmed"].includes(reason);
    panel.update([], reason !== "offline", keepDraft);
  }
  function receive(frame) {
    if (frame?.connection !== undefined && frame.connection !== connection) return;
    const sameSession = frame?.connection === connection && connection === lastConnection &&
      position(lastSession) && frame.session === lastSession;
    if (frame?.kind === "synchronizing") {
      syncing = {generation:frame.generation,session:frame.session,connection};
      return clear("synchronizing",sameSession);
    }
    if (!position(frame?.generation)) return clear("unavailable");
    const switching = frame.ledger !== ledger;
    const saved = switching ? inactive.get(frame.ledger) : undefined;
    const rejected = switching ? saved?.rejectedThrough : rejectedThrough;
    if (frame.generation < generation || frame.generation <= (rejected ?? -1)) {
      if (state === "offline") clear("unconfirmed",true);
      return;
    }
    if (!position(frame.sequence)) return clear("unavailable");
    if (position(lastSession) && position(frame.session) &&
        (frame.session < lastSession || (connection > lastConnection && frame.session === lastSession))) return;
    if (ledger && !frame.ledger) return clear("unavailable");
    if (!["snapshot","update"].includes(frame.kind)) return clear("unavailable");
    const rows = Array.isArray(frame.shells) ?
      frame.shells.filter(s => s?.environmentId === key.environmentId && s.id === key.threadId) : null;
    if (rows?.length && !project(key, rows)) return close("revoked");
    const next = rows?.[0]?.latestRun;
    const source = rows?.[0]?.source;
    const stopping = !!next && source?.latestRunId === next.runId && source?.latestRunStopRequested === true;
    const stamp = Date.parse(rows?.[0]?.updatedAt);
    if (!rows) return clear("unavailable");
    if (next && (typeof next.runId !== "string" || !next.runId.trim())) return clear("unavailable");
    // Compare only the selected projection. An unrelated row or a fresh wall
    // clock reading must not manufacture a conflicting update.
    const value = JSON.stringify([rows.length,next?.runId,next?.status,rows[0]?.updatedAt,stopping]);
    const fresh = (c,s) => frame.kind === "snapshot" && frame.connection === connection &&
      connection > c && position(frame.session) && frame.session > s;
    const waiting = state === "synchronizing" || state === "rollback";
    const resumed = switching ? fresh(saved?.acceptedConnection,saved?.acceptedSession) :
      fresh(acceptedConnection,acceptedSession);
    if (waiting && frame.sequence === (switching ? saved?.sequence : sequence) &&
        !sameSession && !resumed) return;
    const synchronized = state === "synchronizing" && frame.kind === "snapshot" &&
      frame.connection === connection && syncing?.connection === connection &&
      position(frame.session) && frame.session === syncing.session;
    if (switching && ledger && frame.generation === generation) {
      if (generation <= rejectedThrough) return clear("unconfirmed",true);
      if (!fresh(lastConnection,lastSession)) return clear("unavailable");
      if (!saved) {
        // A different run at the exact cursor is a candidate, never a new
        // starting position. Require a second independent observation.
        const corroborated = candidate?.ledger === frame.ledger && candidate.generation === generation &&
          fresh(candidate.connection,candidate.session) && frame.sequence > sequence && candidate.value === value;
        if (!corroborated) {
          if (signature === undefined || frame.sequence !== sequence) return clear("unconfirmed");
          if (signature !== value) {
            candidate = next && history?.latest && !history.runs.has(next.runId) ?
              {ledger:frame.ledger,generation,connection,session:frame.session,value} : undefined;
            return clear("conflict");
          }
        }
      }
    }
    if (switching) {
      candidate = undefined;
      clear("unconfirmed",true);
      switchLedger(frame.ledger);
    }
    // T3 shares its generation counter across environments. A retained
    // marker can cover a skipped generation, but a jump alone proves nothing.
    const target = history?.ledger === frame.ledger ? history : undefined;
    const mark = frame.rewind?.generation;
    const unseen = target && position(mark) && mark > target.generation && mark <= frame.generation;
    if (unseen) target.verify = true;
    if (frame.generation > generation) {
      // T3 can publish a low snapshot and an unrelated delta in one batch.
      // A synchronized bootstrap may instead have caught up from an HTTP cache.
      const rewound = frame.rewind?.generation === frame.generation;
      // HTTP refreshes on an already synchronized socket can lack bootstrap.
      // Require the same generation during sync and verify the held row below.
      const verifyRefresh = rewound && synchronized && sameSession && syncing.generation === frame.generation &&
        frame.sequence === sequence && signature !== undefined && ledger === frame.ledger;
      const bootstrap = frame.rewind?.bootstrap === true;
      if (ledger && position(sequence) && (frame.sequence < sequence || (rewound && !bootstrap && !verifyRefresh))) {
        // Later events in this generation may advance only an unrelated row.
        if (target) target.verify = true;
        generation = rejectedThrough = frame.generation;
        return clear("rollback",sameSession);
      }
      if (!ledger) sequence = -1;
      ledger = frame.ledger;
      generation = frame.generation;
      needsSnapshot = true;
    }
    if (frame.sequence < sequence) {
      if (switching && !target) {
        rejectedThrough = generation;
        return clear("rollback",sameSession);
      }
      if (needsSnapshot) {
        if (target) target.verify = true;
        clear("unconfirmed",true);
      }
      return;
    }
    if (frame.sequence === sequence && sealed) {
      // A subscription retry can synchronize the same RPC session after a
      // cached/error state. A bare replay without synchronization stays sealed.
      const retried = synchronized && sameSession;
      if ((!resumed && !retried) || signature === undefined) return;
    }
    // A later cursor may reflect only another thread. Unlike a failed
    // preparation, a completed run cannot restart under the same run ID.
    const before = next && target?.runs.get(next.runId)?.status;
    if ((["completed","cancelled"].includes(before) && !terminal.has(next.status)) ||
        (before === "rolled_back" && next.status !== before))
      target.verify = true;
    // A gap can advance the cursor without confirming the target. Only
    // a full projection can discharge verification, even after reconnect.
    if (pending?.generation === generation && frame.sequence <= pending.sequence) return;
    if (target?.verify && frame.kind === "snapshot" && rows?.length &&
        (frame.sequence > sequence || signature === undefined)) {
      let reason = checkRewind(target,next,stopping,stamp);
      if (reason === "rollback" && !unseen) reason = "unconfirmed";
      if (reason === "rollback") rejectedThrough = generation;
      if (reason === "unconfirmed") pending = {generation,sequence:frame.sequence};
      if (reason) return clear(reason,sameSession);
    }
    // Only unfiltered deltas have consecutive positions. A full live T3 snapshot
    // already includes all changes through its cursor, even after batching.
    const gap = needsSnapshot || frame.sequence !== sequence + 1;
    if (frame.sequence > sequence) {
      sequence = frame.sequence;
      signature = undefined;
      sealed = false;
    }
    if (target?.verify && (frame.kind === "update" || !rows?.length)) return clear("gap");
    if (frame.kind === "update" && gap && signature === undefined) return clear("gap");
    if (signature !== undefined) {
      if (signature !== value) {
        if (unseen || frame.rewind?.generation === generation) {
          // Reject the entire batch but keep the last verified cursor for a
          // matching full snapshot from the next generation.
          if (target) target.verify = true;
          rejectedThrough = generation;
          return clear("conflict",sameSession);
        }
        candidate = undefined;
        signature = undefined;
        lastConnection = connection;
        lastSession = frame.session ?? lastSession;
        return clear("conflict");
      }
      if (!needsSnapshot) {
        // Shared receipts can change independently of the shell cursor.
        if (state === "live") panel.update(rows,true);
        return;
      }
      if (frame.kind !== "snapshot") return;
    }
    candidate = undefined;
    acceptedConnection = connection;
    acceptedSession = frame.session;
    ledger = frame.ledger;
    signature = value;
    sealed = false;
    lastConnection = connection;
    lastSession = frame.session;
    needsSnapshot = false;
    if (!rows.length) {
      state = "missing";
      runId = null;
      return panel.update([], true, true);
    }
    runId = next?.runId ?? null;
    pending = undefined;
    if (ledger) {
      if (history?.ledger !== ledger) history = {ledger,runs:new Map()};
      if (next) history.runs.set(runId,{status:next.status,stopping});
      history.latest = runId;
      history.stamp = stamp;
      history.generation = generation;
      history.verify = false;
    }
    state = "live";
    panel.update(rows, true);
  }
  function onConnection(value) {
    if (closed) return;
    if (state === "pending" && value === undefined) return;
    if (position(value?.generation) && value.generation < connection) return;
    const cause = value?.lastFailure?.failureCause;
    if (cause === "session_revoked" || cause === "session_expired") {
      if (position(value.generation)) connection = value.generation;
      return close("revoked");
    }
    if (!position(value?.generation) || value.lastFailure?.reason === "authentication") {
      if (position(value?.generation)) connection = value.generation;
      return close("connection-unavailable");
    }
    if (value.phase === "connected" && value.generation <= retired) return;
    if (value.phase === "connected" && connection === value.generation && connected && (stopShell || offline)) return;
    if (connected && (value.phase !== "connected" || connection !== value.generation)) retired = connection;
    connection = value.generation;
    connected = value.phase === "connected";
    // "connecting" can already name the upcoming generation. "offline" ends it.
    if (value.phase === "offline" || value.phase === "blocked") retired = connection;
    subscribe(state === "pending" && !!floor && !floor.blocked);
  }
  function setOffline(value) {
    if (closed || offline === value) return;
    offline = value;
    if (connected) subscribe(true);
  }
  function subscribe(temporary = false) {
    detach();
    clear("offline", temporary);
    if (!connected || offline) return;
    const current = ticket;
    let stop;
    try {
      stop = watchShell(frame => {
        if (!closed && current === ticket) receive(frame);
      });
    } catch {
      if (!closed && current === ticket) clear("unavailable");
      return;
    }
    if (closed || current !== ticket) stop();
    else stopShell = stop;
  }
  try {
    stopConnection = watchConnection(onConnection);
    if (closed) stopConnection();
  } catch {
    close("connection-unavailable");
  }
  return {close, setOffline, status:() => state, runId:() => runId};
}
