// Read the supplied source tree as text only. Never load its configuration or execute it.
const fs = require("node:fs");
const path = require("node:path");
const ts = require("typescript");
if (ts.version !== "5.9.3" || !process.argv[2]) throw Error("Use TypeScript 5.9.3 and pass the src directory");
const root = path.resolve(process.argv[2]);
if (fs.lstatSync(root).isSymbolicLink()) throw Error("Expected an exported src directory");
const files = new Set();
function visit(rel) {
  for (const ent of fs.readdirSync(path.join(root, rel), {withFileTypes:true})) {
    const p = path.posix.join(rel, ent.name);
    if (ent.isSymbolicLink()) throw Error("Link: " + p);
    if (ent.isDirectory()) visit(p);
    else if (ent.isFile() && /\.ts$/.test(p)) files.add(p);
  }
}
visit("");
if (!files.has("cli.ts")) throw Error("No cli.ts entry");
const graph = nodes => new Map([...nodes].map(n => [n, new Set()]));
const runtime = graph(files), types = graph(files), lazy = graph(files);
const unresolved = new Set();
let computedCalls = 0;
for (const file of files) {
  const ast = ts.createSourceFile(file, fs.readFileSync(path.join(root, file), "utf8"), ts.ScriptTarget.Latest);
  if (ast.parseDiagnostics.length) throw Error("Parse error: " + file);
  function edge(arg, target) {
    if (!arg || !ts.isStringLiteralLike(arg)) { computedCalls++; return; }
    if (!/^\.\.?\//.test(arg.text)) return;
    const rel = path.posix.join(path.posix.dirname(file), arg.text);
    const name = [rel, rel+".ts", rel+"/index.ts"].find(n => files.has(n));
    if (!name) unresolved.add(file + " -> " + arg.text);
    else target.get(file).add(name);
  }
  function walk(n) {
    if (ts.isImportDeclaration(n)) edge(n.moduleSpecifier, n.importClause?.isTypeOnly ? types : runtime);
    else if (ts.isExportDeclaration(n) && n.moduleSpecifier) edge(n.moduleSpecifier, n.isTypeOnly ? types : runtime);
    else if (ts.isImportTypeNode(n) && ts.isLiteralTypeNode(n.argument)) edge(n.argument.literal, types);
    else if (ts.isImportEqualsDeclaration(n) && ts.isExternalModuleReference(n.moduleReference))
      edge(n.moduleReference.expression, n.isTypeOnly ? types : runtime);
    else if (ts.isCallExpression(n) && (n.expression.kind === ts.SyntaxKind.ImportKeyword ||
            (ts.isIdentifier(n.expression) && n.expression.text === "require"))) edge(n.arguments[0], lazy);
    ts.forEachChild(n, walk);
  }
  walk(ast);
}
// A pair with both a static runtime import and type import counts only once.
for (const f of files) for (const to of runtime.get(f)) types.get(f).delete(to);
const union = (a,b) => new Map([...a].map(([f, adj]) => [f,new Set([...adj,...b.get(f)])]));
function reachable(g, f) {
  const seen = new Set([f]);
  for (const u of seen) for (const v of g.get(u)) seen.add(v);
  return seen.size - 1;
}
function components(g) {
  const idx = new Map(), low = new Map(), stack = [], active = new Set(), groups = [];
  function step(v) {
    low.set(v, idx.size); idx.set(v, idx.size); active.add(v); stack.push(v);
    for (const u of g.get(v)) {
      if (!idx.has(u)) { step(u); low.set(v, Math.min(low.get(v),low.get(u))); }
      else if (active.has(u)) low.set(v, Math.min(low.get(v),idx.get(u)));
    }
    if (low.get(v) !== idx.get(v)) return;
    const group = [];
    do { const u = stack.pop(); active.delete(u); group.push(u); } while (group.at(-1) !== v);
    if (group.length > 1 || g.get(v).has(v)) groups.push(group.sort());
  }
  for (const v of g.keys()) if (!idx.has(v)) step(v);
  return groups.sort((a,b)=>b.length-a.length);
}
const unit = file => file.split("/")[0]; // top-level files stay separate
const count = g => [...g.values()].reduce((sum,adj) => sum + adj.size, 0);
function summary(g) {
  const byUnit = graph(new Set([...files].map(unit))), fanIn = graph(files), pairs = new Map();
  for (const [f, adj] of g) for (const to of adj) {
    fanIn.get(to).add(f);
    if (unit(f) === unit(to)) continue;
    byUnit.get(unit(f)).add(unit(to));
    const pair = unit(f)+" -> "+unit(to);
    pairs.set(pair, (pairs.get(pair) ?? 0)+1);
  }
  const rank = entries => [...entries].sort((a,b)=>b[1]-a[1] || (a[0]<b[0]?-1:1)).slice(0,8);
  return {edges:count(g), direct:g.get("cli.ts").size, reachable:reachable(g,"cli.ts"),
    fileCycles:components(g), units:byUnit.size, unitEdges:count(byUnit), unitCycles:components(byUnit),
    mostImported:rank([...fanIn].map(([f,a])=>[f,a.size])), crossings:rank(pairs)};
}
function defer(units) {
  const graphCopy = new Map(runtime);
  const direct = runtime.get("cli.ts");
  const kept = new Set([...direct].filter(f => !units.includes(unit(f))));
  graphCopy.set("cli.ts", kept);
  return {units, removedDirect:direct.size-kept.size, reachable:reachable(graphCopy, "cli.ts")};
}
const scenarios = [["doctor"], ["lint"], ["doctor", "lint"]].map(defer);
console.log(JSON.stringify({scenarios, compiler:ts.version, files:files.size, static:summary(runtime), typeOnlyExtra:count(types),
  withTypes:summary(union(runtime,types)), lazyPairs:count(lazy), computedCalls, unresolved:[...unresolved].sort()}, null, 2));
if (unresolved.size) process.exitCode = 1;
