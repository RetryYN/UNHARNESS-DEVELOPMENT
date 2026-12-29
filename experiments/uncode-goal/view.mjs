// Plan C: a read-only screen that starts from the shared goal. No script, form or request.
import {readFileSync, writeFileSync} from "node:fs";
import {resolve} from "node:path";
import {pathToFileURL} from "node:url";
import {STATES, acceptance, classify, conditionOf, instant, laneName, proofOf, versionOf} from "./classify.mjs";

export const escape = v => String(v).replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const MARK = {human: "▲", recovering: "↻", waiting: "…", unstarted: "○", running: "▶", returned: "✓", unobserved: "？"};
const STYLE = `
:root{color-scheme:light dark;--line:light-dark(#d5d9de,#3a4048);--dim:light-dark(#59616b,#a3abb5);
--act:light-dark(#0b57b0,#8bbcff);--wait:light-dark(#7a4b00,#f2c063)}
body{margin:0 auto;max-width:56rem;padding:16px;font:15px/1.6 system-ui,"Yu Gothic UI",sans-serif;overflow-wrap:anywhere}
h1{font-size:1.25rem;margin:0}h2{font-size:1.05rem;margin:20px 0 4px}p{margin:4px 0}ul,ol{margin:0;padding-left:1.2rem}
li{padding:4px 0}a{color:var(--act);display:inline-block;min-height:24px}a:focus-visible,summary:focus-visible{outline:2px solid var(--act)}
.dim{color:var(--dim)}.state{font-weight:600;color:var(--wait)}[aria-current]{font-weight:700}
.card{border:1px solid var(--line);border-radius:8px;padding:0 12px 8px;margin-top:12px}
.detail{display:none}.detail:target{display:block}main:has(.detail:target) .overview{display:none}`;

// Every plan shares these parts and the detail screens, so the plans differ only in how the home screen is arranged.
export function parts(record, {timeZone = "Asia/Tokyo"} = {}) {
  const clock = new Intl.DateTimeFormat("ja-JP", {timeZone, month: "numeric", day: "numeric",
    hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZoneName: "short"});
  const time = v => Number.isFinite(Date.parse(v)) ? escape(clock.format(new Date(v))) : "未取得";
  const conditions = record.conditions?.map(c => ({...c, ...acceptance(c, record)})) ?? null;
  const works = record.works?.map(w => ({...w, ...classify(w, record)})) ?? null;
  const badge = w => `<span class="state">${MARK[w.state]} ${STATES[w.state]}</span>`;
  const link = w => `<a href="#d-${escape(w.id)}">${escape(w.title)}</a>`;
  const list = (items, empty) => items.length ? `<ul>${items.map(i => `<li>${i}</li>`).join("")}</ul>` : `<p>${empty}</p>`;
  const lost = works?.filter(w => w.state === "unobserved").length;
  const caveat = lost ? `<p class="dim">観測不能が${lost}件あるため、ほかにないとは言えません。</p>` : "";
  const next = w => w.next ? `${escape(w.next.owner)}: ${escape(w.next.action)}` : "未記録";
  const owner = w => w.owner === null ? "未割当" : escape(w.owner ?? "未取得");

  const delay = w => {
    if (conditionOf(conditions, w.condition)?.done) return "到達条件は検収済み";
    const due = instant(w.due), over = Math.floor((instant(record.now) - due) / 60000);
    if (Number.isNaN(due)) return "予定未記録";
    if (!(over > 0)) return `予定 ${time(w.due)}`;
    return `予定を${over}分超過${w.state === "unobserved" ? "（現在の状態は観測不能）" : ""}`;
  };
  const question = q => `<h2>質問（版 ${escape(q.version ?? "未取得")}）</h2><p>${escape(q.text)}</p>
<p>影響範囲: ${escape(q.impact ?? "未取得")}</p><h2>選択肢</h2>${list((q.options ?? []).map(escape), "未取得です。")}
<p class="dim">この試作からは返信できません。</p>`;
  const result = w => {
    const c = conditionOf(conditions, w.condition);
    return c ? `<p>${escape(c.text)}　${c.done ? "検収済み" : "残件"}　${escape(c.note)}</p>` : "<p>未取得です。</p>";
  };
  const detail = w => `<article class="detail" id="d-${escape(w.id)}" tabindex="-1" aria-label="${escape(w.title)}">
<p><a href="#w-${escape(w.id)}">一覧へ戻る</a></p><h1>${escape(w.title)}</h1><p>${badge(w)}</p>
<p>理由: ${escape(w.reason)}</p><p>区分: ${laneName(w.lane)}${w.lane === "main" ? `　${delay(w)}` : ""}</p><p>担当: ${owner(w)}　次の担当: ${next(w)}</p><p>最終観測: ${time(w.observed_at)}</p>
${w.state === "human" ? question(w.facts.question) : ""}<h2>結果（到達条件）</h2>${result(w)}<h2>根拠</h2>
${list([...(w.unrecognized ?? []).map(name => `知らない項目名: ${escape(name)}`),
    ...w.evidence.map(id => `${escape(proofOf(record, id).text)}<p class="dim">${time(proofOf(record, id).observed_at)}</p>`)],
    "現在の状態を示せる根拠はありません。")}</article>`;

  const page = (name, overview) => `<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'">
<title>UNCODE ${name}</title><style>${STYLE}</style></head><body><main>
<div class="overview">${overview}</div>
${(works ?? []).map(detail).join("\n")}</main></body></html>
`;
  const goal = `<p>ゴール ${escape(record.goal?.id ?? "未取得")}　版 ${versionOf(record.goal?.version) ?? "未取得"}</p>
<p class="dim">合成データ・読取り専用　取得 ${time(record.now)}</p>`;
  return {time, conditions, works, badge, link, list, caveat, next, owner, delay, goal, page};
}

