/** Disposable SQLite issuer. One request per process; no credentials or network. */
import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { evaluate, type Input, type Snapshot } from "./trial.ts";

type Request = { scope: string; revision: string } & (
  | { action: "read" }
  | { action: "writer"; role: "author" | "coauthor" | "child"; actor: string }
  | { action: "resolution"; denial: string; evidence: string }
  | { action: "issue"; operation: string; actor: string; result: "pass" | "fail"; input: Input;
      previous: string | null; resolution: string | null }
);

function snapshot(db: DatabaseSync, scope: string): Snapshot {
  const head = db.prepare(`SELECT id, body FROM decisions WHERE scope = ?
    ORDER BY seq DESC LIMIT 1`).get(scope);
  // Keep every earlier contributor until removal of their work can be established.
  const writers = db.prepare("SELECT role, actor, revision FROM writers WHERE scope = ? ORDER BY rowid")
    .all(scope) as Snapshot["writers"];
  const count = Number(db.prepare("SELECT count(*) AS n FROM decisions WHERE scope = ?").get(scope)!.n);
  return { writers, count, head: head && { ...JSON.parse(String(head.body)), id: head.id } };
}

function handle(db: DatabaseSync, request: Request) {
  const { scope, revision } = request;
  if (request.action === "read") return snapshot(db, scope);
  db.exec(`
    CREATE TABLE IF NOT EXISTS writers(scope TEXT, revision TEXT, role TEXT, actor TEXT);
    CREATE TABLE IF NOT EXISTS resolutions(denial TEXT, revision TEXT, evidence TEXT UNIQUE);
    CREATE TABLE IF NOT EXISTS decisions(seq INTEGER PRIMARY KEY, scope TEXT NOT NULL,
      operation TEXT NOT NULL, id TEXT UNIQUE NOT NULL, body TEXT NOT NULL, UNIQUE(scope, operation));
  `);
  if (request.action === "writer") {
    db.prepare("INSERT INTO writers VALUES(?,?,?,?)").run(scope, revision, request.role, request.actor);
    return { recorded: true };
  }
  const { head, writers } = snapshot(db, scope);
  if (request.action === "resolution") {
    if (head?.result !== "fail" || head.id !== request.denial || !request.evidence.trim())
      return { error: "wrong-denial" };
    db.prepare("INSERT INTO resolutions VALUES(?,?,?)").run(head.id, revision, request.evidence);
    return { recorded: true };
  }
  const { operation, actor, result, input, previous, resolution } = request;
  const { run } = input;
  if (!operation.trim() || run.revision !== revision || !["pass", "fail"].includes(result))
    throw new Error("invalid decision");
  // Transport field order is not part of an operation's identity.
  const { runId, workerId, controlEpoch, assignmentEpoch } = run;
  const body = JSON.stringify({ actor, result, previous, resolution,
    run: { revision, runId, workerId, controlEpoch, assignmentEpoch } });
  const prior = db.prepare("SELECT id, body FROM decisions WHERE scope = ? AND operation = ?")
    .get(scope, operation);
  if (prior) return prior.body === body ? { id: prior.id } : { error: "operation-conflict" };
  if (previous !== (head?.id ?? null)) return { error: "stale-head" };
  const id = randomUUID();
  if (head?.result === "fail") {
    if (!db.prepare("SELECT 1 FROM resolutions WHERE denial=? AND revision=? AND evidence=?")
        .get(head.id, revision, resolution)) return { error: "unresolved-denial" };
    const proposed = { id, actor, result, run };
    if (evaluate(input, { writers, count: 0, head: proposed }).reason !== "reviewed")
      return { error: "ineligible-review" };
  }
  db.prepare("INSERT INTO decisions(scope,operation,id,body) VALUES(?,?,?,?)")
    .run(scope, operation, id, body);
  return { id };
}

const request: Request = JSON.parse(readFileSync(0, "utf8"));
const readOnly = request.action === "read";
const db = new DatabaseSync(process.argv[2], { readOnly });
try {
  if (!readOnly) db.exec("PRAGMA busy_timeout=5000");
  db.exec(readOnly ? "BEGIN" : "BEGIN IMMEDIATE");
  const answer = handle(db, request);
  db.exec("COMMIT");
  if (process.argv[3] !== "drop-response") console.log(JSON.stringify(answer));
} finally {
  db.close();
}
