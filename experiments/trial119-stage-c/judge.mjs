// From the values of all runs to the table and the sentences of the plan. Also the conditions of the pilot run. Calculates only.
// As a program: node judge.mjs <file with the "STAGE-C" lines of the pilot and of all jobs> <orcad|electron> prints both as Markdown.
import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { firm, median, real, widths } from './measure.mjs'
import { RULES } from './rules.mjs'

export const DIFFERENT = 'この条件で差がある', NOT_SHOWN = 'この回数では差を示せない', UNDECIDED = '判定不能', SPLIT = '指標によって分かれる', REFERENCE = '参考（判定しない）'
const PAIR = ['t3', 'orca']
/** All that decides a result, as one number: the pilot and the jobs must have run with exactly this. */
const FILES = ['stage-c.mjs', 'stage-a.mjs', 'probe.mjs', 'inside.mjs', 'stand-in.mjs', 'details.mjs', 'received.mjs', 'rules.mjs', 'rules.json', 'plan.md', 'known.mjs', 'journal.mjs', 'meter.cs', 'measure.mjs', 'judge.mjs']
export const BUILD = createHash('sha256').update(FILES.map((name) => createHash('sha256').update(readFileSync(new URL(name, import.meta.url))).digest('hex')).join()).digest('hex')

/** The one rule. items: [name, true, false, or null for what was not shown]. Only when everything is there and true does it hold; otherwise the names of what is against it, or missing. */
export function settle(items) {
  const against = items.filter(([, is]) => is === false), open = items.filter(([, is]) => is !== true)
  return against.length ? { word: '不成立', what: against.map(([name]) => name).join(',') } : open.length || !items.length ? { word: UNDECIDED, what: open.map(([name]) => name).join(',') } : { word: '成立', what: '' }
}
const WHOLE = (one) => Number.isInteger(one) && one >= 0, ID = (one) => Number.isInteger(one) && one > 0
const HAIR = 1e-9 // A value exactly at a limit meets it, whatever the last digit of the computer's fraction is.

const counted = (range, part, rules) => firm(range, widths(part, rules).unseen) && range.every(WHOLE)

/** Why a run cannot be used for one part, or null. The idle part stands by itself: what happens later does not spoil it. */
export function unusable(run, part, rules = RULES) {
  if (!run) return 'collection'
  const mine = run.problems.filter((one) => one.part === part)
  if (mine.some(({ kind }) => kind === 'product')) return 'product'
  if (mine.length || !run[part] || !real(run[part].ws, run[part].commit) || !firm(run[part].cpu, widths(part, rules).cpu) || Math.min(run[part].ws, run[part].cpu[0], run[part].commit) <= 0 || !counted(run[part].unseen, part, rules) || (run.product === 'orca' && !run.kind)) return 'collection' // A server that runs never uses nothing.
  if (run.unknown !== 0) return 'unclassified'
  if (part === 'idle') return null
  if (run.received !== 'match') return ['differs', 'partly'].includes(run.received) ? run.received : 'unread' // Not shown to have done the same work.
  if (!run.late || !real(run.late.clock, run.late.pipe)) return 'collection'
  if (Math.max(run.late.clock, run.late.pipe) > rules.latenessMs) return 'late'
  return null
}

/** Why two runs cannot be compared although each can be used: the tool must have missed about as little of the one as of the other, wherever in their ranges the numbers are. */
export function uneven(pair, part, rules = RULES) {
  const [a, b] = PAIR.map((side) => pair[side]?.[part]?.unseen), { most, apart } = rules.unseen
  return !counted(a, part, rules) || !counted(b, part, rules) || Math.max(a[1], b[1]) > most || Math.max(a[1] - b[0], b[1] - a[0]) > apart ? 'uneven' : null
}
const usable = (pair, part, rules) => PAIR.every((side) => !unusable(pair[side], part, rules)) && !uneven(pair, part, rules)

