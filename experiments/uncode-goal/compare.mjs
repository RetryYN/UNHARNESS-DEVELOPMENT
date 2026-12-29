// Counts, for each plan, the fewest link or disclosure activations that bring a task's answer on screen.
// It reads the generated HTML. It does not measure time, scrolling, misses or wrong actions.
import {readFileSync, writeFileSync} from "node:fs";
import {pathToFileURL} from "node:url";
import {readBoard, render as renderList} from "../../uncode/view.mjs";
import {toBoard} from "./as-board.mjs";
import {classify} from "./classify.mjs";
import {render as renderOwners} from "./owners.mjs";
import {render as renderGoal} from "./view.mjs";

export const plans = record => ({A: renderList(readBoard(toBoard(record)), {timeZone: "Asia/Tokyo"}),
  B: renderOwners(record), C: renderGoal(record)});

// The answer key comes from the record. A fact is a list of words that must appear together in one item.
export function tasks(record) {
  const work = state => record.works.find(w => classify(w, record).state === state);
  const late = record.works.find(w => w.lane === "main" && Date.parse(w.due) < Date.parse(record.now));
  const asked = work("human"), idle = work("unstarted");
  const old = record.conditions.find(c => c.accepted && c.accepted.goal_version !== record.goal.version);
  return {
    "本線で遅れている仕事と次の担当": [[late.title, /超過/], [late.title, late.next.owner]],
    "人の判断が必要な1件と影響範囲": [[asked.title, /人の判断が必要|回答待ち/], [asked.title, asked.facts.question.impact]],
    "割り当てられるのに未着手の仕事": [[idle.title, "割り当てられるのに未着手"]],
    "検収が旧い版のままの条件": [[old.text, `版${old.accepted.goal_version}の検収`]],
  };
}

const text = html => html.replace(/<[^>]*>/g, " ").replace(/&#(\d+);/g, (_, n) => String.fromCharCode(n));
function screens(html) {
  const found = new Map();
  const add = (id, source, title = "") => {
    // A closed disclosure is its own screen, one activation away.
    const links = [];
    const shown = source.replace(/<details>([\s\S]*?)<\/details>/g, (_, inner) => {
      links.push(`${id}/${links.length}`);
      add(links.at(-1), inner, title);
      return "";
    });
    links.push(...[...shown.matchAll(/href="#([^"]+)"/g)].map(m => m[1]));
    found.set(id, {links, items: shown.split(/<\/li>|<\/section>|<\/article>|(?=<h2)/).map(s => `${title} ${text(s)}`)});
  };
  const body = html.slice(html.indexOf("<body>")).replace(/<article[^>]* id="([^"]+)"[\s\S]*?<\/article>/g, (article, id) => {
    add(id, article, text(article.match(/<h[12][^>]*>([\s\S]*?)<\/h[12]>/)[1]));
    return "";
  });
  add("", body);
  return found;
}

export function measure(html, facts) {
  const all = screens(html);
  const has = (item, word) => typeof word === "string" ? item.includes(word) : word.test(item);
  const see = id => facts.reduce((mask, words, i) =>
    all.get(id).items.some(item => words.every(w => has(item, w))) ? mask | 1 << i : mask, 0);
  const count = mask => facts.filter((_, i) => mask & 1 << i).length;
  const queue = [["", see(""), 0]], visited = new Set();
  let reached = see(""), ops = null;
  for (const [id, mask, steps] of queue) {
    reached |= mask;
    if (ops === null && count(mask) === facts.length) ops = steps;
    for (const link of all.get(id).links) {
      // Any link that is not a screen of its own (a list row) leads back to the home screen.
      const to = all.has(link) ? link : "", after = mask | see(to), key = `${to} ${after}`;
      if (!visited.has(key)) queue.push([to, after, steps + 1]), visited.add(key);
    }
  }
  return {facts: facts.length, first: count(see("")), reached: count(reached), ops};
}

export function compare(record) {
  const pages = plans(record);
  return Object.entries(tasks(record)).map(([task, facts]) =>
    ({task, ...Object.fromEntries(Object.entries(pages).map(([plan, html]) => [plan, measure(html, facts)]))}));
}

export const cell = r => r.ops === null ? `答えられない（${r.reached}/${r.facts}項目）` : `${r.ops}回（最初に${r.first}/${r.facts}項目）`;

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [input, folder] = process.argv.slice(2);
  const record = JSON.parse(readFileSync(input, "utf8"));
  if (folder) for (const [plan, html] of Object.entries(plans(record))) writeFileSync(`${folder}/${plan}.html`, html);
  console.log("| 課題 | A | B | C |\n| --- | --- | --- | --- |");
  for (const r of compare(record)) console.log(`| ${r.task} | ${cell(r.A)} | ${cell(r.B)} | ${cell(r.C)} |`);
}
