// One host instance shared by all views. Only a trusted, synchronous host can
// identify the current principal/device, delegation and single free-text question.
const route = ["environmentId","projectId","threadId","runId"];
const scope = ["contract",...route,"requestId","questionId","version"];
const fixed = [...scope,"actor","device","generation","text"];
const nonempty = value => typeof value === "string" && value.trim().length > 0;
const same = (fields,a,b) => fields.every(field => a[field] === b[field]);

export function createReplies({current,respondToUserInput,lookup}) {
  const operations = new Map();
  // Views learn only of a confirmed acceptance. A pending or unknown send
  // proves nothing, so it never reaches into another view through this path.
  const listeners = new Set();
  function watch(listener) {
    const entry = () => listener();
    listeners.add(entry);
    return () => listeners.delete(entry);
  }
  function grant(target) {
    let q;
    try { q = current(target); } catch { return null; }
    if (q?.authorized !== true || q.actor !== q.owner || q.kind !== "user_input" ||
        ![...scope,"actor","device","text"].every(field => nonempty(q[field])) ||
        !Number.isSafeInteger(q.generation) || q.generation < 1 ||
        !Number.isSafeInteger(q.expiresAt) || q.expiresAt <= Date.now() ||
        !same(route,q,target)) return null;
    return q;
  }

  function open(target, {includeAccepted = false} = {}) {
    const key = Object.freeze(Object.fromEntries(route.map(field => [field,target[field]])));
    const q = grant(key);
    if (!q || typeof q.open !== "boolean") return null;
    const pinned = Object.freeze(Object.fromEntries(fixed.map(field => [field,q[field]])));
    const slot = JSON.stringify(scope.map(field => pinned[field]));
    function permitted(requireOpen) {
      const live = grant(key);
      return live && same(fixed,live,pinned) && (!requireOpen || live.open === true);
    }
    function observe(record, receipt) {
      if (!permitted(false)) return "denied";
      if (receipt?.accepted === true && receipt.commandId === record.commandId &&
          same(["environmentId","threadId","requestId"],receipt,pinned) && !record.accepted) {
        record.accepted = true;
        for (const listener of listeners) {
          // A broken view cannot change the outcome of the send.
          try { listener(); } catch { /* It rechecks on its next refresh. */ }
        }
      }
      return record.accepted ? "accepted" : "unknown";
    }
    async function check() {
      const record = operations.get(slot);
      if (!permitted(false) || !record || !same(fixed,record.pinned,pinned)) return "denied";
      if (record.accepted) return "accepted";
      let receipt;
      try { receipt = await lookup(record.commandId); } catch { /* Still unresolved. */ }
      return observe(record,receipt);
    }
    // Only this view's own submit answers true. Another view of the question does not.
    let own;
    const claimed = () => own !== undefined && operations.get(slot) === own;
    async function submit(answer) {
      if (!nonempty(answer)) return "denied";
      const prior = operations.get(slot);
      if (prior) return prior.answer === answer ? check() : "denied";
      if (!permitted(true)) return "denied";
      // Claim before crossing the transport boundary. A timeout never frees this slot.
      const record = {pinned,answer,commandId:crypto.randomUUID(),accepted:false,pending:true};
      operations.set(slot,record);
      own = record;
      let receipt;
      try {
        receipt = await respondToUserInput({environmentId:key.environmentId,input:{
          threadId:key.threadId, commandId:record.commandId, requestId:pinned.requestId,
          answers:{[pinned.questionId]:answer},
        }});
      } catch { /* The receiver may have accepted the command. */ }
      record.pending = false;
      const state = observe(record,receipt);
      return state === "unknown" ? check() : state;
    }
    const prior = operations.get(slot);
    // A receiver can close the prompt before its acknowledgement reaches us.
    if (!q.open && (!prior || (prior.accepted && !includeAccepted))) return null;
    if (prior && !same(fixed,prior.pinned,pinned)) return null;
    return {identity:JSON.stringify(pinned),expiresAt:q.expiresAt,
      question:{open:true,id:pinned.questionId,version:pinned.version,text:pinned.text},
      state:prior ? (prior.accepted ? "accepted" : prior.pending ? "pending" : "unknown") : "ready",submit,check,claimed};
  }
  return {open,watch};
}
