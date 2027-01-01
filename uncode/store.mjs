// Browser storage for createReplies. Await openReplyStore() before creating the
// replies and pass the result even when it failed: a failed store refuses to send,
// whereas leaving the store out would send without a saved record.
const table = "operations", version = 1;
const run = ["environmentId","projectId","threadId","runId"];

export async function openReplyStore({timeout = 5000} = {}) {
  // Synchronous view of the records. It may lag behind other pages, so it only
  // decides what to show. The add() in claim() alone decides who may send.
  const records = new Map();
  let db, status = "opening";
  // The first reason stays. A connection event may still arrive after it.
  function stop(reason) {
    if (status === "opening" || status === "ready") status = reason;
    db?.close();
  }
  await new Promise(resolve => {
    function settle(reason) {
      if (status !== "opening") return;
      clearTimeout(timer);
      if (reason === "ready") status = reason;
      else stop(reason);
      resolve();
    }
    const timer = setTimeout(settle,timeout,"timeout");
    try {
      const opening = indexedDB.open("uncode-replies",version);
      opening.onupgradeneeded = () => opening.result.createObjectStore(table);
      opening.onerror = () => settle(opening.error?.name === "VersionError" ? "version" : "unavailable");
      opening.onsuccess = () => {
        db = opening.result;
        // The open may succeed after the deadline. Do not keep that connection.
        if (status !== "opening") return db.close();
        // Let a newer page upgrade. This page then stops sending.
        db.onversionchange = () => status === "opening" ? settle("version") : stop("version");
        db.onclose = () => status === "opening" ? settle("unavailable") : stop("unavailable");
        try {
          const tx = db.transaction(table,"readonly"), rows = tx.objectStore(table);
          const keys = rows.getAllKeys(), values = rows.getAll();
          tx.onabort = () => settle("unavailable");
          tx.oncomplete = () => {
            keys.result.forEach((slot,i) => records.set(slot,values.result[i]));
            settle("ready");
          };
        } catch { settle("unavailable"); }
      };
    } catch { settle("unavailable"); }
  });

  // Resolves to true only once the transaction is on disk. work() receives the table.
  function write(work, done) {
    return new Promise(resolve => {
      let tx;
      try { tx = db.transaction(table,"readwrite",{durability:"strict"}); }
      catch { return resolve(false); /* The connection is already closing. */ }
      const timer = setTimeout(() => {
        resolve(false);
        // Too late to abort: the record may stay, and then blocks the question.
        try { tx.abort(); } catch { /* Already finished. */ }
      },timeout);
      tx.onabort = () => { clearTimeout(timer); resolve(false); };
      tx.oncomplete = () => {
        clearTimeout(timer);
        done();
        resolve(status === "ready");
      };
      try { work(tx.objectStore(table)); } catch { tx.abort(); }
    });
  }

  return {
    // "ready", or why nothing can be sent: "timeout", "version", "unavailable", "closed".
    status: () => status,
    read(slot) {
      if (status !== "ready") throw Error("reply store: "+status);
      if (!records.has(slot)) return null;
      const value = records.get(slot);
      // No record is empty text, so createReplies refuses it like any other damaged one.
      return typeof value === "string" ? value : "";
    },
    async claim(slot, value) {
      if (status !== "ready") return false;
      let held = false, winner = value;
      const saved = await write(rows => {
        const adding = rows.add(value,slot);
        adding.onerror = event => {
          if (adding.error?.name !== "ConstraintError") return;
          // Another page was first. Keep its record, so that this page can look it up.
          event.preventDefault();
          held = true;
          const reading = rows.get(slot);
          reading.onsuccess = () => { winner = reading.result; };
        };
      },() => records.set(slot,winner));
      return saved && !held;
    },
    // Deletes the records of one run, damaged ones included, and returns their number.
    // Call it only after the run has ended: a deleted question could be sent again.
    async forget(target) {
      // Fix the run now. The caller may reuse its object before the deletion starts.
      const wanted = run.map(field => target?.[field]);
      if (!wanted.every(value => typeof value === "string" && value.trim()))
        throw TypeError("reply store: a complete run is required");
      if (status !== "ready") throw Error("reply store: "+status);
      // reply.mjs builds a slot as [contract, environment, project, thread, run, ...].
      function belongs(slot) {
        try { return wanted.every((value,i) => JSON.parse(slot)[i+1] === value); }
        catch { return false; }
      }
      let slots = [];
      const removed = await write(rows => {
        const listing = rows.getAllKeys();
        listing.onsuccess = () => {
          slots = listing.result.filter(belongs);
          for (const slot of slots) rows.delete(slot);
        };
      },() => slots.forEach(slot => records.delete(slot)));
      if (!removed) throw Error("reply store: records were not deleted");
      return slots.length;
    },
    close() { if (status === "ready") stop("closed"); },
  };
}
