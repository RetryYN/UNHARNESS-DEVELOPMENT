/** AT-03 ordinary review only. The application point is a local decision, never a merge. */
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { replay } from "../independent/pr_replay.ts";
import { assessReview, reviewRevision, type ReviewInput, type Run } from "../../unharness/review.ts";

const issuer = fileURLToPath(new URL("./issuer.ts", import.meta.url));
// Fixture directory, independent of the actor's own claims.
const families = new Map([["a", "alpha"], ["b", "beta"], ["b-alt", "beta"], ["c", "gamma"]]);
const actor = (actorId: string) => ({ actorId, family: families.get(actorId) ?? "unknown" });
type Role = "author" | "coauthor" | "child";
export type Snapshot = {
  writers: { role: Role; actor: string; revision: string }[];
  count: number;
  head?: { id: string; actor: string; result: "pass" | "fail"; run: Run };
};
export type Input = Pick<ReviewInput, "current" | "run" | "machine">;

function request(db: string, input: Input, message: object, drop = false) {
  const { tenantId, projectId, contractId, requestId } = input.current;
  const scope = JSON.stringify([tenantId, projectId, contractId, requestId]);
  const child = spawnSync(process.execPath, [issuer, db, ...(drop ? ["drop-response"] : [])], {
    input: JSON.stringify({ scope, revision: reviewRevision(input.current), ...message }),
    encoding: "utf8", timeout: 10000,
  });
  if (child.error || child.status !== 0 || (!drop && !child.stdout.trim()))
    throw new Error(child.stderr || "issuer unavailable", { cause: child.error });
  return drop ? undefined : JSON.parse(child.stdout);
}

export function contribute(db: string, input: Input, role: Role, id: string) {
  request(db, input, { action: "writer", role, actor: id });
}

export function issue(db: string, input: Input, operation: string, id: string,
                      result: "pass" | "fail", options: { drop?: boolean; previous?: string; resolution?: string } = {}) {
  if (!families.has(id)) throw new Error("unknown reviewer");
  return request(db, input, { action: "issue", operation, actor: id, input, result,
    previous: options.previous ?? null, resolution: options.resolution ?? null }, options.drop);
}

// Trusted fixture for a separately recorded resolution, not a permission to resolve findings.
export function recordResolution(db: string, input: Input, denial: string, evidence: string) {
  return request(db, input, { action: "resolution", denial, evidence });
}

export function read(db: string, input: Input): Snapshot | undefined {
  try {
    return request(db, input, { action: "read" });
  } catch {
    // Never fall back to a cached approval or initialize a missing issuer.
    return undefined;
  }
}

export function apply(db: string, input: Input) {
  const snapshot = read(db, input);
  if (!snapshot) return { verdict: "pending", reason: "issuer-unavailable" };
  return evaluate(input, snapshot);
}

export function evaluate(input: Input, snapshot: Snapshot) {
  const { head, writers } = snapshot;
  if (!head) return { verdict: "pending", reason: "no-decision" };
  const decision = assessReview({
    current: input.current, run: input.run, machine: input.machine,
    independent: { ...head.run, ...actor(head.actor), priorVerdictsHidden: true,
      result: head.result, evidenceId: head.id },
    contributors: { ...input.run, complete: writers.some(w => w.role === "author" && w.revision === input.run.revision),
      writers: writers.map(w => actor(w.actor)) },
  });
  return { ...decision, id: head.id };
}

export function plan(db: string, input: Input, available: string[]) {
  const writers = read(db, input)?.writers;
  if (!writers?.some(w => w.role === "author" && w.revision === reviewRevision(input.current)) ||
      writers.some(w => !families.has(w.actor)))
    return { eligible: [], alternative: "verify-lineage" };
  const authors = writers.filter(w => w.role !== "child").map(w => actor(w.actor).family);
  const children = writers.filter(w => w.role === "child").map(w => actor(w.actor).family);
  const { eligible } = replay({
    families: available.filter(id => families.has(id)).map(id => actor(id).family),
    prs: [{ id: input.current.requestId, author: authors[0], coauthors: authors.slice(1), children,
      path: "src/fixture.ts", before: "1", after: "2" }],
  }).trials[0];
  return { eligible, alternative: eligible.length ? null : "split-change-or-reassign" };
}