/** One main value over its pairs. pairs: [{t3, orca}], the two values, or the two ranges [least, most]: then the least of the greater one stands against the most of the smaller one, where the difference is smallest. */
export function compare(pairs, { least, idle, opposite }, rules = RULES) {
  const { leastPairs, idleLeastPairs, idleMayMiss, ratio } = rules.judge
  const found = pairs.map(({ t3, orca }) => {
    const [a, b] = [t3, orca].map((one) => Array.isArray(one) ? one : [one, one]), more = a[0] > b[1] ? 't3' : b[0] > a[1] ? 'orca' : null, [big, small] = more === 't3' ? [a[0], b[1]] : more ? [b[0], a[1]] : [1, 1] // Ranges that touch show no difference.
    return { more, ratio: small > 0 ? big / small : big > 0 ? Infinity : 1, difference: big - small, holds: big - small >= least - HAIR && big >= ratio * small * (1 - HAIR) }
  })
  const count = (side) => found.filter((one) => one.holds && one.more === side).length, side = count('t3') >= count('orca') ? 't3' : 'orca'
  const enough = idle ? pairs.length >= idleLeastPairs && count(side) >= pairs.length - idleMayMiss : count(side) === pairs.length
  const word = pairs.length < leastPairs ? UNDECIDED : !enough ? NOT_SHOWN : opposite?.(side) ? SPLIT : DIFFERENT
  return { word, more: word === DIFFERENT || word === SPLIT ? side : null, pairs: found }
}

/** Do these results belong together? Every job ran these very scripts, each pair on one machine in its fixed order, and the pilot of the same scripts passed. */
export function admit({ runs, pilots }, kind, build = BUILD) {
  const no = (word) => { throw new Error(word) }, mine = pilots.filter((one) => one.build === build && one.plan === RULES.planSha256)
  if (mine.length !== 1 || mine[0].pass !== true || mine[0].kind !== kind || !ID(mine[0].runId)) no('no-passed-pilot')
  if (!runs.length || runs.some((run) => run.plan !== RULES.planSha256 || run.build !== build)) no('not-of-this-version')
  const jobs = new Map(runs.map(({ job }) => [job, runs.filter((run) => run.job === job)])), firsts = new Set(), vms = new Set()
  for (const [job, both] of jobs) {
    const [{ loadName, slot, attempt, runId, vm, reference }] = both, lead = slot % 2 ? 't3' : 'orca', begun = (product) => both.find((run) => run.product === product)?.begun ?? null
    if (job !== `${loadName}-${lead}-${slot}-${attempt}-${reference ? 'electron-reference' : `${kind}-main`}` || both.some((run) => run.order !== `${lead}-first`)) no('order')
    if (both.length !== 2 || new Set(both.map((run) => run.product)).size !== 2) no('not-both-products')
    if (typeof vm !== 'string' || !vm || vms.has(vm) || !ID(runId) || ['loadName', 'slot', 'attempt', 'runId', 'vm', 'reference'].some((name) => both[0][name] !== both[1][name])) no('not-one-machine')
    vms.add(vm)
    const [one, two] = lead === 't3' ? [begun('t3'), begun('orca')] : [begun('orca'), begun('t3')]
    const problems = both.every((run) => run.problems.every(({ word }) => word !== 'not-started' && word !== 'no-time'))
    if (problems ? !(ID(one) && ID(two) && one < two) : two !== null && !(ID(one) && one < two)) no('order')
    if (attempt === 1) firsts.add(runId)
  }
  if (firsts.size !== 1 || runs.some((run) => run.attempt === 2 && !(run.runId > [...firsts][0])) || mine[0].runId >= [...firsts][0]) no('runs')
}

/**
 * runs: one for each product and job, {job, load, slot, order, attempt, product, kind, problems, idle, load: values, ...}. kind: the form of Orca that was to run.
 */
