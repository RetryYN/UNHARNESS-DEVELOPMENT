/** Fictional screens and intercepted requests only. replay.sh prepares the working directory. */
import fs from "node:fs";
import assert from "node:assert/strict";
import {chromium} from "playwright-core";
import axe from "axe-core";
import {PNG} from "pngjs";
import pixelmatch from "pixelmatch";
import {answer, origin} from "./routes.mjs";

const executablePath = process.env.BROWSER_PATH;
assert.ok(executablePath, "BROWSER_PATH is required");
const registry = JSON.parse(fs.readFileSync("registry.json", "utf8"));
const {conditions} = JSON.parse(fs.readFileSync("results.json", "utf8"));
const css = fs.readFileSync("light.css", "utf8");
const data = {daily: [{date: "2026-12-22"}]};
const result = {calendar: [], preview: [], media: [], errors: []};
const observations = [], originals = new Map();
let offline = false;

const browser = await chromium.launch({executablePath});
const context = await browser.newContext({locale: "ja-JP", timezoneId: "Asia/Tokyo", serviceWorkers: "block"});
const page = await context.newPage();
await context.route("**/*", route => {
  const reply = answer(route.request().url(), {data, offline});
  if (!reply.blocked) return route.fulfill(reply);
  if (reply.blocked === "unexpected") result.errors.push("unexpected request");
  return route.abort();
});
page.on("pageerror", e => result.errors.push(e.name));
page.setDefaultTimeout(5000);
await page.clock.setFixedTime(new Date("2026-12-24T02:00:00Z"));

function record(product, screen, theme, component, state, action, ok) {
  observations.push({product, screen, theme, component, state, action, ok, eventId: String(observations.length + 1)});
}
const settle = () => page.evaluate(async () => {
  await document.fonts.ready;
  await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
});
const shot = async () => {
  await settle();
  return page.screenshot({animations: "disabled", caret: "hide"});
};
function pixels(a, b) {
  const x = PNG.sync.read(a), y = PNG.sync.read(b);
  assert.deepEqual([x.width, x.height], [y.width, y.height]);
  return pixelmatch(x.data, y.data, null, x.width, x.height, {threshold: 0, includeAA: true});
}
async function audit() {
  await page.addScriptTag({content: axe.source});
  return page.evaluate(async () => {
    const r = await window.axe.run(document, {runOnly: {type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]}});
    return {violations: r.violations.map(v => [v.id, v.nodes.length]), incomplete: r.incomplete.map(v => v.id)};
  });
}
const overflow = () => page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
const focused = locator => locator.evaluate(el => el === document.activeElement);
async function enter(url, width, theme, reducedMotion = "reduce") {
  await page.setViewportSize({width, height: 840});
  await page.emulateMedia({colorScheme: theme, reducedMotion});
  await page.goto(origin + url);
  await page.evaluate(t => { document.documentElement.dataset.theme = t; }, theme);
  await settle();
}

async function calendar(width, theme) {
  await enter("/app/index.html#calendar-2026-12", width, theme);
  const next = page.getByRole("button", {name: "次の月"}), prev = page.getByRole("button", {name: "前の月"});
  await next.waitFor();
  const badges = [];
  for (const label of ["確認待ち", "予約済み", "custom"])
    badges.push(await page.getByText(label, {exact: true}).last().evaluate(el => getComputedStyle(el).backgroundColor));
  assert.equal(new Set(badges).size, 3);
  const normal = await shot();
  // Tab to the control and activate it with the keyboard.
  await prev.focus();
  await page.keyboard.press("Tab");
  assert.ok(await next.evaluate(el => el === document.activeElement && el.matches(":focus-visible")));
  const base = await shot();
  const edit = await page.addStyleTag({content: css});
  const changed = await shot();
  await edit.evaluate(el => el.remove());
  const restored = await shot();
  const row = {width, theme, focus: pixels(normal, base), changed: pixels(base, changed),
    restored: pixels(base, restored), overflow: await overflow()};
  assert.equal(row.restored, 0);
  assert.ok(row.focus > 0);
  assert.equal(row.changed > 0, theme === "light");

  await page.keyboard.press("Enter");
  await page.getByRole("heading", {name: "2027 年 1 月", exact: true}).waitFor();
  row.keptFocus = await focused(next);
  row.focusTarget = await page.evaluate(() => document.activeElement.tagName);
  // Recovery trial. Preserve another operator's deliberate movement.
  if (row.focusTarget === "BODY") await next.focus();
  row.recovered = await focused(next);
  await page.keyboard.press("Shift+Tab");
  assert.ok(await focused(prev));
  await page.keyboard.press("Enter");
  await page.getByRole("heading", {name: "2026 年 12 月", exact: true}).waitFor();
  row.audit = await audit();
  // Trial colors only. The sample keeps its known low-contrast text.
  const fix = await page.addStyleTag({content:
    `:root[data-theme=light] { --warn: hsl(36 90% 22%); --good: hsl(150 60% 20%); } .outside { color: var(--muted); }`});
  row.trialContrast = await audit();
  await fix.evaluate(el => el.remove());
  row.restoredContrast = await audit();
  result.calendar.push(row);
  record("sample", "calendar", theme, "Button", "month", width + "-keyboard", true);
  record("sample", "calendar", theme, "Button", "focus", width + "-retain", row.keptFocus);
}

