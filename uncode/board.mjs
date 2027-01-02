// Read-only list and detail for UNCODE (SC-001 / SC-003). The page has no script, form or request.
// A trusted host supplies the snapshot and the caller's current scope. null means "not observed".
const RUN = {queued: ["待機中", "idle"], assigned: ["割当済み", "active"], running: ["実行中", "active"],
  waiting_reply: ["回答待ち", "wait"], stopping: ["停止要求済み・停止確認中", "wait"], reconciling: ["照合中", "wait"],
  completed: ["完了", "idle"], failed: ["実行失敗", "bad"], stopped: ["停止済み", "idle"]};
const EXPIRED = ["期限切れ・未着手", "wait"];
const VERDICT = {pass: ["合格", "good"], fail: ["不合格", "bad"], pending: ["判定保留", "wait"]};
// Nothing more comes from the worker in these states, so its connection says nothing about the row.
// Input without any of the optional fields keeps its former display.
const ENDED = ["completed", "failed", "stopped", "expired"];
const CONNECTION = {connected: ["接続中", "idle"], disconnected: ["切断", "wait"]};
const SOURCE = {official: "公式値", estimate: "推計"};
const MISSING = ["未取得", "missing"];
export const t3State = status => ["queued", "running", "completed", "failed"].includes(status) ? status : null;
const FIELDS = ["project", "environment", "session", "run", "title", "worker", "model", "state", "verdict", "connection",
  "observed_at", "question", "stop", "revision", "usage", "origin"];
// Optional. A host that omits them all gets the same page as before. null means "not observed".
const EXTRA = ["reply_to", "next", "acceptance", "comparison"];
const UNKNOWN = ["不明", "missing"];
const REPLY = {mine: ["必要", "wait"], other: ["自分以外が回答", "idle"], none: ["不要", "idle"]};

function requireValue(condition, message) {
  if (!condition) throw new Error(message);
}
function text(value, name) {
  requireValue(typeof value === "string" && value && value === value.trim(), `${name}: expected text`);
  return value;
}
function fields(value, names, name) {
  requireValue(value && typeof value === "object" && !Array.isArray(value) &&
    Object.keys(value).length === names.length && names.every(k => Object.hasOwn(value, k)),
  `${name}: expected ${names.join(", ")}`);
  return value;
}
const optional = (value, read) => value === null ? null : read(value);
function count(value, name) {
  requireValue(typeof value === "number" && Number.isFinite(value) && value >= 0, `${name}: invalid number`);
  return value;
}
function instant(value, name) {
  requireValue(typeof value === "string" && value.endsWith("Z") && Number.isFinite(Date.parse(value)),
    `${name}: UTC timestamp required`);
  return value;
}
// An unknown code stays visible as unknown. It never becomes a normal state or a pass.
const named = (table, code) => code === null ? MISSING
  : Object.hasOwn(table, code) ? table[code] : [`未対応の値（${code}）`, "missing"];

// Only a current observation that covers both versions can tell whether an acceptance still applies.
function acceptanceStatus({acceptance: a, revision: v}, observed) {
  if (a === null) return null;
  if (!a.recorded) return "none";
  if (v === null) return null;
  if (a.base === v.base && a.head === v.head) return "current";
  // An acceptance newer than the observation may belong to a version not seen yet.
  // A missing time parses to NaN, so the comparison is false and the order stays unknown.
  return Date.parse(a.at) <= Date.parse(observed) ? "changed" : null;
}
function replyStatus({question: q, state, reply_to}, viewer) {
  if (q === null) return null;
  if (!q.open) return state === "waiting_reply" ? null : "none";
  return viewer === null || reply_to === null ? null : reply_to === viewer ? "mine" : "other";
}

