import { deepStrictEqual as equal } from "node:assert/strict";
import { test } from "node:test";
import { checkMembership } from "./membership.ts";

const home = "example-owner/UNHARNESS";
const peer = "example/client";
function row(repository: string, members = [repository]) {
  return {
    repository,
    project: { schema_version: "unharness.project/v1", repository_identity: repository },
    product: { schema_version: "unharness.product/v1", product_name: "UNHARNESS",
      home, members, contracts: {}, pins: {} },
  };
}

const single = row(home);
const root = row(home, [home, peer]);
const client = row(peer);

test("AT-04: the single-repository #5 proposal requires both declarations", () => {
  equal(checkMembership(home, [single]), { ok: true });
  equal(checkMembership(home, []), { ok: false, repository: home, reason: "missing-home" });
  equal(checkMembership(home, [{ repository: home, product: single.product }]),
    { ok: false, repository: home, reason: "missing-project" });
  equal(checkMembership(home, [{ repository: home, project: single.project }]),
    { ok: false, repository: home, reason: "missing-product" });
});

test("AT-04: both directions are required, independently of input order", () => {
  equal(checkMembership(home, [root, client]), { ok: true });
  equal(checkMembership(home, [client, root]), { ok: true });
  equal(checkMembership(home, [root]), { ok: false, repository: peer, reason: "unverified-member" });
  equal(checkMembership(home, [single, client]), { ok: false, repository: peer, reason: "not-listed" });
  equal(checkMembership(home, [root, { ...client, product: null }]),
    { ok: false, repository: peer, reason: "missing-product" });
  equal(checkMembership(home, [root, { ...client, product: { ...client.product, home: peer } }]),
    { ok: false, repository: peer, reason: "home-mismatch" });
});

test("AT-04: declarations cannot substitute for an independently verified repository", () => {
  equal(checkMembership(home, [root, { ...client, project: single.project }]),
    { ok: false, repository: peer, reason: "project-mismatch" });
  equal(checkMembership(home, [root, { ...client, product: { ...client.product, product_name: "Other" } }]),
    { ok: false, repository: peer, reason: "product-mismatch" });
  equal(checkMembership(home, [root, client, row(peer.toUpperCase())]).ok, false);
  equal(checkMembership(home, [row(home, [home, peer, peer]), client]).ok, false);
  equal(checkMembership(home, [row(home, [peer]), client]).ok, false);
  equal(checkMembership(home, [row(home, [home, "example/server"]), client]).ok, false);
});

test("AT-04: unknown schemas, malformed declarations and invalid IDs stop the check", () => {
  equal(checkMembership(home, [{ ...single, project: { ...single.project, schema_version: "future" } }]).ok, false);
  for (const patch of [{ schema_version: "future" }, { members: home }, { members: [null] },
    { product_name: " " }, { contracts: null }, { pins: [] }]) {
    equal(checkMembership(home, [{ ...single, product: { ...single.product, ...patch } }]).ok, false);
  }
  equal(checkMembership(home, [row(home, [home, "bad"]), row("bad")]).ok, false);
});
