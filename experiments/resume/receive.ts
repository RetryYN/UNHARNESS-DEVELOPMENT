/** Single-host rehearsal. The only effect is a receipt inside the mock issuer DB. */
import { DatabaseSync } from "node:sqlite";
import { isDeepStrictEqual } from "node:util";
import { existsSync } from "node:fs";
import { randomUUID } from "node:crypto";
import { reviewRevision } from "../../unharness/review.ts";
import { admissionRevision, assessAdmission, type AdmissionInput } from "../../unharness/admission.ts";
import { apply, plan, type Input } from "../issuer/trial.ts";

export type Order = {
  operation: string; actor: string; action: "merge" | "admit";
  revision: string; decision: string; generation: number;
  auditRevision?: string;
};
export type Evidence = {
  input: Input;
  grant: Order & { revoked: boolean; expires: number };
  history?: Order & { revoked: boolean; expires: number };
  review: { id: string; revoked: boolean; openFindings: number };
  audit?: AdmissionInput;
};

function binding(o: Order) {
  return JSON.stringify([o.operation, o.actor, o.action, o.revision, o.decision, o.generation, o.auditRevision]);
}

// Trusted simulator only. The receiver has no caller-supplied evidence or command to run.
export function publish(file: string, evidence: Evidence, version: number) {
  if (!Number.isSafeInteger(version) || version < 1) return "rejected";
  const body = JSON.stringify(evidence);
  const db = new DatabaseSync(file);
  try {
    db.exec(`PRAGMA busy_timeout=5000; BEGIN IMMEDIATE;
      CREATE TABLE IF NOT EXISTS authority (id TEXT PRIMARY KEY, version INTEGER NOT NULL, body TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS receipts (operation TEXT PRIMARY KEY, binding TEXT, id TEXT UNIQUE);`);
    const current = db.prepare("SELECT version,body FROM authority WHERE id=?").get(evidence.grant.operation);
    if (current) {
      if (typeof current.version !== "number" || version < current.version) return "rejected";
      if (version === current.version)
        return isDeepStrictEqual(JSON.parse(String(current.body)),JSON.parse(body)) ? "unchanged" : "rejected";
    }
    db.prepare("INSERT OR REPLACE INTO authority VALUES(?,?,?)").run(evidence.grant.operation,version,body);
    db.exec("COMMIT");
    return "published";
  } finally { db.close(); }
}

export function receive(file: string, order: Order, peer: string) {
  if (!existsSync(file)) return {state:"held", reason:"unavailable"};
  const db = new DatabaseSync(file, {open:false});
  try {
    db.open();
    db.exec("PRAGMA busy_timeout=5000; BEGIN IMMEDIATE");
    const row = db.prepare("SELECT body FROM authority WHERE id=? AND version > 0").get(order.operation);
    if (!row) return {state:"held", reason:"unavailable"};
    const {input, grant, history, review, audit}: Evidence = JSON.parse(String(row.body));
    if (!["merge","admit"].includes(order.action) || !order.operation.trim() || !peer.trim() ||
        order.actor !== peer || !Number.isSafeInteger(order.generation) || order.generation < 1)
      return {state:"held", reason:"authority"};
    // A receipt is a historical result. Rechecking it never authorizes another execution.
    const prior = db.prepare("SELECT binding,id FROM receipts WHERE operation=?").get(order.operation);
    if (prior) {
      if (!history || binding(history) !== binding(order) || history.revoked !== false ||
          !Number.isSafeInteger(history.expires) || Date.now() >= history.expires)
        return {state:"held", reason:"authority"};
      return prior.binding === binding(order) ? {state:"replay", id:prior.id}
        : {state:"held", reason:"authority"};
    }
    if (binding(grant) !== binding(order) || grant.revoked !== false || !Number.isSafeInteger(grant.expires))
      return {state:"held", reason:"authority"};
    if (reviewRevision(input.current) !== order.revision || input.run.assignmentEpoch !== order.generation)
      return {state:"held", reason:"target"};
    if (review.id !== order.decision || review.revoked !== false || review.openFindings !== 0)
      return {state:"held", reason:"review-status"};

    // The independent issuer reads committed data on another connection. Its writers
    // share this database and cannot change the head while this transaction owns it.
    const decision = apply(file, input);
    if (decision.verdict !== "pass" || !("id" in decision) || decision.id !== order.decision)
      return {state:"held", reason:"review"};
    if (order.action === "admit" && (!audit || reviewRevision(audit.current) !== order.revision ||
        admissionRevision(audit.current) !== order.auditRevision ||
        audit.run.assignmentEpoch !== order.generation || audit.run.controlEpoch !== input.run.controlEpoch ||
        audit.run.runId !== input.run.runId || audit.run.workerId !== input.run.workerId ||
        !audit.independent ||
        !plan(file,input,[audit.independent.actorId]).eligible.includes(audit.independent.family) ||
        assessAdmission({...audit, nowMs:Date.now()}).verdict !== "pass"))
      return {state:"held", reason:"audit"};
    if (Date.now() >= grant.expires) return {state:"held", reason:"expired"};
    // Never fall back to standalone receipt semantics on a different DB.
    if (!db.prepare("SELECT 1 FROM eligible WHERE operation=?").get(order.operation))
      return {state:"held", reason:"changed"};
    const id = randomUUID();
    db.prepare("INSERT INTO receipts VALUES(?,?,?)").run(order.operation, binding(order), id);
    db.exec("COMMIT");
    return {state:"received", id};
  } catch {
    return {state:"held", reason:"unavailable"};
  } finally {
    if (db.isOpen) db.close(); // Uncommitted transactions roll back on every refusal.
  }
}
