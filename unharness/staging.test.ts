import { deepStrictEqual } from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { test } from "node:test";
import { checkMembership } from "./membership.ts";

test("#5 → AT-04: declarations emitted by the offline converter work without an identity fallback", () => {
  // Use the same synthetic export as the Python suite. No installed Pack or live Git repository.
  const declarations = execFileSync(process.platform === "win32" ? "python" : "python3", ["-B", "-c", `
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import identity_plan
import stage_identity
from test_identity_plan import ManifestPreview

fixture = ManifestPreview()
try:
    fixture.setUp()
    with TemporaryDirectory() as tmp:
        dest = Path(tmp).resolve() / "stage"
        stage_identity.stage(fixture.root, dest, identity_plan.plan(fixture.root))
        print(json.dumps({key: json.loads((dest / f"unharness.{key}.json").read_bytes())
                          for key in ("project", "product")}))
finally:
    fixture.doCleanups()
`], { cwd: new URL("../tools/", import.meta.url), encoding: "utf8" });
  const repository = "example-owner/UNHARNESS";
  const { project, product } = JSON.parse(declarations);
  deepStrictEqual(checkMembership(repository, [{ repository, project, product }]), { ok: true });
  deepStrictEqual(checkMembership(repository, [{ repository, project }]),
    { ok: false, repository, reason: "missing-product" });
});