function readRow(raw, now, staleAfter, keyFor, extra, viewer) {
  const r = fields(raw, [...FIELDS, ...extra], "session");
  // The host's own IDs identify the work. A run ID is shown only when the host has matched it.
  for (const k of ["project", "environment", "session"]) text(r[k], k);
  const id = `${r.environment}/${r.session}`;
  text(r.title, `${id} title`);
  optional(r.run, v => text(v, `${id} run`));
  for (const k of ["worker", "model", "state", "verdict", "connection"]) optional(r[k], v => text(v, `${id} ${k}`));
  const observed = optional(r.observed_at, v => instant(v, `${id} observed_at`));
  const age = observed === null ? null : (Date.parse(now) - Date.parse(observed)) / 1000;
  requireValue(age === null || age >= 0, `${id}: observed after the snapshot`);
  optional(r.question, q => {
    requireValue(typeof q.open === "boolean", `${id} question: expected open`);
    fields(q, q.open ? ["open", "id", "version", "text"] : ["open"], `${id} question`);
    // These strings belong to the asker. Show them unchanged, as the reply side also accepts outer spaces.
    if (q.open) for (const k of ["id", "version", "text"])
      requireValue(typeof q[k] === "string" && q[k].trim(), `${id} question ${k}: expected text`);
  });
  optional(r.stop, s => {
    const names = ["reason", "resume"];
    if (Object.hasOwn(s,"confirmed")) {
      requireValue(typeof s.confirmed === "boolean", `${id}: invalid stop confirmation`);
      names.push("confirmed");
    }
    fields(s, names, `${id} stop`);
    for (const k of ["reason", "resume"]) optional(s[k], v => text(v, `${id} ${k}`));
  });
  optional(r.revision, v => {
    fields(v, ["base", "head", "files"], `${id} revision`);
    text(v.base, `${id} base`);
    text(v.head, `${id} head`);
    optional(v.files, files => {
      requireValue(Array.isArray(files), `${id} files: expected a list`);
      for (const f of files) {
        fields(f, ["path", "added", "removed"], `${id} file`);
        text(f.path, `${id} path`);
        for (const k of ["added", "removed"]) optional(f[k], n => count(n, `${id} ${k}`));
      }
    });
  });
  optional(r.usage, u => {
    fields(u, ["remaining", "unit", "period", "source", "observed_at"], `${id} usage`);
    optional(u.remaining, n => count(n, `${id} remaining`));
    for (const k of ["unit", "period"]) text(u[k], `${id} ${k}`);
    requireValue(Object.hasOwn(SOURCE, u.source), `${id} usage: unknown source`);
    instant(u.observed_at, `${id} usage observed_at`);
  });
  // The return link opens the screen that owns the session. Other schemes could run something.
  optional(r.origin, v => requireValue(/^(t3-thread|https):\/\/[^\s]+$/.test(v), `${id}: unsupported origin`));
  if (extra.includes("reply_to")) optional(r.reply_to, v => text(v, `${id} reply_to`));
  if (extra.includes("next")) optional(r.next, v => {
    requireValue(typeof v.assigned === "boolean", `${id} next: expected assigned`);
    fields(v, v.assigned ? ["assigned", "name"] : ["assigned"], `${id} next`);
    if (v.assigned) text(v.name, `${id} next name`);
  });
  if (extra.includes("acceptance")) optional(r.acceptance, v => {
    requireValue(typeof v.recorded === "boolean", `${id} acceptance: expected recorded`);
    fields(v, v.recorded ? ["recorded", "verdict", "base", "head", "at"] : ["recorded"], `${id} acceptance`);
    if (!v.recorded) return;
    optional(v.verdict, c => text(c, `${id} acceptance verdict`));
    for (const k of ["base", "head"]) text(v[k], `${id} acceptance ${k}`);
    optional(v.at, t => requireValue(Date.parse(instant(t, `${id} acceptance at`)) <= Date.parse(now),
      `${id}: accepted after the snapshot`));
  });
  // Old or missing observation says nothing about whether the run itself has stalled.
  const notes = [];
  const added = {};
  if (r.comparison != null) {
    const lost = Object.hasOwn(r.comparison, "connection");
    const keys = ["gui", "mcp", "same_revision"];
    if (lost) keys.push("connection");
    for (const key of ["target_status","reason"]) if (Object.hasOwn(r.comparison,key)) keys.push(key);
    const c = fields(r.comparison, keys, "comparison");
    if (lost) requireValue(["disconnected","unverified"].includes(c.connection), "invalid comparison connection");
    if (c.connection === "unverified") notes.push("担当の接続記録を確認できません");
    if (Object.hasOwn(c,"target_status")) {
      requireValue(["changed","unverified"].includes(c.target_status), "invalid target status");
      notes.push(c.target_status === "changed" ? "検査対象の版が変わりました。検査は旧版の記録です" :
        "現在の版を読み取れません。検査は記録時の結果です");
    }
    if (Object.hasOwn(c,"reason")) {
      const reasons = {finished:"終了値から合否を判定できません", reconcile:"受理記録の照合が必要です",
        unreadable:"受理記録を読み取れません", unknown:"検査の状態が不明です"};
      requireValue(typeof c.reason === "string" && Object.hasOwn(reasons,c.reason), "invalid comparison reason");
      notes.push(reasons[c.reason]);
    }
    if (c.connection === "disconnected" && r.connection == null) notes.push("担当の接続を確認できません");
    requireValue(c.same_revision === null, "version correspondence is not verified");
    const description = `GUI の段階 ${text(c.gui, "gui")} ／ MCP の検査 ${text(c.mcp, "mcp")}。版の一致は未確認です。`;
    if (!lost && ["prepared","offered","acknowledged","started","submitted","confirmed","received"].includes(c.gui)
        && ["unprocessed","running","claimed","pass"].includes(c.mcp)) added.comparisonInfo = description;
    else notes.push(description);
  }
  if (observed === null) notes.push("一度も観測できていません");
  else if (age > staleAfter) notes.push("観測が古く、現在の状態は未確認です。実行の停止を示すものではありません");
  const unverified = r.state === "stopped" && r.stop?.confirmed !== true;
  const ended = ENDED.includes(r.state) && !unverified;
  if (r.connection === "disconnected" && !(ended && extra.some(k => k !== "comparison"))) notes.push("切断中です。実行の停止を示すものではありません");
  if (r.state === "waiting_reply" && r.question?.open !== true)
    notes.push(r.question === null ? "回答待ちですが、質問を取得できていません" : "回答待ちなのに質問がありません。照合が必要です");
  if (r.question?.open && r.state !== "waiting_reply") notes.push("質問が残っていますが、状態は回答待ちではありません");
  if (unverified) notes.push("停止を確認できていません");
  if (extra.length) added.fresh = observed !== null && age <= staleAfter && (ended || r.connection === "connected");
  if (extra.includes("reply_to")) added.reply = replyStatus(r, viewer);
  if (extra.includes("acceptance")) {
    added.accepted = acceptanceStatus(r, observed);
    if (added.fresh && added.accepted === "changed")
      notes.push("検収後に版が変わりました。完了や合格の表示は、現在の版の検収を示すものではありません");
  }
  return {...r, state:unverified ? null : r.state, key: keyFor(JSON.stringify([r.environment, r.session])), notes, ...added};
}

