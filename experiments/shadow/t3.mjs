import { createHash } from "node:crypto";

// Read-only projection of T3 Code v0.1.17 provider-turn.updated events.
// A trusted host first joins environment, thread, attempt, root node, provider and work stage.
// This function receives only that attempt's selected events, never credentials or an executor.
const fields = ["environmentId", "threadId", "runId", "runAttemptId", "providerThreadId",
  "providerInstanceId", "driver", "nodeId", "stage"];
const states = ["pending", "running", "completed", "failed", "cancelled", "interrupted"];
const terminal = (status) => states.indexOf(status) >= 2;

function requireValue(condition, message) {
  if (!condition) throw new Error(message);
}
function id(value) {
  requireValue(typeof value === "string" && value && value === value.trim(), "missing identity");
  return value;
}
function count(value) {
  requireValue(Number.isSafeInteger(value) && value >= 0, "invalid count");
  return value;
}
function utc(value) {
  requireValue(typeof value === "string" && value.endsWith("Z") && Number.isFinite(Date.parse(value)),
    "UTC timestamp required");
  return value;
}

function counters(turn) {
  const u = turn.turnTokenUsage;
  const usageStatus = u === undefined ? "unavailable" : u?.usageStatus;
  requireValue(["complete", "partial", "unavailable"].includes(usageStatus), "unknown usage status");
  if (u !== undefined) {
    requireValue(u.usageScope === "main_agent" && typeof u.hasSubagents === "boolean", "wrong usage scope");
    requireValue(u.localCommand === undefined || typeof u.localCommand === "boolean", "invalid source");
    requireValue(u.models === undefined || Array.isArray(u.models), "invalid models");
  }
  const models = [...new Set([...(u?.models ?? []), ...(turn.model === undefined ? [] : [turn.model])].map(id))].sort();
  const localCommand = u?.localCommand === true;
  const promptDropped = turn.promptDropped === true;
  const optional = (key) => u?.[key] === undefined ? null : count(u[key]);
  const inputTokens = optional("inputTokens"), outputTokens = optional("outputTokens");
  const cachedInputTokens = optional("cachedInputTokens"), cacheCreationTokens = optional("cacheCreationTokens");
  const reasoningTokens = optional("reasoningTokens");
  if (inputTokens !== null)
    requireValue((cachedInputTokens ?? 0) + (cacheCreationTokens ?? 0) <= inputTokens, "invalid input subset");
  if (outputTokens !== null && reasoningTokens !== null)
    requireValue(reasoningTokens <= outputTokens, "invalid output subset");
  if (usageStatus === "complete")
    requireValue(inputTokens !== null && outputTokens !== null, "missing complete counts");
  const otherUsage = u?.otherUsage === undefined ? null :
    {inputTokens: count(u.otherUsage.inputTokens), outputTokens: count(u.otherUsage.outputTokens)};
  return {
    observedModel: models.length === 1 ? models[0] : null, models, localCommand, promptDropped,
    usageStatus, inputTokens, outputTokens, cachedInputTokens, cacheCreationTokens, reasoningTokens,
    hasSubagents: u?.hasSubagents ?? null, otherUsage,
    mainTokens: usageStatus === "complete" && terminal(turn.status) && !localCommand && !promptDropped
      ? count(inputTokens + outputTokens) : null,
  };
}

export function readTurns(binding, events) {
  const host = Object.fromEntries(fields.map(k => [k, id(binding[k])]));
  const turns = new Map(), seen = new Map(), positions = new Map();
  for (const item of [...events].sort((a, b) => a.sequence - b.sequence)) {
    const e = item.event, t = e?.payload;
    requireValue(item.kind === "event" && e?.type === "provider-turn.updated" && t, "unexpected stream item");
    requireValue(e.threadId === host.threadId && t.runAttemptId === host.runAttemptId &&
      t.providerThreadId === host.providerThreadId && t.nodeId === host.nodeId, "wrong turn binding");
    for (const k of ["runId", "providerInstanceId", "nodeId", "driver"])
      requireValue(e[k] === undefined || e[k] === host[k], "wrong event binding");
    requireValue(!e.cleanup && states.includes(t.status) && count(t.ordinal) > 0, "unusable turn");
    requireValue(t.promptDropped === undefined || t.promptDropped === true, "invalid delivery flag");
    const sequence = count(item.sequence), eventId = id(e.id), turnId = id(t.id);
    const startedAt = t.startedAt === null ? null : utc(t.startedAt);
    const completedAt = t.completedAt === null ? null : utc(t.completedAt);
    requireValue(!startedAt || !completedAt || Date.parse(startedAt) <= Date.parse(completedAt), "invalid interval");
    const row = {...host, turnId, ordinal: t.ordinal, sequence, eventId, occurredAt: utc(e.occurredAt),
      status: t.status, startedAt, completedAt, ...counters(t)};
    // Replayed updates are idempotent. A later turn snapshot replaces the earlier counters.
    const canonical = JSON.stringify(row);
    if (seen.has(eventId)) {
      requireValue(seen.get(eventId) === canonical, "conflicting event");
      continue;
    }
    requireValue(!positions.has(sequence), "conflicting stream position");
    seen.set(eventId, canonical);
    positions.set(sequence, eventId);
    const old = turns.get(turnId);
    if (old) {
      requireValue(old.ordinal === t.ordinal, "turn identity changed");
      requireValue(!terminal(old.status) || old.status === t.status, "terminal state changed");
    }
    turns.set(turnId, row);
  }
  return [...turns.values()].sort((a, b) => a.ordinal - b.ordinal || a.sequence - b.sequence);
}

const tag = /^[A-Za-z0-9._-]{1,100}$/;
const surrogate = dimensions => createHash("sha256").update(JSON.stringify(dimensions)).digest("hex");
function label(value) {
  return value === null || tag.test(id(value)) ? value : "t3." + surrogate([value]);
}

// Feed one scope at a time to providers.calls_report. No scoring or inferred acceptance.
export function callRows(binding, events, labels = {}) {
  const extra = {};
  for (const key of ["case", "revision", "owner", "caller", "caller_model", "parent_run", "requested_model"]) {
    if (labels[key] !== undefined) extra[key] = label(labels[key]);
  }
  return readTurns(binding, events)
    .filter(r => terminal(r.status) && !r.localCommand && !r.promptDropped &&
      (r.startedAt !== null || (r.inputTokens ?? 0) > 0 || (r.outputTokens ?? 0) > 0))
    .map(r => ({
      ...extra, unit: "turn",
      call_id: "t3." + surrogate([r.environmentId, r.threadId, r.runId, r.runAttemptId,
        r.providerInstanceId, r.providerThreadId, r.nodeId, r.turnId]),
      stage: label(r.stage), provider: label(r.driver), actual_model: label(r.observedModel),
      call_tokens: r.mainTokens,
      seconds: r.startedAt && r.completedAt
        ? (Date.parse(r.completedAt) - Date.parse(r.startedAt)) / 1000 : null,
    }));
}
