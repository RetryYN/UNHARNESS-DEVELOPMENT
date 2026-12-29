// Offline checks of the fictional inputs. The browser trial itself needs replay.sh.
import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {existsSync, readdirSync, readFileSync} from "node:fs";
import test from "node:test";
import {answer, origin} from "./routes.mjs";

const read = name => readFileSync(new URL(name, import.meta.url), "utf8").replaceAll("\r\n", "\n");
const expected = JSON.parse(read("results.json"));

test("inputs.txt pins every sample file, so both runs compare the same screens", () => {
  const rows = read("inputs.txt").trim().split("\n").map(line => line.split("  "));
  assert.deepEqual(rows.map(r => r[1]).sort(),
    ["preview.jsx", ...readdirSync(new URL("sample", import.meta.url)).map(name => "sample/" + name)].sort());
  for (const [digest, name] of rows)
    assert.equal(createHash("sha256").update(read(name)).digest("hex"), digest, name + ": 変更時は inputs.txt を更新する");
});

test("only the fictional inputs are served", () => {
  const data = {daily: []};
  assert.deepEqual(answer(origin + "/app/data.json", {data}), {json: data});
  for (const path of ["/app/index.html", "/preview/index.html", "/card.html", "/card.css", "/card.js"])
    assert.ok(existsSync(new URL(answer(origin + path).path, import.meta.url)), path);
  assert.equal(answer(origin + "/preview/bundle.css").path, "dist/preview.css");
  for (const url of ["https://example.org/app/data.json", "http://fixture.invalid/app/data.json"])
    assert.equal(answer(url).blocked, "external");
  for (const path of ["/", "/card.jsx", "/media/other.mp4", "/app/../../secret", "/app/%2e%2e/results.json"])
    assert.equal(answer(origin + path).blocked, "unexpected", path);
});

test("offline mode blocks both videos and keeps the poster", () => {
  for (const kind of ["wide", "tall"]) {
    const get = type => answer(`${origin}/media/test_${kind}.${type}`, {offline: true});
    assert.deepEqual([get("webm").blocked, get("mp4").blocked], ["offline", "offline"]);
    assert.equal(get("webp").path, `media/test_${kind}.webp`);
  }
});

test("the expected static inventory matches the sample", () => {
  const source = readdirSync(new URL("sample", import.meta.url)).filter(f => f.endsWith(".jsx") && f !== "ui.jsx")
    .map(f => read("sample/" + f)).join("\n");
  const count = name => [...source.matchAll(new RegExp(`<${name}[ >]`, "g"))].length;
  for (const [name, n] of Object.entries(expected.scan.counts)) assert.equal(count(name), n, name);
  assert.equal([...source.matchAll(/<Badge variant=\{/g)].length, expected.scan.unresolvedBadgeVariants);
});

test("the sample really has the low contrast that the trial must report, and the preview does not", () => {
  const css = read("sample/style.css");
  const vars = text => Object.fromEntries([...text.matchAll(/--([\w-]+): hsl\((\d+) (\d+)% (\d+)%\)/g)]
    .map(([, name, ...hsl]) => [name, hsl.map(Number)]));
  const light = vars(css.split(':root[data-theme="dark"]')[0]);
  const dark = {...light, ...vars(css.split(':root[data-theme="dark"]')[1])};
  function luminance([h, s, l]) {
    const a = s / 100 * Math.min(l, 100 - l) / 100;
    const channel = n => {
      const k = (n + h / 30) % 12, v = l / 100 - a * Math.max(-1, Math.min(k - 3, 9 - k, 1));
      return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4;
    };
    return .2126 * channel(0) + .7152 * channel(8) + .0722 * channel(4);
  }
  const contrast = (a, b) => {
    const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p);
    return (x + .05) / (y + .05);
  };
  const low = theme => [["outside", "bg"], ["warn", "warn-bg"], ["good", "good-bg"], ["fg", "bg"], ["fg", "line"], ["muted", "bg"]]
    .filter(([a, b]) => contrast(theme[a], theme[b]) < 4.5).map(([a]) => a);
  assert.deepEqual(low(light), ["outside", "warn", "good"]);
  assert.deepEqual(low(dark), ["outside"]);
  const fix = vars(read("browser.mjs").match(/:root\[data-theme=light\] \{[^}]+\}/)[0]);
  assert.deepEqual(low({...light, ...fix}), ["outside"]);
});