async function preview(width, theme) {
  await enter("/preview/index.html", width, theme);
  const menu = page.getByRole("combobox");
  const session = ["回答待ち", "照合中", "停止確認中", "完了・不合格", "完了・合格"];
  const revision = ["基準版", "対象版", "版違い", "競合"];
  const scope = ["対象", "変更内容", "許可不足", "取消", "確定", "再照合"];
  const expected = [session, revision, session, revision, ["自動", "手動", "観測期限切れ", "候補なし"], null, scope, scope];
  const row = {width, theme, checks: 0, maxOverflow: 0}, traces = {};
  const seen = async (id, component, state, action) => {
    row.maxOverflow = Math.max(row.maxOverflow, await overflow());
    record("uncode", id, theme, component, state, `${width}-${action}`, true);
    row.checks++;
  };
  for (const [i, states] of expected.entries()) {
    const id = "SC-00" + (i + 1), component = registry[id];
    await menu.selectOption(id);
    const card = page.locator(`[data-component="${component}"]`);
    await card.waitFor();
    if (states) {
      if (i === 0 || i === 2) assert.equal(await card.getAttribute("data-run"), "sample-run");
      const status = page.getByRole("status");
      traces[id] = [];
      for (const state of states) {
        assert.equal(await status.innerText(), state);
        traces[id].push(state);
        await seen(id, component, state, "表示");
        await page.getByRole("button", {name: "次の状態"}).press("Enter");
      }
      assert.equal(await status.innerText(), states[0]);
      continue;
    }
    const a = page.getByRole("tab", {name: "契約 A"}), b = page.getByRole("tab", {name: "契約 B"});
    const meter = page.locator("meter"), missing = page.getByText(/未取得/);
    assert.equal(await meter.getAttribute("value"), "28");
    await a.focus();
    await page.keyboard.press("ArrowRight");
    await missing.waitFor();
    // Unknown usage must never look like zero.
    assert.equal(await meter.count(), 0);
    assert.ok(await focused(b));
    await seen(id, component, "unknown", "契約 B");
    row.missing = await audit();
    await page.keyboard.press("ArrowRight");
    await meter.waitFor();
    assert.equal(await meter.getAttribute("value"), "0");
    await seen(id, component, "zero", "契約 C");
    await page.keyboard.press("ArrowLeft");
    await missing.waitFor();
    assert.equal(await meter.count(), 0);
    await page.keyboard.press("ArrowLeft");
    await meter.waitFor();
    assert.equal(await meter.getAttribute("value"), "28");
    assert.ok(await focused(a));
    await seen(id, component, "estimated", "契約 A");
    row.known = await audit();
  }
  assert.deepEqual(traces["SC-001"], traces["SC-003"]);
  // Dropping one example, or repeating one at the same length, is detected.
  const examples = traces["SC-003"].slice(1);
  assert.deepEqual(traces["SC-001"].filter(x => !examples.includes(x)), ["回答待ち"]);
  assert.notDeepEqual([examples[0], ...examples], traces["SC-001"]);
  result.preview.push(row);
}

async function media(width, mode, baseline = false) {
  offline = mode === "offline";
  await enter("/card.html", width, "light", mode === "reduce" ? "reduce" : "no-preference");
  const video = page.locator("video"), input = page.getByLabel("題名");
  const kind = width < 900 ? "tall" : "wide";
  assert.ok((await video.getAttribute("poster")).includes(kind));
  if (mode === "play") {
    await page.waitForFunction(() => document.querySelector("video").currentTime > 0);
    assert.equal(await video.evaluate(el => el.videoWidth), width < 900 ? 180 : 320);
  } else if (offline) {
    await page.waitForFunction(() => document.querySelector("video").networkState === 3);
  } else assert.equal(await video.locator("source").count(), 0);
  const poster = await video.evaluate(el => new Promise(done => {
    const image = new Image();
    image.onload = () => done(image.naturalWidth);
    image.onerror = () => done(0);
    image.src = el.poster;
  }));
  if (mode === "reduce") {
    const current = await shot();
    if (baseline) { originals.set(width, current); return; }
    // Negative control: the calendar theme never reaches this page.
    assert.equal(await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue("--ring")), "");
    assert.equal(pixels(originals.get(width), current), 0);
  }
  await input.fill("別画面からの確認");
  await input.focus();
  await video.evaluate(el => el.remove());
  assert.equal(await input.inputValue(), "別画面からの確認");
  assert.ok(await focused(input));
  assert.ok(await page.getByRole("status").isVisible());
  result.media.push({mode, width, kind, poster});
}

try {
  for (const width of [1280, 390]) await media(width, "reduce", true);
  for (const [width, theme] of conditions) {
    await calendar(width, theme);
    await preview(width, theme);
  }
  for (const width of [1280, 390]) for (const mode of ["play", "reduce", "offline"]) await media(width, mode);
  assert.deepEqual(result.errors, []);
  // Separate boundary input. The sample is known to crash on it.
  data.daily = [];
  const crash = page.waitForEvent("pageerror", {timeout: 3000}).catch(() => null);
  await enter("/app/index.html#calendar-2026-12", 1280, "light");
  await crash;
  result.noDailyData = {main: await page.locator("main").count(), errors: result.errors.splice(0)};
  fs.writeFileSync("observations.json", JSON.stringify(observations, null, 2));
  fs.writeFileSync("browser.json", JSON.stringify(result, null, 2));
  console.log("browser trial recorded");
} finally { await browser.close(); }
