// Plan B: the same record and detail screens as C, arranged by owner. Read-only.
import {laneName} from "./classify.mjs";
import {cli, escape, parts} from "./view.mjs";

const GROUPS = [["判断の依頼", ["human"]], ["進行中", ["running", "recovering", "waiting"]],
  ["予定", ["unstarted"]], ["完了", ["returned"]], ["観測不能", ["unobserved"]]];

export function render(record, options) {
  const {works, badge, list, delay, goal, page} = parts(record, options);
  const row = w => `<a id="w-${escape(w.id)}" href="#d-${escape(w.id)}">${escape(w.title)}</a>
<p>${badge(w)}　${laneName(w.lane)}${w.lane === "main" ? `　${delay(w)}` : ""}</p>` +
    (w.state === "human" ? `<p>${escape(w.facts.question.text)}</p>` : "");
  const section = owner => {
    const own = works.filter(w => w.owner === owner);
    const unsure = own.some(w => w.state === "unobserved");
    const groups = GROUPS.map(([title, states]) => {
      const items = own.filter(w => states.includes(w.state));
      // An owner with unobserved work cannot be said to have nothing in the other groups.
      if (!items.length) return title === "観測不能" ? ""
        : `<p class="dim">${title}: ${unsure ? "観測できた範囲ではなし" : "なし"}</p>`;
      return `<h3>${title}</h3>${list(items.map(row), "")}`;
    }).join("");
    return `<section class="card"><h2>${escape(owner ?? "未割当")}</h2>${groups}</section>`;
  };
  // Owners waiting for a person's decision come first; otherwise the record order is kept.
  const asking = owner => works.some(w => w.owner === owner && w.state === "human") ? 0 : 1;
  const owners = works && [...new Set(works.map(w => w.owner))].sort((a, b) => asking(a) - asking(b));
  return page("試作B 担当別", `<h1>担当別の仕事</h1>
${goal}
${owners ? owners.map(section).join("") : "<p>仕事の記録は未取得です。</p>"}`);
}
cli(import.meta.url, render);