export function render(record, options) {
  const {time, conditions, works, badge, link, list, caveat, next, owner, delay, goal, page} = parts(record, options);
  // Finishing the work is not enough: a main item stays open until its condition is accepted.
  const open = works?.filter(w => w.lane === "main" && !conditionOf(conditions, w.condition)?.done);
  const asks = works?.filter(w => w.state === "human");
  const card = (title, body) => `<section class="card"><h2>${title}</h2>${body}</section>`;
  const summary = !works ? card("本線・次の担当・判断", "<p>仕事の記録は未取得です。</p>")
    : card("本線の遅れ", list(open.map(w => `${link(w)}<p>${delay(w)}　${badge(w)}</p>`), "未検収の本線の仕事は記録にありません。") + caveat) +
      card("本線の次の担当", list(open.map(w => `${link(w)}<p>${next(w)}</p>`), "記録にありません。")) +
      card("人の判断が必要", asks.length ? `<p>${link(asks[0])}</p><p>${escape(asks[0].facts.question.text)}</p>` +
        (asks.length > 1 ? `<p>ほかに${asks.length - 1}件は仕事の一覧にあります。</p>` : "")
        : "<p>観測できた範囲では、ありません。</p>" + caveat);

  const current = conditions && record.steps.findIndex(s => conditions.some(c => c.step === s.id && !c.done));
  const roadmap = record.steps.map((s, i) => {
    const own = conditions?.filter(c => c.step === s.id);
    const at = !own?.length ? "未取得" : i === current ? "現在地"
      : own.every(c => c.done) ? "完了" : "この先";
    const count = own?.length ? `　検収済み ${own.filter(c => c.done).length}/${own.length}` : "";
    return `<li${at === "現在地" ? ' aria-current="step"' : ""}>${escape(s.title)}　[${at}]${count}</li>`;
  }).join("");
  const condition = c => {
    const e = c.done && proofOf(record, c.accepted.evidence);
    return `${escape(c.text)}${c.note ? `<p class="state">${escape(c.note)}</p>` : ""}` +
      (e ? `<details><summary>検収の根拠</summary><p>${escape(e.text)}　${time(e.observed_at)}</p></details>` : "");
  };
  const conditionList = !conditions ? "<p>到達条件は未取得です。</p>"
    : `<h2>残件</h2>${list(conditions.filter(c => !c.done).map(condition), "残件はありません。")}
<h2>検収済み</h2>${list(conditions.filter(c => c.done).map(condition), "検収済みの条件はありません。")}`;

  const row = w => `<a id="w-${escape(w.id)}" href="#d-${escape(w.id)}">${escape(w.title)}</a>
<p>${badge(w)}　担当 ${owner(w)}</p>`;
  // Work with an unknown lane must stay reachable; the extra list appears only when there is some.
  const other = works?.filter(w => laneName(w.lane) === "区分不明");
  const lanes = !works ? "<h2>仕事</h2><p>未取得です。</p>" : [["main", "本線の仕事"], ["parallel", "並列の仕事"]]
    .map(([lane, title]) => `<h2>${title}</h2>${list(works.filter(w => w.lane === lane).map(row), "記録にありません。")}`).join("") +
    (other.length ? `<h2>区分不明の仕事</h2>${list(other.map(row), "")}` : "");

  return page("試作C 共通ゴール", `<h1>${escape(record.goal?.title ?? "未取得")}</h1>
${goal}
<h2>ロードマップ上の現在地</h2><ol>${roadmap}</ol>${summary}${conditionList}${lanes}`);
}

export function cli(url, draw) {
  if (!process.argv[1] || url !== pathToFileURL(process.argv[1]).href) return;
  const [input, output] = process.argv.slice(2);
  if (!input || !output || resolve(input) === resolve(output)) {
    console.error("usage: node <plan>.mjs record.json output.html");
    process.exitCode = 2;
  } else writeFileSync(output, draw(JSON.parse(readFileSync(input, "utf8"))));
}
cli(import.meta.url, render);