// Only a current observation can put the viewer's own question ahead of the others.
const urgency = r => r.reply === "mine" && r.fresh ? -1 : r.state === "waiting_reply" || r.question?.open ? 0 : r.state === "failed" ? 1 : r.notes.length ? 2 : 3;
const order = (a, b) => a < b ? -1 : a > b ? 1 : 0;

export function readBoard(snapshot, keyFor) {
  const names = ["contract", "scope", "now", "stale_after_seconds", "sessions"];
  const identified = Object.hasOwn(snapshot ?? {}, "viewer");
  const s = fields(snapshot, identified ? [...names, "viewer"] : names, "snapshot");
  const viewer = identified ? optional(s.viewer, v => text(v, "viewer")) : null;
  const now = instant(s.now, "now"), staleAfter = count(s.stale_after_seconds, "stale_after_seconds");
  fields(s.scope, ["contract", "projects"], "scope");
  requireValue(Array.isArray(s.scope.projects), "scope: expected projects");
  // A foreign contract may use the same project names, so the contract is checked first.
  requireValue(text(s.contract, "contract") === s.scope.contract, "snapshot is outside the scope");
  if (s.sessions === null) return {now, rows: null};
  requireValue(Array.isArray(s.sessions), "sessions: expected a list, or null if unavailable");
  // Rows outside the scope are dropped before any count or message can mention them.
  const visible = s.sessions.filter(r => s.scope.projects.includes(r?.project));
  // Look at visible rows only, so a hidden row cannot make a column appear. A visible row
  // that lacks an item its neighbours have is unknown, not empty.
  const extra = EXTRA.filter(k => (k === "reply_to" && identified) || visible.some(r => Object.hasOwn(r ?? {}, k)));
  const blank = Object.fromEntries(extra.map(k => [k, null]));
  // Leave anything that is not a plain record as it is, so readRow rejects it.
  const fill = r => extra.length && typeof r === "object" && !Array.isArray(r) ? {...blank, ...r} : r;
  const rows = visible.map(r => readRow(fill(r), now, staleAfter, keyFor, extra, viewer));
  requireValue(new Set(rows.map(r => r.key)).size === rows.length, "duplicate session");
  rows.sort((a, b) => urgency(a) - urgency(b) || order(a.project, b.project) ||
    order(a.environment, b.environment) || order(a.session, b.session));
  return {now, rows};
}

