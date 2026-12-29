/** Run from the scratch directory made by replay.sh. Reads the fictional screens only. */
import fs from "node:fs";
import path from "node:path";
import assert from "node:assert/strict";
import scanner from "react-scanner";
import StyleDictionary from "style-dictionary";
import stylelint from "stylelint";

const importedFrom = /(^|\/)ui\.jsx$/;
const scan = (dir, globs) => scanner.run({crawlFrom: path.resolve(dir), importedFrom, globs, processors: ["raw-report"]});
const inventory = await scan("sample", ["**/*.jsx"]);
const preview = await scan(".", ["**/preview.jsx"]);
const expected = JSON.parse(fs.readFileSync("results.json", "utf8")).scan;
const counts = Object.fromEntries(Object.entries(inventory).map(([k, v]) => [k, v.instances.length]));
assert.deepEqual(counts, expected.counts);
// An expression selects this variant, so a static scan cannot name its values.
const unresolved = inventory.Badge.instances.filter(x => x.props.variant?.startsWith("(")).length;
assert.equal(unresolved, expected.unresolvedBadgeVariants);

const registry = JSON.parse(fs.readFileSync("registry.json", "utf8"));
const diff = (want, got) => Object.keys(want).filter(id => got[id] !== want[id]);
const swapped = {...registry, "SC-003": registry["SC-002"]};
assert.equal(Object.keys(swapped).length, Object.keys(registry).length);
assert.deepEqual(diff(registry, swapped), ["SC-003"]);

// Separate token file, deliberately scoped to the light theme of the calendar.
const sd = new StyleDictionary({
  tokens: {ring: {value: "hsl(205 90% 35%)"}},
  platforms: {css: {transformGroup: "css", buildPath: "./", files: [
    {destination: "light.css", format: "css/variables", options: {selector: ":root[data-theme=light]", showFileHeader: false}},
  ]}},
});
await sd.buildAllPlatforms();
const css = fs.readFileSync("light.css", "utf8");
assert.match(css, /--ring: hsl\(205 90% 35%\)/);
const lint = async (code, rules) => (await stylelint.lint({code, config: {rules}})).results[0].warnings.length;
// Rejecting hexadecimal colors alone misses RGB literals.
assert.deepEqual(await Promise.all([css, ".warn{color:#ff0000}", ".warn{color:rgb(255 0 0)}"]
  .map(code => lint(code, {"color-no-hex": true}))), [0, 1, 0]);
const rules = {"declaration-property-value-disallowed-list": {color: ["/^#/", "/^rgba?\\(/"]}};
for (const [value, count] of [["#bb2233", 1], ["rgb(255 0 0)", 1], ["var(--warn)", 0]])
  assert.equal(await lint(`.badge { color: ${value}; }`, rules), count);

// Alias control in a separate, disposable fixture.
const scratch = fs.mkdtempSync("alias-");
try {
  fs.writeFileSync(path.join(scratch, "alias.jsx"),
    'import {Badge as Mark} from "./ui.jsx"; export const A = () => <Mark variant="warn"/>;');
  const aliased = await scan(scratch, ["**/*.jsx"]);
  assert.equal(aliased.Badge.instances[0].importInfo.local, "Mark");
} finally {
  fs.rmSync(scratch, {recursive: true});
}
const declared = new Set([...fs.readFileSync("sample/style.css", "utf8").matchAll(/(--[a-z0-9-]+):/g)].map(m => m[1]));
assert.deepEqual(["--ring", "--warn", "--unregistered"].filter(k => !declared.has(k)), ["--unregistered"]);
fs.writeFileSync("scan.json", JSON.stringify({counts, unresolvedBadgeVariants: unresolved,
  previewImports: Object.keys(preview)}, null, 2));
console.log("scan passed");
