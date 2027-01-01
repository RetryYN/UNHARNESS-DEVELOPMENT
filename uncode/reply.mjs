// One host instance shared by all views. Only a trusted, synchronous host can
// identify the current principal/device, delegation and single free-text question.
const route = ["environmentId","projectId","threadId","runId"];
const scope = ["contract",...route,"requestId","questionId","version"];
const fixed = [...scope,"actor","device","generation","text"];
// Only identifiers may outlive the page. The question and answer texts never do.
const saved = fixed.filter(field => field !== "text");
const uuid = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const nonempty = value => typeof value === "string" && value.trim().length > 0;
const same = (fields,a,b) => fields.every(field => a[field] === b[field]);

// store is optional: read(slot) returns the saved string or null at once, and
// claim(slot,value) resolves to true only if it atomically saved the first value.
export function createReplies({current,respondToUserInput,lookup,store}) {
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
    // Without a usable record a send may still exist, so neither lookup nor send is safe.
    // null: the record is damaged or not ours. false: the store cannot be read now.
    function recall() {
      const known = operations.get(slot);
      if (known || !store) return known;
      let value;
      try { value = store.read(slot); } catch { return false; }
      try {
        if (value === null) return undefined;
        if (typeof value !== "string") return null;
        const {commandId,...binding} = JSON.parse(value);
        if (typeof commandId !== "string" || !uuid.test(commandId) || !same(saved,binding,pinned)) return null;
        const record = {pinned,commandId,accepted:false,pending:false};
        operations.set(slot,record);
        return record;
      } catch { return null; }
    }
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
      // Nothing is sent before the save is settled, so there is nothing to look up until then.
      // If it failed, another page may hold the saved operation.
      if (!permitted(false)) return "denied";
      // Another send can start as soon as a failed save frees the slot.
      for (let held; (held = operations.get(slot))?.saving;) {
        if (!same(fixed,held.pinned,pinned)) return "denied";
        await held.saving;
        if (!permitted(false)) return "denied";
      }
      const record = recall();
      if (record === false) return "blocked";
      if (!record || !same(fixed,record.pinned,pinned)) return "denied";
      if (record.accepted) return "accepted";
      let receipt;
      try { receipt = await lookup(record.commandId); } catch { /* Still unresolved. */ }
      return observe(record,receipt);
    }
    // True once this view's own submit handed its answer to the transport. Until then, and
    // in every other view of the question, the typed text was not sent.
    let handed = false;
    const claimed = () => handed;
    async function save(record) {
      try {
        if (await store.claim(slot,JSON.stringify({commandId:record.commandId,
          ...Object.fromEntries(saved.map(field => [field,pinned[field]]))})) === true) {
          record.saving = undefined;
          return true;
        }
      } catch { /* Without a saved record nothing is sent. */ }
      // Another page may have saved first. Otherwise a later attempt can succeed.
      operations.delete(slot);
      return false;
    }
    // "blocked": nothing was sent, but the grant for this question still stands.
    // "denied": it does not, or another answer holds the question.
    const unsent = () => permitted(false) ? "blocked" : "denied";
    // A record there, even one that is damaged or not ours, may be another answer.
    async function unsaved() {
      // Another view can start its own save as soon as a failed one frees the slot.
      // As in check, a lost grant or a save that is not this view's own is not waited for.
      for (let held; permitted(false) && (held = operations.get(slot))?.saving;) {
        if (!same(fixed,held.pinned,pinned)) return "denied";
        await held.saving;
      }
      if (!permitted(false)) return "denied";
      const record = recall();
      return record === undefined || record === false ? unsent() : "denied";
    }
    async function submit(answer) {
      // A lost grant neither reads the store nor waits for a save.
      if (!nonempty(answer) || !permitted(false)) return "denied";
      const prior = recall();
      if (prior === false) return "blocked";
      if (prior === null || prior && (!same(fixed,prior.pinned,pinned) || prior.answer !== answer)) return "denied";
      // An answer that was not saved was not sent. Another page's result is not its result.
      if (prior) return prior.saving && !await prior.saving ? unsaved() : check();
      if (!permitted(true)) return "denied";
      // Claim before crossing the transport boundary. A timeout never frees this slot.
      const record = {pinned,answer,commandId:crypto.randomUUID(),accepted:false,pending:true};
      operations.set(slot,record);
      if (store) {
        // Save before sending, so that a reload at any later point finds the operation.
        record.saving = save(record);
        if (!await record.saving) return unsaved();
        if (!permitted(true)) {
          record.pending = false;
          return unsent();
        }
      }
      handed = true;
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
    const prior = recall();
    if (prior === null) return null;
    // A receiver can close the prompt before its acknowledgement reaches us.
    // A store that cannot be read now may recover. Show the question, but send nothing.
    if (!q.open && (!prior || (prior.accepted && !includeAccepted))) return null;
    if (prior && !same(fixed,prior.pinned,pinned)) return null;
    return {identity:JSON.stringify(pinned),expiresAt:q.expiresAt,
      question:{open:true,id:pinned.questionId,version:pinned.version,text:pinned.text},
      state:prior === false ? "blocked" : prior ? (prior.accepted ? "accepted" : prior.pending ? "pending" : "unknown") : "ready",submit,check,claimed};
  }
  return {open,watch};
}