const escape = v => String(v).replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const badge = ([label, tone]) => `<span class="badge ${tone}">${escape(label)}</span>`;
const missing = '<span class="missing">未取得</span>';
const shown = v => v === null ? missing : escape(v);

const STYLE = `
:root{color-scheme:light dark;--fg:var(--foreground,light-dark(#1d2126,#e8eaed));
--dim:var(--muted-foreground,light-dark(#59616b,#a3abb5));--line:var(--border,light-dark(#d5d9de,#3a4048));
--act:light-dark(#0b57b0,#8bbcff);--wait:light-dark(#7a4b00,#f2c063);--bad:light-dark(#a8201a,#ff9d94);
--good:light-dark(#1b6b3a,#7fd6a0)}
body{margin:0 auto;max-width:72rem;padding:16px;color:var(--fg);
font:15px/1.6 var(--font-sans,system-ui,"Yu Gothic UI",sans-serif);overflow-wrap:anywhere}
h1{font-size:1.25rem;margin:0}h2{font-size:1.1rem;margin:0 0 4px}h3{font-size:.95rem;margin:20px 0 4px}
p{margin:4px 0}.dim{color:var(--dim)}.missing{color:var(--dim);font-style:normal;border-bottom:1px dashed}
ul{list-style:none;margin:0;padding:0}a{color:var(--act)}a:focus-visible{outline:2px solid var(--act);outline-offset:2px}
.row{display:block;padding:12px 8px;border-top:1px solid var(--line);color:inherit;text-decoration:none}
.row:hover,.row:target{background:color-mix(in srgb,var(--act) 9%,transparent)}
.row strong{display:block}.meta{display:flex;flex-wrap:wrap;gap:2px 12px;font-size:.87rem}
.badge{font-weight:600}.active{color:var(--act)}.wait{color:var(--wait)}.bad{color:var(--bad)}.good{color:var(--good)}
.detail{display:none}.detail:target{display:block}.empty{padding:24px 8px}
dl{display:grid;grid-template-columns:minmax(6rem,max-content) 1fr;gap:4px 16px;margin:0}dt{color:var(--dim)}dd{margin:0}
code{font-family:var(--font-mono,Consolas,monospace);font-size:.9em}
.files li{display:flex;flex-wrap:wrap;justify-content:space-between;gap:0 16px;padding:4px 0;border-top:1px solid var(--line)}
main{margin-top:16px}
@media(max-width:47.99rem){main:has(.detail:target) .list{display:none}}
@media(min-width:48rem){main:has(.detail:target){display:grid;grid-template-columns:minmax(18rem,2fr) 3fr;gap:32px}}`;

