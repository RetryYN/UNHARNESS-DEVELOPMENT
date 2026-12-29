// One place decides what a work item is waiting for. Anything it cannot prove stays unobserved.
export const STATES = {human: "人の判断が必要", recovering: "AIが復旧中", waiting: "CI・依存先待ち",
  unstarted: "割り当てられるのに未着手", running: "進行中", returned: "作業完了・検収は別", unobserved: "観測不能"};

// Input checks live here. A value is checked before it is compared, so two missing values never match.
const filled = v => typeof v === "string" && v.trim() !== "";
const isObject = v => v !== null && typeof v === "object" && !Array.isArray(v);
const limitOf = v => Number.isFinite(v) && v >= 0 ? v : null;
export const versionOf = v => Number.isSafeInteger(v) && v > 0 ? v : null;
// A time without a zone would be read differently on each machine.
export const instant = v => typeof v === "string" && /(Z|[+-]\d\d:\d\d)$/.test(v) ? Date.parse(v) : NaN;
export const conditionOf = (conditions, id) => filled(id) ? conditions?.find(c => c.id === id) : undefined;
export const laneName = lane => lane === "main" ? "本線" : lane === "parallel" ? "並列" : "区分不明";
export const proofOf = (record, id) => {
  const e = filled(id) && isObject(record.evidence) && Object.hasOwn(record.evidence, id) ? record.evidence[id] : null;
  return e && filled(e.text) && instant(e.observed_at) <= instant(record.now) ? e : null;
};
// Order matters: an open question outranks recovery, which outranks a wait, and so on.
const RULES = [
  ["human", "question", f => f.open === true && filled(f.text) && `質問: ${f.text}`],
  ["recovering", "recovery", f => filled(f.by) && filled(f.action) && `${f.by}: ${f.action}`],
  ["waiting", "waiting_on", f => filled(f.what) && f.what],
  ["returned", "returned", () => "担当の作業は終了しています"],
  ["running", "started", () => "着手の記録があります"],
  ["unstarted", "ready", f => filled(f.candidate) && `${f.candidate}に割り当てられますが、着手の記録がありません`],
];
const unknown = reason => ({state: "unobserved", reason, evidence: []});

export function classify(work, record) {
  const goal = versionOf(record.goal?.version), version = versionOf(work.goal_version);
  if (goal === null || version === null) return unknown("ゴール版を確認できません");
  if (version !== goal) return unknown(`ゴール版${version}の記録です。現行の版${goal}では未確認です`);
  const now = instant(record.now), limit = limitOf(record.stale_after_seconds);
  if (Number.isNaN(now) || limit === null) return unknown("取得時刻か、観測を古いとみなす基準を確認できません");
  const age = (now - instant(work.observed_at)) / 1000;
  if (!(age >= 0)) return unknown("観測時刻がありません");
  if (age > limit) return unknown("観測が古く、現在の状態は未確認です");
  const claims = Object.entries(isObject(work.facts) ? work.facts : {});
  // A misspelled fact could be the one that matters, so nothing is decided from the rest.
  const unrecognized = claims.map(([name]) => name).filter(name => !RULES.some(rule => rule[1] === name));
  if (unrecognized.length) return {...unknown("知らない項目名の記録があり、状態を確認できません"), unrecognized};
  // A claim without proof, "no question" included, must not fall through to a calmer state.
  if (claims.some(([, f]) => !proofOf(record, f?.evidence))) return unknown("根拠を確認できない記録があります");
  const facts = claims.filter(([name, f]) => !(name === "question" && f.open === false));
  for (const [state, name, read] of RULES) {
    const found = facts.find(([n]) => n === name);
    if (!found) continue;
    const reason = read(found[1]);
    if (!reason) return unknown("状態を判断する項目が欠けています");
    return {state, reason, evidence: facts.map(([, f]) => f.evidence)};
  }
  return unknown("状態を示す記録がありません");
}

// Acceptance is separate from a worker finishing. Proof for an older goal version does not carry over.
export function acceptance(condition, record) {
  const a = condition.accepted;
  if (!a || !proofOf(record, a.evidence)) return {done: false, note: a ? "検収の根拠を確認できません" : ""};
  const goal = versionOf(record.goal?.version), version = versionOf(a.goal_version);
  if (goal === null || version === null) return {done: false, note: "検収の版を確認できません"};
  if (version !== goal) return {done: false, note: `版${version}の検収です。版${goal}で再確認が必要です`};
  return {done: true, note: ""};
}