export function judgeAll(runs, { kind }, rules = RULES) {
  const main = runs.filter((run) => !run.reference), jobs = new Map()
  for (const run of main) {
    const key = `${run.loadName} ${run.slot}`, all = jobs.get(key) ?? jobs.set(key, new Map()).get(key), one = all.get(run.attempt) ?? all.set(run.attempt, { load: run.loadName, slot: run.slot, order: run.order }).get(run.attempt)
    if (one[run.product]) throw new Error('twice') // Two results of one run: which one counts must never be a choice.
    one[run.product] = run
    if (run.product === 'orca' && run.kind && run.kind !== kind) run.problems.push({ kind: 'product', part: 'load', word: 'other-form' }, { kind: 'product', part: 'idle', word: 'other-form' })
  }
  // A part is lost when one side was not collected, and no side has shown a failure of its product: that one stays, whatever comes later.
  const has = (pair, part, kind) => PAIR.some((name) => pair[name]?.problems.some((one) => one.kind === kind && one.part === part))
  const lost = (pair, part) => !has(pair, part, 'product') && (PAIR.some((name) => !pair[name]) || has(pair, part, 'collection'))
  const used = [], again = {}
  for (const all of jobs.values()) {
    const first = all.get(1), second = all.get(2)
    if (!first || all.size > 2 || (all.size === 2 && !second)) throw new Error('attempts')
    if (second && !lost(first, 'idle') && !lost(first, 'load')) throw new Error('retake-of-a-good-pair')
    if (second && (again[first.load] = (again[first.load] ?? 0) + 1) > rules.judge.retakes) throw new Error('too-many-retakes')
    // Each part by itself: the first pair where it was collected on both sides, and only otherwise the second, with both of its sides.
    used.push({ load: first.load, slot: first.slot, idle: second && lost(first, 'idle') ? second : first, work: second && lost(first, 'load') ? second : first, first, second })
  }
  const part = (pairs, name) => pairs.map((one) => one[name === 'idle' ? 'idle' : 'work'])
  const values = (pairs, part, name) => pairs.filter((pair) => usable(pair, part, rules)).map((pair) => Object.fromEntries(PAIR.map((side) => [side, pair[side][part][name]])))
  const decide = (pairs, part, seconds) => {
    const idle = part === 'idle', commit = values(pairs, part, 'commit'), gap = median(commit.map(({ t3, orca }) => t3 - orca))
    return { unseen: values(pairs, part, 'unseen'), cpu: compare(values(pairs, part, 'cpu'), { least: rules.judge.cores * seconds, idle }, rules), ws: compare(values(pairs, part, 'ws'), { least: rules.judge.bytes, idle, opposite: (side) => side === 't3' ? gap < 0 : gap > 0 }, rules) }
  }
  const counts = (pairs, part) => Object.fromEntries(PAIR.map((side) => {
    const words = pairs.map((pair) => unusable(pair[side], part, rules)), number = (word) => words.filter((one) => one === word).length
    const tried = pairs.length - number('collection')
    return [side, { done: tried - number('product'), tried, left: { late: number('late'), partly: number('partly'), unread: number('unread'), unclassified: number('unclassified'), collection: number('collection'), uneven: pairs.filter((pair) => PAIR.every((name) => !unusable(pair[name], part, rules)) && uneven(pair, part, rules)).length } }]
  }))
  const loads = {}
  for (const name of Object.keys(rules.loads)) { const pairs = used.filter((pair) => pair.load === name); loads[name] = { ...decide(part(pairs, 'load'), 'load', rules.seconds.load), counts: counts(part(pairs, 'load'), 'load'), pairs: pairs.length } }
  return { idle: { ...decide(part(used, 'idle'), 'idle', rules.seconds.idle), counts: counts(part(used, 'idle'), 'idle'), pairs: used.length }, loads, used, complete: Object.values(loads).every((one) => one.pairs === rules.judge.pairs) }
}

