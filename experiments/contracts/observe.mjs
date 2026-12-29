/** AT-06 rehearsal. Synthetic local Git only. Emit observations without grading them. */
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { checkContractUpdate } from "../../unharness/contract.ts";
import { reviewRevision } from "../../unharness/review.ts";

const owner = "test/provider", consumer = "test/consumer", path = "spec.json";
const ref = "refs/heads/main";
const hash = bytes => createHash("sha256").update(bytes).digest("hex");
const emit = record => console.log(JSON.stringify(record));

function repository(root, name) {
  const cwd = join(root, name);
  mkdirSync(cwd);
  const env = {
    PATH: process.env.PATH, SystemRoot: process.env.SystemRoot, HOME: root, TMPDIR: root,
    GIT_CONFIG_NOSYSTEM: "1", GIT_CONFIG_GLOBAL: join(root, "empty-config"),
    GIT_ALLOW_PROTOCOL: "", GIT_TERMINAL_PROMPT: "0", GIT_CEILING_DIRECTORIES: root,
    GIT_AUTHOR_NAME: "Fixture", GIT_AUTHOR_EMAIL: "",
    GIT_COMMITTER_NAME: "Fixture", GIT_COMMITTER_EMAIL: "",
    GIT_AUTHOR_DATE: "2001-02-03T04:05:06Z", GIT_COMMITTER_DATE: "2001-02-03T04:05:06Z",
  };
  const raw = (args, input) => execFileSync("git", [
    "-c", "core.hooksPath=" + join(root, "empty-hooks"), "-c", "protocol.allow=never", ...args,
  ], { cwd, env, input, maxBuffer: 4 * 1024 * 1024 });
  const git = (...args) => raw(args).toString().trim();
  git("init", "--bare", "--template=", "--initial-branch=main");
  function commit(filename, content, label, ...parents) {
    const blob = raw(["hash-object", "-w", "--stdin"], content).toString().trim();
    const tree = raw(["mktree"], "100644 blob " + blob + "\t" + filename + "\n").toString().trim();
    return git("commit-tree", tree, ...parents.flatMap(p => ["-p", p]), "-m", label);
  }
  return { raw, git, commit, tip: () => git("rev-parse", ref),
    update: (sha, branch = ref) => git("update-ref", branch, sha),
    tree: sha => git("rev-parse", sha + "^{tree}") };
}

function observe(root) {
  const p = repository(root, "provider.git"), c = repository(root, "consumer.git");
  const spec = version => Buffer.from(JSON.stringify({ filler: "x".repeat(1024 * 1024), version }));
  const a = p.commit(path, spec("A"), "A");
  const b = p.commit(path, spec("B"), "B", a);
  const side = p.commit(path, spec("C"), "C", a);
  const tip = p.commit(path, spec("B"), "Keep B at merge", b, side);
  p.update(tip);
  p.update(side, "refs/heads/side");
  p.update(p.commit(path, spec("D"), "D", tip), "refs/heads/topic");
  const base = c.commit("pin.json", "{}", "Initial");
  c.update(base);
  emit({ node: process.version, git: p.git("--version"), provider: tip, consumer: base,
    firstParent: p.git("rev-list", "--first-parent", ref).split("\n"), side });

  function target(version) {
    const main = p.tip();
    const head = c.commit("pin.json", JSON.stringify({ owner, path, digest: hash(spec(version)) }),
      "Reference " + version, base);
    const consumerTree = c.tree(head);
    const pin = JSON.parse(c.git("cat-file", "blob", consumerTree + ":pin.json"));
    const current = {
      tenantId: "test", projectId: "demo", contractId: "fixture", requestId: "check-" + version + "-" + main,
      operation: "check", inputDigest: hash(version), policyDigest: hash("policy"), packDigest: hash("pack"),
      scopeDigest: hash("scope"), allowedDiffDigest: hash("diff"), contracts: [pin], requiredChecks: ["contract"],
      repositories: [{ name: owner, base: main, head: main, mergeTree: p.tree(main) },
        { name: consumer, base, head, mergeTree: consumerTree }],
    };
    return { current, revision: reviewRevision(current), consumer, consumerTree, pin, main };
  }

  function probe(trial, update, observedTip = p.tip(), fault = "") {
    const reads = [];
    const result = checkContractUpdate(update, { owner, ref, path, tip: observedTip, read(sha) {
      if (fault === "gap" && sha === b) {
        reads.push({ sha, interrupted: true });
        return undefined;
      }
      const parents = p.git("rev-list", "--parents", "-1", sha).split(" ").slice(1);
      const size = Number(p.git("cat-file", "-s", sha + ":" + path));
      let bytes = p.raw(["cat-file", "blob", sha + ":" + path]);
      if (fault === "short") bytes = bytes.subarray(0, size - 1);
      reads.push({ sha, parents, size, received: bytes.length, digest: hash(bytes) });
      return { sha, parents, file: { size, bytes } };
    } });
    emit({ trial, observedTip, reads, result, consumerMain: c.tip() });
  }

  const before = target("B");
  probe(1, before);
  probe(2, target("A"));
  probe(3, target("C"));
  probe(4, target("D"));
  probe(5, before, tip, "short");
  probe(6, target("A"), tip, "gap");
  p.update(p.commit(path, spec("E"), "E", tip));
  const refreshed = target("B");
  probe(7, refreshed, tip);
  probe(8, { ...refreshed, revision: before.revision });
  probe(9, refreshed);
  probe(10, target("E"));
}

const root = mkdtempSync(join(tmpdir(), "unharness-at06-"));
try {
  observe(root);
} finally {
  rmSync(root, { recursive: true, force: true });
}
