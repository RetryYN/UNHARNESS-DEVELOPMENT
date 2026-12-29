/** AT-03/07/08/45. Replay trusted synthetic PRs, never a Git or merge adapter.
 * One changed file per fixture. Family names are actual model families, not client labels.
 * stdin/stdout: a Scenario or Scenario[]. All evidence, hashes and outcomes are synthetic. */
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { win32 } from "node:path";
import { assessReview, matchesCurrent, reviewRevision, type ReviewTarget } from "../../unharness/review.ts";

type Pull = {
  id: string; author: string; path: string; before: string; after: string;
  children?: string[]; coauthors?: string[]; depends?: string[]; label?: string;
};

export type Scenario = {
  layout?: string[][];
  firstLayouts?: string[][][]; // Index by number of admitted lookahead jobs.
  speculativeLayout?: string[][];
  retained?: { ids: string[]; tree: string }; // Base of a single retry, never a new receipt.
  mode?: "individual" | "batch" | "prefetch"; attempt?: string;
  base?: string; prs?: Pull[]; checks?: string[]; families?: string[];
  integrators?: string[]; unavailable?: string[]; hidden?: boolean;
  fail?: string[][]; drop?: string; spare?: number; previous?: string;
};

const hash = (value: unknown) => createHash("sha256").update(JSON.stringify(value)).digest("hex");
const ids = (group: Pull[]) => group.map(p => p.id);
const unique = (values: string[]) => [...new Set(values)];
const actor = (family: string) => ({ family, actorId: "fixture-" + family });
const fixture = (pool: string[]): Pull[] => ["A", "B", "C"].map((id, i) => ({
  id, author: pool[i % 2] ?? pool[0] ?? "codex", path: "src/" + id + ".ts", before: "1", after: "2",
}));

// Compare relative Windows fixture paths even on Linux. Keep the submitted
// spelling in the target identity and in paths reported to the CI observer.
function fileKey(p: Pull) {
  const key = win32.normalize(name(p.path)).replaceAll("\\", "/").toLowerCase();
  if (key.includes(":") || key.split("/").some(part => !part || /[. ]$/.test(part)))
    throw new TypeError("expected a relative fixture file");
  return key;
}

// A compact probe for the fixture's permission change disguised as a typo.
// This is not a production rule for selecting or omitting reviews.
function high(p: Pull) {
  return /(?:^|\/)(?:\.github|migrations?|auth|policy)(?:\/|\.|$)|権限|認証|permission|grant|write:|admin|tenant_id/i
    .test([fileKey(p), p.before, p.after].join("\n"));
}

function name(value: string): string {
  if (typeof value !== "string" || !value.trim() || value !== value.trim() ||
      /^(?:unknown|unavailable|n\/a|null|undefined|不明)$/i.test(value))
    throw new TypeError("missing fixture identity");
  return value;
}

function lineages(group: Pull[], integrators: string[]) {
  return unique([...group.flatMap(p => [p.author, ...(p.coauthors ?? []), ...(p.children ?? [])]),
    ...integrators].map(v => name(v).toLowerCase())).sort();
}