/** The conditions of section 5, each with its word and what is against it or missing. runs: both runs of the pilot job, known: the run of our own processes, job: {minutes, left}. */
export function judgePilot({ runs, kind, known, job }, rules = RULES) {
  const { part, cpuSeconds, freeBytes, diskBytes, minutes, knownCpu, knownParts, partSeconds, knownBytes } = rules.pilot, { most, apart } = rules.unseen, { parents, children } = rules.loads.nine, people = parents + children, out = []
  const near = (a, b, least = 0) => Math.abs(a - b) <= Math.max(part * Math.abs(b), least) + HAIR, at = (one, is) => one ? is(one) : null, ids = new Set(runs.map((run) => `${run.vm} ${run.runId}`))
  /** One item for each product. A product without its one run has shown nothing. */
  const each = (names) => PAIR.flatMap((side) => { const mine = runs.filter((run) => run.product === side), run = mine.length === 1 ? mine[0] : undefined; return Object.entries(names).map(([name, is]) => [`${side}-${name}`, run ? is(run) : null]) })
  /** One row for every child, each child once. */
  const kids = (all, size) => Array.isArray(all) && all.length === children && all.every((row) => row?.length === size && ID(row[0]) && row[0] <= children) && new Set(all.map(([number]) => number)).size === children
  const say = (name, items) => out.push({ name, ...settle(items) })
  const state = (run, part) => { const word = unusable(run, part, rules); return word === null ? true : ['product', 'late', 'differs'].includes(word) ? false : null }
  say('1-nine', each({
    idle: (run) => state(run, 'idle'), load: (run) => state(run, 'load'), form: (run) => run.product === 't3' || at(run.kind, (one) => one === kind),
    received: (run) => at(run.evidence?.gotten, (all) => kids(all, 5) ? all.every(([, texts, tools, word, why]) => why === '-' && word === 'match' && texts === rules.child.texts && tools === rules.child.tools) || null : null),
    version: (run) => (run.plan === rules.planSha256 && run.build === BUILD && run.pilot === true && run.loadName === 'nine') || null, 'one-machine': (run) => (ids.size === 1 && typeof run.vm === 'string' && run.vm !== '' && ID(run.runId) && ID(run.begun) && (run.product === 't3' || runs.find((one) => one.product === 't3')?.begun < run.begun)) || null,
    delivered: (run) => at(run.evidence?.delivered, (all) => kids(all, 2) && all.every(([, ms]) => real(ms) && ms > 0) || null), beside: (run) => at(run.evidence?.beside, (two) => (two.length === 2 && real(...two) && two[0] < two[1]) || null)
  }))
  say('2-stand-in-cpu', each({ 'stand-ins': (run) => at(run.standIns, (all) => all.length < people || !all.every((one) => real(one.declared, one.seen) && one.declared > 0 && one.seen > 0) ? null : all.every((one) => near(one.seen / 1000, one.declared / 1000, cpuSeconds))) }))
  // Both looks next to the official one must agree with it. Otherwise it is not shown that the tool reads the right value: no failure, but no proof either.
  const memory = (when, least) => (run) => at(run.checks?.find((one) => one.part === when), ({ rows }) => {
    const ours = rows.filter(([name]) => ['main', 'attached', 'stand-in'].includes(name)), count = (name) => ours.filter((row) => row[0] === name).length
    return count('main') < 1 || count('stand-in') < least || !ours.every((row) => row.length === 7 && real(...row.slice(1)) && Math.min(...row.slice(1)) > 0) ? null : ours.every((row) => near(row[1], row[3]) && near(row[5], row[3]) && near(row[2], row[4]) && near(row[6], row[4])) || null
  })
  say('3-memory', each({ idle: memory('idle', 0), load: memory('load', people) }))
  say('4-known-cpu', [['known', at(known, (one) => one.vm !== runs[0]?.vm || !real(one.seenCpu, one.declaredCpu) || one.declaredCpu < knownCpu || one.parts?.length !== knownParts || !one.parts.every(({ declared, seen }) => real(declared, seen) && declared > 0) ? null : near(one.seenCpu, one.declaredCpu) && one.parts.every(({ declared, seen }) => near(seen, declared, partSeconds)))]])
  say('5-known-memory', [['known', at(known, (one) => one.vm !== runs[0]?.vm || !real(one.seenGrown, one.officialGrown) || one.officialGrown < knownBytes || one.holder?.length !== 7 || !real(...one.holder) ? null : near(one.seenGrown, one.officialGrown) && [1, 5].every((look) => near(one.holder[look], one.holder[3])) && [2, 6].every((look) => near(one.holder[look], one.holder[4])))]])
  const looks = (rules.seconds.idle + rules.seconds.load) * (1 - rules.collection.lostPart)
  const least = (get, limit) => (run) => !real(run.machine?.looks) || run.machine.looks < looks || !real(get(run)) ? null : get(run) >= limit
  say('6-room', each({ free: least((run) => run.machine.free, freeBytes), commit: least((run) => run.machine.room, freeBytes), disk: least((run) => run.diskFree, diskBytes), written: (run) => real(run.written) || null }))
  say('7-classified', [...each({ processes: (run) => at(run.processes, (all) => !real(all.main, all['stand-in'], all.unknown) || all.main < 1 || all['stand-in'] < people ? null : all.unknown === 0) }), ['minutes', real(job.minutes) && job.minutes > 0 ? job.minutes <= minutes : null], ['nothing-left', job.left === true || null], ['unseen-alike', runs.length === 2 && ['idle', 'load'].every((part) => PAIR.every((side) => counted(runs.find((run) => run.product === side)?.[part]?.unseen, part, rules))) ? ['idle', 'load'].every((part) => !uneven(Object.fromEntries(runs.map((run) => [run.product, run])), part, rules)) : null]])
  return { conditions: out, ...settle(out.map(({ name, word }) => [name, word === '成立' ? true : word === '不成立' ? false : null])) }
}

