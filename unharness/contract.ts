/** F-006. One changed consumer pin, using independently acquired provider evidence. */
import { createHash } from "node:crypto";
import { matchesCurrent, type ReviewTarget } from "./review.ts";

export type ContractUpdate = Readonly<{
  current: ReviewTarget;
  revision: string;
  // The trusted caller extracts the pin and its source from the proposed tree.
  consumer: string;
  consumerTree: string;
  pin: ReviewTarget["contracts"][number];
  main: string; // Fresh provider main SHA, also pinned as its review base.
}>;

export type ContractHistory = Readonly<{
  owner: string;
  path: string;
  ref: string;
  tip: string;
  // Exact path in this commit. Null means confirmed absence. An incomplete
  // history (including a shallow boundary) must never be reported as a root.
  read(sha: string): {
    sha: string;
    parents: readonly string[];
    file: { size: number; bytes: Uint8Array } | null;
  } | undefined;
}>;

function sameRepo(a: string, b: string) {
  return typeof a === "string" && typeof b === "string" && a.toLowerCase() === b.toLowerCase();
}

/** Check the reference update only. Never issue approval or perform a merge. */
export function checkContractUpdate(update: ContractUpdate, history?: ContractHistory) {
  const { current, revision, consumer, consumerTree, main } = update;
  const pin = { owner: update.pin?.owner, path: update.pin?.path, digest: update.pin?.digest };
  const scope = { consumer, consumerTree, operation: "merge", revision, main, pin } as const;
  const hold = (reason: string, resume: string) =>
    ({ ...scope, decision: "hold", severity: "High", reason, resume } as const);
  const unavailable = () => hold("history-unavailable", "refresh-history");

  if (!matchesCurrent(revision, current)) return hold("target-changed", "refresh-target");
  const provider = current.repositories.find(r => sameRepo(r.name, pin.owner));
  if (!provider || provider.base !== main || sameRepo(consumer, pin.owner) ||
      !current.repositories.some(r => sameRepo(r.name, consumer) && r.mergeTree === consumerTree) ||
      !current.contracts.some(c => sameRepo(c.owner, pin.owner) &&
        c.path === pin.path && c.digest === pin.digest))
    return hold("unverified-target", "refresh-target");
  if (!history) return unavailable();
  if (!sameRepo(history.owner, pin.owner) || history.path !== pin.path ||
      history.ref !== "refs/heads/main" || history.tip !== main)
    return hold("history-mismatch", "refresh-history");

  // Follow only parent zero, even if another parent has the requested bytes.
  const seen = new Set<string>();
  let sha = main;
  for (;;) {
    if (seen.has(sha)) return unavailable();
    seen.add(sha);
    let entry;
    try {
      entry = history.read(sha);
    } catch {
      return unavailable();
    }
    if (entry?.sha !== sha || !Array.isArray(entry.parents)) return unavailable();
    const { file, parents } = entry;
    if (file !== null) {
      if (!(file?.bytes instanceof Uint8Array) || file.size !== file.bytes.byteLength)
        return hold("read-interrupted", "read-complete-file");
      if (createHash("sha256").update(file.bytes).digest("hex") === pin.digest) {
        const latest = sha === main;
        return { ...scope, decision: "continue", severity: latest ? null : "Medium",
          reason: latest ? "current" : "historical", matchedCommit: sha, byteLength: file.size } as const;
      }
    }
    if (!parents.length) return hold("not-merged", "verify-first-parent-match");
    sha = parents[0];
    if (typeof sha !== "string" || sha.length !== main.length ||
        !/^[a-f0-9]+$/.test(sha) || /^0+$/.test(sha)) return unavailable();
  }
}
