// All input is read-only. Selectors can recommend one eligible ID, never an operation.
const count = n => Number.isSafeInteger(n) && n >= 0
const name = s => typeof s === 'string' && !!s.trim()
const kinds = ['start', 'wrong', 'finish', 'cancel']

function valid(e) {
  return e?.schema === 1 && name(e.trial) && name(e.view) && name(e.selector)
    && count(e.version) && e.version > 0 && ['monitor', 'reply'].includes(e.task)
    && ['desktop', 'mobile'].includes(e.device) && kinds.includes(e.kind) && count(e.ms)
}

function aggregate(trials, split) {
  const groups = new Map()
  for (const {view, version, task, device, selector, wrong, kind, ms} of trials.values()) {
    const dims = {view, version, task, device}
    if (split) dims.selector = selector
    const key = JSON.stringify(dims)
    if (!groups.has(key)) groups.set(key, {...dims, starts:0, wrong:0, cancelled:0, times:[]})
    const group = groups.get(key)
    group.starts++
    if (wrong) group.wrong++
    if (kind === 'cancel') group.cancelled++
    if (kind === 'finish') group.times.push(ms)
  }
  return [...groups.values()].map(({times, ...dims}) => {
    times.sort((a,b) => a-b)
    const n = times.length
    const medianMs = n ? (times[Math.floor((n-1)/2)] + times[Math.floor(n/2)]) / 2 : null
    return {...dims, finished:n, medianMs}
  })
}

// Process the complete trial log in arrival order. The first start binds the
// dimensions, and a terminal event seals the trial. No reply content is copied.
export function summarize(events) {
  const trials = new Map()
  let invalid = 0
  for (const e of events) {
    if (!valid(e)) {
      invalid++
      continue
    }
    const {trial, view, version, task, device, selector, kind, ms} = e
    const t = trials.get(trial)
    if (kind === 'start' && !t && ms === 0) {
      trials.set(trial, {view, version, task, device, selector, kind, ms, wrong:false})
    } else if (!t || kind === 'start' || t.kind === 'finish' || t.kind === 'cancel' || ms < t.ms
        || t.view !== view || t.version !== version || t.task !== task
        || t.device !== device || t.selector !== selector) {
      invalid++
    } else {
      t.wrong ||= kind === 'wrong'
      t.kind = kind
      t.ms = ms
    }
  }
  return {stats:aggregate(trials,false), bySelector:aggregate(trials,true), invalid}
}

// The fixed match rule is an illustrative design hypothesis. Registration
// order breaks ties. Neither a trained model nor a measure of UI quality.
function matched({candidates, task, device}) {
  if (!candidates.length) throw new RangeError('no eligible view')
  const score = c => 2 * c.tags.includes(task) + Number(c.tags.includes(device))
  return [...candidates].sort((a,b) => score(b) - score(a))
}

function research(input) {
  const [best] = matched(input)
  const fit = [
    best.tags.includes(input.task) && '作業目的',
    best.tags.includes(input.device) && '端末'
  ].filter(Boolean)
  return {id:best.id, reason:fit.length ? fit.join('と') + 'に合う候補を優先' : '登録順で選択'}
}

function feeling(input) {
  const {votes = {}} = input
  const points = c => Object.hasOwn(votes, c.id) && Number.isSafeInteger(votes[c.id]) ? votes[c.id] : 0
  const [best, next] = matched(input).sort((a,b) => points(b)-points(a))
  if (points(best) <= 0) return {id:research(input).id, reason:'選好票がないため適合条件で選択'}
  const tie = next && points(best) === points(next)
  return {id:best.id, reason:`本人の選好 ${points(best)} 点` + (tie ? '、同点は適合条件で選択' : '')}
}

// Require two views with complete, comparable observations. Three trials
// let a short local demo exercise the ranking. They do not establish significance.
function comparable(s) {
  return [s.starts,s.finished,s.cancelled,s.wrong].every(count) && s.starts >= 3
    && s.finished > 0 && s.finished + s.cancelled === s.starts && s.wrong <= s.starts
    && Number.isFinite(s.medianMs) && s.medianMs >= 0
}

function insight(input) {
  const {stats = [], task, device} = input
  const rows = []
  for (const c of matched(input)) {
    const entries = stats.filter(s => s?.task === task && s.device === device
      && s.view === c.id && s.version === c.version && !Object.hasOwn(s,'selector'))
    if (entries.length === 1 && comparable(entries[0])) rows.push(entries[0])
  }
  if (rows.length < 2) {
    return {id:research(input).id, reason:'比較できる記録が不足。適合条件で選択'}
  }
  rows.sort((a,b) => a.wrong/a.starts - b.wrong/b.starts
    || a.cancelled/a.starts - b.cancelled/b.starts || a.medianMs - b.medianMs)
  const best = rows[0]
  return {id:best.view, reason:`${rows.length}案を誤操作率・取消率・完了時間の順で比較（採用案 ${best.starts} 件）`}
}

export const selectors = [
  {id:'research', label:'条件照合', choose:research},
  {id:'insight', label:'行動分析', choose:insight},
  {id:'feeling', label:'本人の好み', choose:feeling}
]
