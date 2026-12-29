/** The caller supplies the actual repository identity separately from the parsed JSON. */
export type RepositoryInput = {
  readonly repository: string;
  readonly project?: unknown;
  readonly product?: unknown;
};

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function identity(value: unknown): value is string {
  return typeof value === "string" && /^[a-z0-9]+(?:-[a-z0-9]+)*\/(?!\.{1,2}$)[a-z0-9_.-]+$/i.test(value);
}

function stop(repository: string, reason: string) {
  return { ok: false, repository, reason } as const;
}

/** F-004. Supply every intended repository, including rows whose reads failed.
 * A successful check covers membership only. Contract revisions require F-006.
 */
export function checkMembership(home: string, repositories: readonly RepositoryInput[]) {
  if (!identity(home) || !Array.isArray(repositories)) return stop(home, "invalid-input");
  const actual = new Set<string>();
  const seen = new Set<string>();
  for (const row of repositories) {
    if (!identity(row?.repository)) return stop(home, "invalid-repository");
    const key = row.repository.toLowerCase();
    if (seen.has(key)) return stop(row.repository, "duplicate-repository");
    seen.add(key);
    actual.add(row.repository);
  }
  if (!actual.has(home)) return stop(home, "missing-home");

  const representative = repositories.find(row => row.repository === home)?.product;
  if (!record(representative)) return stop(home, "missing-product");
  for (const { repository, project, product } of repositories) {
    if (!record(project)) return stop(repository, "missing-project");
    if (project.schema_version !== "unharness.project/v1" || project.repository_identity !== repository)
      return stop(repository, "project-mismatch");
    if (!record(product)) return stop(repository, "missing-product");
    if (product.schema_version !== "unharness.product/v1" ||
        typeof product.product_name !== "string" || !product.product_name.trim() ||
        !Array.isArray(product.members) || !record(product.contracts) || !record(product.pins))
      return stop(repository, "invalid-product");
    if (product.home !== home) return stop(repository, "home-mismatch");
    if (product.product_name !== representative.product_name) return stop(repository, "product-mismatch");

    const listed = new Set<string>();
    for (const member of product.members) {
      if (!identity(member)) return stop(repository, "invalid-member");
      if (!actual.has(member)) return stop(member, "unverified-member");
      if (listed.has(member)) return stop(member, "duplicate-member");
      listed.add(member);
    }
    // Only the representative owns the full list. Each participant points back via home.
    if (repository === home) {
      for (const id of actual) if (!listed.has(id)) return stop(id, "not-listed");
    }
  }
  return { ok: true } as const;
}
