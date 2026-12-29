// Host-only. Compare complete, append-only receiver observations for one operation.
// The host binds its run to the T3 runId. Neither identifier stands in for the other.
const identity = ["contract","environmentId","projectId","threadId","operation","target","run","runId"];
const stages = ["origin","list","detail","return"];
const id = value => typeof value === "string" && value.length > 0 && value.trim() === value;
const count = n => Number.isSafeInteger(n) && n >= 0;

// read returns t3_thread_read.structuredContent. Keep only the host's opaque IDs
// and thread-level counts. A user_message is not a receipt for an outgoing send.
export async function readT3Receipt(binding, read) {
  if (!binding) return null;
  const key = Object.fromEntries(identity.map(k => [k,binding[k] ?? null]));
  for (const [k,value] of Object.entries(key)) {
    if (value === null && ["operation","target","run"].includes(k)) continue;
    if (!id(value) || !/^[a-zA-Z0-9._:%-]+$/.test(value)) return null;
  }
  const generation = binding.generation ?? null;
  if (generation !== null && (!count(generation) || generation < 1)) return null;
  const {environmentId,threadId} = key;
  const link = "](t3-thread://v2/" + environmentId + "/" + threadId + ")";
  const t3 = {runs:null,received:null};
  const receipt = {...key,generation,starts:null,sends:null,
    reservations:null,postings:null,t3};
  let afterPosition = -1, received = 0, itemCount;
  const seen = new Set();
  while (true) {
    let page;
    try {
      page = await read({environmentId,threadId,view:"messages",afterPosition,
        limit:100,runLimit:1,maxCharsPerItem:1});
    } catch { /* Do not retain transport errors or payloads. */ }
    if (!page) return null;
    const thread = page.thread;
    if (thread?.threadId !== threadId || thread.projectId !== key.projectId ||
        (thread.environmentId !== undefined && thread.environmentId !== environmentId) ||
        thread.archived || thread.movedTo || thread.latestRunId !== key.runId ||
        typeof thread.link !== "string" || !thread.link.endsWith(link)) return null;
    const runs = count(thread.runCount) && thread.runCount > 0 ? thread.runCount : null;
    if (afterPosition === -1) {
      t3.runs = runs;
      itemCount = thread.itemCount;
    } else if (runs !== t3.runs) return null;
    // A failed continuation cannot authenticate the rest of this observation.
    const incomplete = afterPosition === -1 && page.hasMore !== true ? receipt : null;
    if (!Array.isArray(page.items) || thread.itemCount !== itemCount ||
        (afterPosition !== -1 && page.items.length === 0)) return incomplete;
    const positions = new Set();
    let last = afterPosition;
    for (const item of page.items) {
      if (!id(item?.itemId) || seen.has(item.itemId) || !id(item.type) ||
          !count(item.position) || item.position <= afterPosition || positions.has(item.position) ||
          ![undefined,null,"local","inherited","synthetic"].includes(item.visibility)) return incomplete;
      seen.add(item.itemId);
      positions.add(item.position);
      last = Math.max(last,item.position);
      if (item.type === "user_message" && item.visibility !== "inherited" &&
          item.visibility !== "synthetic") received++;
    }
    if (page.hasMore === false) {
      t3.received = received;
      return receipt;
    }
    if (page.hasMore !== true || last === afterPosition || page.nextPosition !== last) return incomplete;
    afterPosition = last;
  }
}

function growth(a,b) {
  return count(a) && count(b) && b >= a ? b - a : null;
}

function additions(before, after) {
  if (![before, after].every(rows => Array.isArray(rows) && [...rows].every(id))) return null;
  const current = new Set(after);
  return before.every(key => current.has(key)) ? current.size - new Set(before).size : null;
}

function postings(rows) {
  if (!Array.isArray(rows)) return null;
  const entries = new Map();
  for (const row of rows) {
    if (!id(row?.id) || !id(row.usage) ||
        (entries.has(row.id) && entries.get(row.id) !== row.usage)) return null;
    entries.set(row.id, row.usage);
  }
  return entries;
}

function postingChanges(before, after) {
  const unknown = {additionalPostings:null,duplicatePostings:null,viewPostings:null};
  const a = postings(before), b = postings(after);
  if (!a || !b) return unknown;
  for (const [entry, usage] of a) if (b.get(entry) !== usage) return unknown;
  const duplicates = entries => entries.size - new Set(entries.values()).size;
  const additionalPostings = b.size - a.size;
  // A new entry during the interval may belong to work already in progress.
  return {additionalPostings,duplicatePostings:duplicates(b) - duplicates(a),
    viewPostings:additionalPostings === 0 ? 0 : null};
}

export function reconcileTrip(display, before, after) {
  const matched = before !== after && identity.every(k => id(before?.[k])) &&
    Number.isSafeInteger(before.generation) && before.generation > 0 &&
    Array.isArray(display) && display.length === stages.length &&
    stages.every((stage,i) => display[i]?.stage === stage) &&
    [...display, after].every(row => row?.generation === before.generation &&
      identity.every(k => row[k] === before[k]));
  const observed = before?.t3 || after?.t3 ? {t3:{
    runs:matched ? growth(before.t3?.runs,after.t3?.runs) : null,
    received:matched ? growth(before.t3?.received,after.t3?.received) : null,
  }} : {};
  if (!matched) return {matched:false, starts:null, sends:null, reservations:null,
    additionalPostings:null, duplicatePostings:null, viewPostings:null, lostEdits:null, ...observed};
  return {matched, ...observed,
    starts:additions(before.starts, after.starts),
    sends:additions(before.sends, after.sends),
    reservations:additions(before.reservations, after.reservations),
    ...postingChanges(before.postings, after.postings),
    lostEdits:display.every(row => id(row.edit))
      ? Number(display.some(row => row.edit !== display[0].edit)) : null};
}
