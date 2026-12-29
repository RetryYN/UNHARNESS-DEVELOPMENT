/** Pure policy examples. The trusted baseline authenticates records, checks revocation,
 * supplies the full delegation chain and classifies the actual effect of each action.
 * These results do not grant permissions, apply rules or replace independent review.
 */
type Context = { projectId: string; taskId: string; revision: string; feedbackId: string };
export type FeedbackGrant = Context & {
  expiresAtMs: number;
  readTargets: readonly string[];
  editTargets: readonly string[];
  feedbackTargets: readonly string[]; // Original scope or a confirmed amendment.
};
export type FeedbackAction = Context & {
  targetId: string;
  effect: "inspect" | "edit" | "persistent-rule" | "required-ci";
};
const id = (s: unknown) => typeof s === "string" && s.length > 0 && s.trim() === s &&
  !/[\x00-\x1f\x7f]/.test(s) && !/^(unknown|不明)$/i.test(s);
const contains = (list: readonly string[], key: string) => Array.isArray(list) && list.includes(key);

// Evaluate one target at a time. A broader investigation never widens the edit scope.
export function assessFeedback(grants: readonly FeedbackGrant[], action: FeedbackAction, nowMs: number) {
  if (!Array.isArray(grants) || !grants.length || !Number.isSafeInteger(nowMs) || nowMs < 0 ||
      ![action.projectId, action.taskId, action.revision, action.feedbackId, action.targetId].every(id))
    return "hold";
  for (const grant of grants) {
    if (!grant || grant.projectId !== action.projectId || grant.taskId !== action.taskId ||
        grant.revision !== action.revision || grant.feedbackId !== action.feedbackId ||
        !Number.isSafeInteger(grant.expiresAtMs) || nowMs >= grant.expiresAtMs ||
        !contains(grant.readTargets, action.targetId)) return "hold";
    if (action.effect === "edit" && (!contains(grant.editTargets, action.targetId) ||
        !contains(grant.feedbackTargets, action.targetId))) return "hold";
  }
  switch (action.effect) {
    case "inspect": return "inspect";
    case "edit": return "edit";
    case "persistent-rule":
    case "required-ci": return "propose-only";
    default: return "hold";
  }
}

// Scope identifies the affected project and rule. Revisions identify immutable content.
export type RuleTarget = { scopeId: string; baseline: string; candidate: string };
type Decision = RuleTarget & { actor: "human" | "agent"; approved: boolean };
const paths = ["edit", "check", "approve", "merge", "stop", "restore"] as const;
type Proof = RuleTarget & {
  evaluatedBy: string;
  allowed: Partial<Record<typeof paths[number], boolean>>;
  forbiddenBlocked: boolean;
  // Actual mandatory prerequisites after combining the candidate with active rules.
  prerequisites: Readonly<Record<string, readonly string[]>>;
};

// Start with actions that need nothing. A missing predecessor or cycle leaves work stuck.
function executable(graph: Proof["prerequisites"]) {
  if (!graph || typeof graph !== "object" || Array.isArray(graph)) return false;
  const pending = new Map(Object.entries(graph));
  if (!paths.every(p => pending.has(p))) return false;
  const ready = new Set<string>();
  while (pending.size) {
    const before = pending.size;
    for (const [step, needs] of pending) {
      if (!id(step) || !Array.isArray(needs)) return false;
      if (Array.from(needs).every(p => ready.has(p))) {
        ready.add(step);
        pending.delete(step);
      }
    }
    if (before === pending.size) return false;
  }
  return true;
}

// Only the candidate is at stake. The existing policy remains in force.
export function assessRuleCandidate(target: RuleTarget, decision?: Decision, proof?: Proof) {
  const matches = (r: RuleTarget) => r.scopeId === target.scopeId &&
    r.baseline === target.baseline && r.candidate === target.candidate;
  if (![target.scopeId, target.baseline, target.candidate].every(id) ||
      target.baseline === target.candidate || !decision || !matches(decision) ||
      decision.actor !== "human" || decision.approved !== true || !proof || !matches(proof) ||
      proof.evaluatedBy !== target.baseline || proof.forbiddenBlocked !== true ||
      !executable(proof.prerequisites) ||
      !paths.every(path => proof.allowed?.[path] === true)) return "keep-baseline";
  return "eligible";
}