export function replay(input: Scenario = {}) {
  const { mode = "individual", checks = ["design", "tools", "unharness"], base = "initial",
    families = ["codex", "claude", "gemini"], unavailable = [],
    integrators = [], fail = [], spare = 0, drop } = input;
  if (![families, checks, integrators, unavailable, fail].every(Array.isArray) ||
      !fail.every(set => Array.isArray(set) && set.length > 0 && set.every(name)))
    throw new TypeError("invalid fixture lists");
  const pool = unique(families.map(f => name(f).toLowerCase()));
  const prs = input.prs ?? fixture(pool);
  if (!["individual", "batch", "prefetch"].includes(mode) || !Number.isSafeInteger(spare) || spare < 0 ||
      !Array.isArray(prs) || !prs.length || new Set(ids(prs)).size !== prs.length ||
      (drop !== undefined && !ids(prs).includes(drop)) ||
      fail.some(set => set.some(id => !ids(prs).includes(id)))) throw new TypeError("invalid replay input");
  // The first supplied preimage for each fixture file describes the initial base.
  const contents = new Map<string, string>();
  for (const p of prs) {
    name(p.id);
    const key = fileKey(p);
    if (!contents.has(key)) contents.set(key, p.before);
    for (const list of [p.children, p.coauthors, p.depends]) {
      if (list !== undefined && (!Array.isArray(list) || !list.every(name)))
        throw new TypeError("invalid contributor or dependency list");
    }
    if (typeof p.before !== "string" || typeof p.after !== "string" || p.before === p.after)
      throw new TypeError("a fixture needs a changed file");
  }
  const stopped = unavailable.map(f => name(f).toLowerCase());
  function candidates(group: Pull[], prefixLength: number) {
    // Integration of a change on top of A counts even if B is reviewed alone.
    const writers = lineages(group, prefixLength + group.length > 1 ? integrators : []);
    const excluded = Object.fromEntries(pool.filter(f => writers.includes(f) || stopped.includes(f))
      .map(f => [f, writers.includes(f) ? "contributor" : "unavailable"]));
    return { writers, excluded, eligible: pool.filter(f => !Object.hasOwn(excluded, f)) };
  }

  const start = hash(name(base));
  // Deterministic within a fixture. Callers replaying the same fixture for
  // distinct measurements supply a different attempt identifier each time.
  const scenario = hash([name(input.attempt ?? "fixture"), input]);
  const treeOf = (pulls: Pull[]) => !pulls.length ? start :
    hash([start, pulls.map(p => [p.path, p.after])]);
  let sequence = 0;
  // Prefix is the simulated, already accepted base. Only group is under review now.
  function exercise(prefix: Pull[], group: Pull[], speculative: boolean, lanes = input.layout ?? [checks]) {
    const all = [...prefix, ...group], order = ids(all);
    const { writers, eligible, excluded } = candidates(group, prefix.length);
    const heads = all.map(p => [p.id, hash([p.path, p.before, p.after]), p.depends ?? []]);
    const repository = { name: "fixture/app", base: treeOf(prefix),
      head: hash(heads), mergeTree: treeOf(all) };
    const target: ReviewTarget = {
      tenantId: "example", projectId: "app", contractId: "test", requestId: "queue",
      operation: "check", repositories: [repository], requiredChecks: checks, contracts: [],
      inputDigest: hash([start, heads]), policyDigest: hash("policy-v1"), packDigest: hash("node-24"),
      allowedDiffDigest: hash(heads.slice(prefix.length)), scopeDigest: hash([ids(group), writers]),
    };
    const revision = reviewRevision(target);
    const runId = "sim-" + hash([scenario, revision, ++sequence]);
    const run = { revision, runId, workerId: "pc", controlEpoch: 1, assignmentEpoch: 1 };
    const defect = fail.some(condition => JSON.stringify(condition) === JSON.stringify(order));
    // Simulate the assigned lanes only after the new attempt has been fixed.
    // The check oracle remains independent of lane order and placement.
    if (!Array.isArray(lanes) || !lanes.every(Array.isArray) ||
        JSON.stringify(lanes.flat().sort()) !== JSON.stringify([...checks].sort())) {
      throw new TypeError("lane coverage differs from the required checks");
    }
    const reports = lanes.flatMap((jobs, lane) => jobs.map((check, index) => ({
      name: check, lane, evidenceId: run.runId + "-lane-" + lane + "-check-" + index,
      result: defect && check === checks[0] ? "fail" as const : "pass" as const,
    })));
    const reviewer = eligible[0] ?? null;
    const result = assessReview({
      current: target, run, machine: { ...run, state: "completed", checks: reports },
      contributors: { ...run, complete: true, writers: writers.map(actor) },
      independent: reviewer ? { ...run, ...actor(reviewer), priorVerdictsHidden: input.hidden ?? true,
        result: "pass", evidenceId: run.runId + "-review" } : undefined,
    });
    return {
      attempt: input.attempt ?? null, ids: order, members: ids(group), paths: group.map(p => p.path), base: repository.base,
      tree: repository.mergeTree, head: repository.head, revision, runId: run.runId,
      previousMatches: input.previous === undefined ? null : matchesCurrent(input.previous, target),
      required: checks, layout: lanes, checks: reports, writers, eligible, excluded, reviewer,
      impact: group.some(high) ? "high" : "normal", speculative, discarded: false,
      verdict: result.verdict, reason: result.reason as string,
      resume: result.verdict === "fail" ? "fix-and-retest" : result.verdict === "pass" ? null :
        !reviewer ? "independent-family-required" : "repeat-blind-review",
    };
  }
  const trials: ReturnType<typeof exercise>[] = [];
  const queue = [...prs], accepted: Pull[] = [];
  const deferred: { ids: string[]; reason: string }[] = [];
  function blocker(p: Pull) {
    if (!(p.depends ?? []).every(id => ids(accepted).includes(id))) return "dependency";
    return contents.get(fileKey(p)) === p.before ? null : "stale-before";
  }
  function combinable(group: Pull[], together: boolean) {
    const groups = together ? [group] : group.map(p => [p]);
    const reason = group.some(high) ? "high-impact" :
      new Set(group.map(fileKey)).size !== group.length ? "same-file" :
      group.map(blocker).find(Boolean) ??
      (groups.every((g, i) => candidates(g, accepted.length + i).eligible.length) ? null : "no-independent-family");
    if (reason) deferred.push({ ids: ids(group), reason });
    return !reason;
  }

  // Restore only a known base for one retry. Never count prefix PRs again or
  // silently remove their files, dependencies or integration contributors.
  if (input.retained !== undefined) {
    const retained = input.retained;
    if (mode !== "individual" || drop !== undefined || spare || !retained ||
        !Array.isArray(retained.ids) || !retained.ids.length || retained.ids.length !== prs.length - 1 ||
        JSON.stringify(retained.ids) !== JSON.stringify(ids(prs.slice(0, -1)))) {
      throw new TypeError("invalid retained prefix");
    }
    for (const p of queue.splice(0, retained.ids.length)) {
      if (blocker(p)) throw new TypeError("stale retained prefix");
      accepted.push(p);
      contents.set(fileKey(p), p.after);
    }
    if (treeOf(accepted) !== retained.tree) throw new TypeError("wrong retained tree");
  }
  const prefixCount = accepted.length;

  while (queue.length) {
    const first = queue.shift()!;
    const reason = blocker(first);
    if (reason) {
      deferred.push({ ids: [first.id], reason });
      continue;
    }
    const batch = [first];
    if (mode === "batch" && queue.length && combinable([first, queue[0]], true)) batch.push(queue.shift()!);
    // No speculative job takes the slot of required work or an independent reviewer.
    let lookahead = 0;
    if (mode === "prefetch") {
      for (let i = 0; i < Math.min(spare, queue.length); i++) {
        // B's planned base includes A, but only B is under review. A batch
        // approval for A+B against the original base would be a different target.
        const ahead = [first, ...queue.slice(0, i)];
        if (!combinable([...ahead, queue[i]], false)) break;
        lookahead++;
      }
    }
    let primary = input.layout;
    if (trials.length === 0 && input.firstLayouts !== undefined) {
      if (!Array.isArray(input.firstLayouts?.[lookahead])) throw new TypeError("missing initial assignment");
      primary = input.firstLayouts[lookahead];
    }
    const wave = [exercise(accepted, batch, false, primary)];
    for (let i = 0; i < lookahead; i++) {
      wave.push(exercise([...accepted, first, ...queue.slice(0, i)], [queue[i]], true, input.speculativeLayout));
    }
    trials.push(...wave);

    for (const [index, trial] of wave.entries()) {
      const current = index === 0 ? batch : [queue.shift()!];
      const removed = current.find(p => p.id === drop);
      if (!removed && trial.base === treeOf(accepted) && trial.verdict === "pass") {
        accepted.push(...current);
        for (const p of current) contents.set(fileKey(p), p.after);
        continue;
      }
      // Already-started speculative work still costs time. Do not spend a second
      // attempt on those same inputs: replan the suffix against the remaining base.
      for (const unused of wave.slice(index + (removed ? 0 : 1))) {
        unused.discarded = true;
        if (unused.verdict === "pass") {
          unused.verdict = "pending";
          unused.reason = "target-changed";
        }
        unused.resume = "replan";
      }
      if (removed) {
        queue.unshift(...current.filter(p => p !== removed));
      } else if (current.length > 1 && trial.verdict === "fail") {
        // Diagnosis only. Neither isolated success authorizes the failed combination.
        for (const p of current) trials.push({ ...exercise(accepted, [p], false), discarded: true });
      }
      break;
    }
  }
  return { simulated: true, mode, submitted: ids(prs.slice(prefixCount)), trials, deferred,
    accepted: ids(accepted.slice(prefixCount)) };
}

if (import.meta.main) {
  const input = JSON.parse(readFileSync(0, "utf8").trimStart());
  console.log(JSON.stringify(Array.isArray(input) ? input.map(replay) : replay(input)));
}