// ---- The tables.
const NAMES = { t3: 'T3 Code', orca: 'Orca' }, LOADS = { single: '単独', three: '3並列', nine: '9並列' }
const figure = (value, scale = 1, digits = 1) => Number.isFinite(value) ? (value / scale).toFixed(digits) : '—'
const wide = (one, digits = 1) => Array.isArray(one) ? `${figure(one[0], 1, digits)}〜${figure(one[1], 1, digits)}` : '—'
export function table(result, { kind, runs }) {
  const note = kind === 'electron' ? '**Orca の初期設定ではない（`electron`）。**' : 'Orca は初期設定の `orcad`。'
  const lines = [note, '', '**CPU もメモリも、測定の道具が捕捉できたプロセスの分の値。製品全体の値ではない。**', '', `| 負荷 | 組 | 順 | 製品 | 待機 CPU 秒 | 待機 MB | 負荷 CPU 秒 | 安定部 MB | 安定部 平均 / p95 コア | 負荷の後の残り MB | 受け取り | 扱い |`, '|---|---|---|---|---|---|---|---|---|---|---|---|']
  const row = (run, load, slot, order) => { const why = ['idle', 'load'].map((part) => { const word = unusable(run, part); return word && `${part}: ${word}${word === 'product' || word === 'collection' ? ` (${run?.problems.filter((one) => one.part === part).map((one) => one.word).slice(0, 4).join(', ') || 'no-data'})` : ''}` }).filter(Boolean).join('; '); return `| ${LOADS[load]} | ${slot} | ${order} | ${NAMES[run.product]} | ${wide(run.idle?.cpu)} | ${figure(run.idle?.ws, 1e6, 0)} | ${wide(run.load?.cpu)} | ${figure(run.load?.ws, 1e6, 0)} | ${figure(run.load?.cores, 1, 3)} / ${figure(run.load?.coresP95, 1, 3)} | ${figure(run.left?.ws, 1e6, 0)} | ${run.received ?? '—'} | ${why || '使う'} |` }
  const place = (pair, one) => !pair.second ? pair.slot : `${pair.slot}（${one === pair.first ? '元' : '取り直し'}。使うのは ${[['idle', '待機'], ['work', '負荷']].filter(([name]) => pair[name] === one).map(([, word]) => word).join('と') || 'なし'}）`
  for (const pair of result.used) for (const one of [pair.first, pair.second].filter(Boolean)) for (const side of PAIR) lines.push(one[side] ? row(one[side], one.load, place(pair, one), one.order) : `| ${LOADS[one.load]} | ${place(pair, one)} | ${one.order} | ${NAMES[side]} | — | — | — | — | — | — | — | 記録なし |`)
  for (const run of runs.filter((one) => one.reference)) lines.push(`${row(run, run.loadName, `参考${run.slot}`, run.order).slice(0, -2)}。${REFERENCE} |`)
  const range = (list, scale) => { const all = list.map((one) => Array.isArray(one) ? one : [one, one]).filter((one) => real(...one)); return all.length ? `${figure(median(all.map(([a, b]) => (a + b) / 2)), scale)}（${figure(Math.min(...all.map(([a]) => a)), scale)}〜${figure(Math.max(...all.map(([, b]) => b)), scale)}）` : '—' }
  lines.push('', '判定に使った組の中央値（最小〜最大）。CPU と捕捉できなかった数は、1回の値も最小〜最大の幅で持ち、中央値は幅の真ん中から出す:', '', '| 条件 | 製品 | CPU 秒 | 専用ワーキングセット MB | 本体 / 付属 CPU 秒 | 代役 CPU 秒 | 捕捉できなかったプロセスの数 |', '|---|---|---|---|---|---|---|')
  for (const [name, list, part] of [['待機', result.used.map((one) => one.idle), 'idle'], ...Object.keys(result.loads).map((load) => [LOADS[load], result.used.filter((one) => one.load === load).map((one) => one.work), 'load'])]) {
    const good = list.filter((pair) => usable(pair, part))
    for (const side of PAIR) { const of = (get) => good.map((pair) => get(pair[side][part])); lines.push(`| ${name}（${good.length}組） | ${NAMES[side]} | ${range(of((one) => one.cpu), 1)} | ${range(of((one) => one.ws), 1e6)} | ${range(of((one) => one.byClass?.main.cpu), 1)} / ${range(of((one) => one.byClass?.attached.cpu), 1)} | ${range(of((one) => one.byClass?.['stand-in'].cpu), 1)} | ${range(of((one) => one.unseen), 1)} |`) }
  }
  lines.push('', '| 条件 | 値 | 判定（捕捉できた分） | 多い方 | 組ごとの比（差が最も小さい端） | 組ごとの差（同じ） | 組ごとの捕捉できなかった数（T3 / Orca） |', '|---|---|---|---|---|---|---|')
  const verdicts = (name, one) => { for (const [value, scale, unit] of [['cpu', 1, 'CPU 秒'], ['ws', 1e6, 'MB']]) { const all = one[value]; lines.push(`| ${name} | ${unit} | ${all.word} | ${all.more ? NAMES[all.more] : '—'} | ${all.pairs.map((pair) => figure(pair.ratio, 1, 2)).join(', ')} | ${all.pairs.map((pair) => pair.more ? `${NAMES[pair.more]} +${figure(pair.difference, scale)}` : '差を示せない').join(', ')} | ${one.unseen.map(({ t3, orca }) => `${wide(t3, 0)} / ${wide(orca, 0)}`).join(', ')} |`) } }
  verdicts('待機', result.idle)
  for (const [name, one] of Object.entries(result.loads)) verdicts(LOADS[name], one)
  lines.push('', '| 条件 | 製品 | 成立 / 行った | 除いた: 遅れ | 一部だけ | 読めない | 区分できない | 採取の故障 | 捕捉の条件が違う組 |', '|---|---|---|---|---|---|---|---|---|')
  for (const [name, one] of [['待機', result.idle], ...Object.entries(result.loads).map(([key, value]) => [LOADS[key], value])]) for (const side of PAIR) { const { done, tried, left } = one.counts[side]; lines.push(`| ${name} | ${NAMES[side]} | ${done} / ${tried} | ${left.late} | ${left.partly} | ${left.unread} | ${left.unclassified} | ${left.collection} | ${left.uneven} |`) }
  for (const [name, { counts }] of Object.entries(result.loads)) { const out = (side) => counts[side].left.late + counts[side].left.partly + counts[side].left.unread, gap = out('t3') - out('orca'); if (Math.abs(gap) >= 2) lines.push('', `${LOADS[name]}では、${NAMES[gap > 0 ? 't3' : 'orca']} の方が、判定から除いた回数が ${Math.abs(gap)} 回多い。`) }
  lines.push('', '統計的な証明ではなく、計画で決めた目安による。画面つきの消費、本物の AI CLI の消費は含まない。')
  return lines.join('\n')
}

/** The lines as the jobs printed them: "STAGE-C result <JSON>" of the jobs, and "STAGE-C pilot <JSON>". */
export const collect = (text) => { const found = (word) => [...text.matchAll(new RegExp(`STAGE-C ${word} (\\{.*\\})\\s*$`, 'gm'))].map(([, json]) => JSON.parse(json)); return { runs: found('result').filter((run) => !run.pilot), pilots: found('pilot') } }
if (process.argv[1]?.endsWith('judge.mjs')) {
  const [, , file, kind] = process.argv, { runs, pilots } = collect(readFileSync(file, 'utf8'))
  admit({ runs, pilots }, kind)
  const result = judgeAll(runs, { kind })
  console.log(`計画の SHA-256: \`${RULES.planSha256}\`${result.complete ? '' : '\n\n**組がそろっていない。**'}\n\n${table(result, { kind, runs })}`)
}