export function render(board, {timeZone, locale = "ja-JP", embedded = false, replyEnabled = false} = {}) {
  const interactive = embedded && replyEnabled;
  const clock = new Intl.DateTimeFormat(locale, {timeZone, month: "numeric", day: "numeric", hour: "2-digit",
    minute: "2-digit", second: "2-digit", hourCycle: "h23", timeZoneName: "short"});
  const time = v => v === null ? missing
    : `<time datetime="${escape(v)}">${escape(clock.format(new Date(v)))}</time>`;
  const pair = (label, value) => `<dt>${label}</dt><dd>${value}</dd>`;
  const notes = r => r.notes.map(n => `<p class="wait">${escape(n)}</p>`).join("");
  const remaining = u => u === null || u.remaining === null ? missing : `${u.remaining.toLocaleString(locale)} ${escape(u.unit)}`;

  // A value from an old observation is a past value, never the current one.
  const seen = (r, value) => badge(r.fresh ? value
    : [`不明（${r.observed_at === null ? "観測なし。渡された値は" : "最終観測時は"}「${value[0]}」）`, "missing"]);
  const reply = r => r.reply === null ? badge(UNKNOWN) : seen(r, REPLY[r.reply]);
  const next = r => r.next === null ? badge(UNKNOWN) : seen(r, [r.next.assigned ? r.next.name : "担当なし", "idle"]);
  const accepted = r => {
    if (r.accepted === null) return badge(UNKNOWN);
    if (r.accepted === "none") return seen(r, ["未検収", "idle"]);
    if (r.accepted === "changed") return seen(r, ["検収後に版が変更", "wait"]);
    const [label, tone] = named(VERDICT, r.acceptance.verdict);
    return seen(r, [r.fresh ? `${label}（現在の版）` : label, tone]);
  };
  // The verdict carries no version. Do not colour it as a pass beside an outdated acceptance.
  const verdict = r => r.accepted === "changed" && r.verdict !== null
    ? badge([`${named(VERDICT, r.verdict)[0]}（対象の版は未確認）`, "missing"]) : badge(named(VERDICT, r.verdict));
  const added = (r, show) => [r.comparisonInfo && show("照合", escape(r.comparisonInfo)),
    r.reply !== undefined && show("自分の回答", reply(r)),
    r.next !== undefined && show("次の担当", next(r)),
    r.accepted !== undefined && show("検収", accepted(r))].filter(Boolean).join("");
  const addedRow = r => {
    const items = added(r, (label, value) => `<span>${label} ${value}</span>`);
    return items && `\n<span class="meta">${items}</span>`;
  };
  const addedDetail = r => added(r, pair) + (r.reply !== undefined && r.question?.open
    ? pair("回答者", r.reply_to === null ? badge(UNKNOWN) : r.fresh ? escape(r.reply_to) : seen(r, [r.reply_to])) : "");
  const acceptance = r => r.accepted === undefined ? "" : `<h3>検収</h3>${r.acceptance === null ? `<p>${badge(UNKNOWN)}</p>`
    : !r.acceptance.recorded ? `<p>${accepted(r)}</p>`
    : `<dl>${pair("現在の版に対して", accepted(r))}${pair("検収時の結果", escape(named(VERDICT, r.acceptance.verdict)[0]))}
${pair("検収した基準版", `<code>${escape(r.acceptance.base)}</code>`)}${pair("検収した対象版", `<code>${escape(r.acceptance.head)}</code>`)}${pair("検収時刻", time(r.acceptance.at))}</dl>`}`;

  // Only input with any of the optional fields, where "fresh" is set, gives this state its meaning.
  const run = r => badge(r.state === "expired" && r.fresh !== undefined ? EXPIRED : named(RUN, r.state));
  const row = r => `<li><a class="row" id="row-${r.key}" href="#run-${r.key}"><strong>${escape(r.title)}</strong>
<span class="meta"><span>実行 ${run(r)}</span><span>判定 ${verdict(r)}</span>
<span>残枠 ${remaining(r.usage)}</span></span>${addedRow(r)}
<span class="meta dim"><span>${escape(r.project)}</span><span>${escape(r.environment)}</span><span>担当 ${shown(r.worker)}</span><span>最終観測 ${time(r.observed_at)}</span></span>
${r.notes.length ? `<span class="meta wait">${r.notes.map(escape).join("。")}</span>` : ""}</a></li>`;

  const question = q => q === null ? `<p>${missing}</p>` : !q.open ? "<p>未回答の質問はありません</p>"
    : `<p>${escape(q.text)}</p><dl>${pair("質問ID", `<code>${escape(q.id)}</code>`)}${pair("質問の版", `<code>${escape(q.version)}</code>`)}</dl>
${interactive ? "" : '<p class="dim">この画面からは返信できません。元の画面で返信してください。</p>'}`;
  const lines = (sign, n) => n === null ? `${sign}未取得` : `${sign}${n}`;
  const files = list => list === null ? `<p>変更ファイル ${missing}</p>` : !list.length ? "<p>変更ファイルなし</p>"
    : `<ul class="files">${list.map(f => `<li><code>${escape(f.path)}</code><span>${lines("+", f.added)} ${lines("−", f.removed)}</span></li>`).join("")}</ul>`;
  const revision = v => v === null ? `<p>${missing}</p>`
    : `<dl>${pair("基準版", `<code>${escape(v.base)}</code>`)}${pair("対象版", `<code>${escape(v.head)}</code>`)}</dl>${files(v.files)}`;
  const usage = u => u === null ? `<p>${missing}</p>`
    : `<dl>${pair("残り", remaining(u))}${pair("期間", escape(u.period))}${pair("値の種類", SOURCE[u.source])}${pair("確認時刻", time(u.observed_at))}</dl>`;

  const detail = r => `<article class="detail" id="run-${r.key}" tabindex="-1" aria-labelledby="title-${r.key}">
<p><a href="#row-${r.key}">一覧へ戻る</a></p><h2 id="title-${r.key}">${escape(r.title)}</h2>${notes(r)}
<dl>${pair("実行状態", run(r))}${pair("検査判定", verdict(r))}
${pair("接続", badge(named(CONNECTION, r.connection)))}${pair("最終観測", time(r.observed_at))}
${pair("案件", escape(r.project))}${pair("担当", shown(r.worker))}${pair("実モデル", shown(r.model))}
${pair("環境", `<code>${escape(r.environment)}</code>`)}${pair("セッション", `<code>${escape(r.session)}</code>`)}
${pair("実行ID", r.run === null ? '<span class="missing">未確認</span>' : `<code>${escape(r.run)}</code>`)}${addedDetail(r)}</dl>
<h3>質問</h3>${question(r.question)}
<h3>停止理由と再開条件</h3>${r.stop === null ? `<p>${missing}</p>` : `<dl>${pair("理由", shown(r.stop.reason))}${pair("再開条件", shown(r.stop.resume))}</dl>`}
<h3>差分</h3>${revision(r.revision)}${acceptance(r)}<h3>残枠</h3>${usage(r.usage)}
${embedded ? "" : `<h3>元の画面</h3><p>${r.origin === null ? missing : `<a href="${escape(r.origin)}" rel="noreferrer">元の画面で開く</a>`}</p>`}</article>`;

  const {rows} = board;
  const waiting = rows?.filter(r => r.state === "waiting_reply" || r.question?.open).length;
  const unsure = rows?.filter(r => r.state === null || r.notes.length).length;
  // Unknown rows are counted apart, so that "none found" is never read as "none".
  const tally = (label, field, code) => {
    if (!rows?.length || rows[0][field] === undefined) return "";
    const known = rows.filter(r => r.fresh && r[field] !== null);
    const found = known.filter(r => r[field] === code).length, unknown = rows.length - known.length;
    return `　${label} ${!unknown ? `${found}件` : found ? `${found}件以上（不明 ${unknown}件）` : `不明 ${unknown}件`}`;
  };
  const summary = board.switched ? "実行が切り替わりました。対象を確認して開き直してください。"
    : rows === null ? "一覧を取得できませんでした。作業がないことを示すものではありません。"
    : `${rows.length}件　回答待ち ${waiting}件　要確認 ${unsure}件${tally("自分の回答が必要", "reply", "mine")}${tally("検収後に版が変更", "accepted", "changed")}`;
  const list = board.switched ? "" : !rows?.length ? `<p class="empty">${rows ? "表示できる作業はありません。" : "一覧は未取得です。"}</p>`
    : `<ul>${rows.map(row).join("\n")}</ul>`;
  // Mark the open row too, so the list and the detail can be matched on a wide screen.
  const opened = (rows ?? []).map(r => `
main:has(#run-${r.key}:target) #row-${r.key}{box-shadow:inset 3px 0 var(--act)}`).join("");
  const content = `<header><h1>作業一覧</h1><p>${summary}</p><p class="dim">${interactive ? "質問への返信" : "読取り専用"}　取得 ${time(board.now)}</p></header>
${embedded ? '<div class="layout">' : '<main>'}<section class="list" aria-label="作業一覧">${list}</section>
<div>${(rows ?? []).map(detail).join("\n")}</div>${embedded ? '</div>' : '</main>'}`;
  if (embedded) {
    const style = (STYLE + opened).replace(":root", ":host").replace("body{", ".board{")
      .replaceAll(":target", "[data-open]").replaceAll(/\bmain\b/g, ".layout");
    return `<style>${style}</style><div class="board">${content}</div>`;
  }
  return `<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'">
<title>UNCODE 作業一覧</title><style>${STYLE}${opened}</style></head><body>
${content}</body></html>
`;
}
