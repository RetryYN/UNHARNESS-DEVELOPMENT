// Optional local comparison. No clock, mutable ledger, network, or execution interface.
import {readFileSync} from 'node:fs'
import {createPlanner, predict} from '../../modules/insight/joint.mjs'
import {simulate, p95} from '../../modules/insight/load.mjs'
import {summarize, diagnose} from '../../modules/insight/attribution.mjs'
import {summarize as behavior, selectors} from '../../modules/insight/signals.mjs'
import geometry from '../../modules/insight/geometry.example.json' with {type:'json'}

const ms = x => Number.isSafeInteger(x) && x >= 0
const key = x => ms(x) || (typeof x === 'string' && x.trim() !== '')

// Trusted host supplies delivery records already scoped to one project and observation period.
// Do not derive intent, notification arrival, first action or autonomous success from these rows.
export function receiptSummary(rows) {
  if (!Array.isArray(rows)) throw TypeError('expected an array of delivery records')
  const slots = new Map(), delays = []
  let invalid = 0, duplicates = 0, pending = 0, conflicts = 0
  for (const row of rows) {
    const {run, step, id, delivered_version, recipient, delivered, received} = row ?? {}
    const fields = [run, step, id, delivered_version, recipient]
    if (!fields.every(key) || !ms(delivered) ||
        (received !== null && (!ms(received) || received < delivered))) {
      invalid++
      continue
    }
    const k = JSON.stringify(fields)
    if (!slots.has(k)) slots.set(k, {starts:new Set(), ends:new Set(), seen:new Set()})
    const slot = slots.get(k)
    const pair = JSON.stringify([delivered,received])
    if (slot.seen.has(pair)) duplicates++
    slot.seen.add(pair)
    slot.starts.add(delivered)
    if (received !== null) slot.ends.add(received)
  }
  for (const {starts, ends} of slots.values()) {
    if (starts.size !== 1 || ends.size > 1) conflicts++
    else if (!ends.size) pending++
    else delays.push([...ends][0] - [...starts][0])
  }
  return {rows:rows.length, distinct:slots.size, received:delays.length, pending,
          duplicates, conflicts, invalid, p95Ms:p95(delays)}
}

export function syntheticWindows() {
  function wave(context, offset, burst) {
    const reply = context === 'reply'
    const tasks = Array.from({length:burst * 6}, (_,i) => ({
      t:20 * Math.floor(i / burst) + (reply ? 9 : 2) + offset + i % 3,
      reply, device:i % 3 === 0 ? 'wide' : 'narrow', target:reply ? 'R-04' : 'R-01'
    }))
    return {context, tasks}
  }
  return {history:[wave('monitor',0,24), wave('reply',0,24)],
          probes:[wave('reply',1,9), wave('reply',2,9), wave('reply',1,60)]}
}

export function compareWindows({history, probes}) {
  const planner = createPlanner(geometry)
  const model = planner.train(history)
  if (!model || !probes.length) return null
  const {fixed, joint} = predict(model, 'reply').methods
  function replay(day, plan) {
    const {front, end, at120, events, timeline, finished, bad, refused} = planner.replay(day, plan, {trace:true})
    const {net, db, phase, period} = plan
    const load = simulate(events, {net, db, phase, period, seconds:180, batch:2 * period})
    if (load.finished !== finished || load.refused !== refused || load.rows[119].stock !== at120 ||
        timeline.some((row,t) => Object.keys(row).some(k => row[k] !== load.rows[t][k])))
      throw Error('replay and downstream queue observations disagree')
    return {front, end, bad, refused, at120, peakDb:load.peakDb}
  }
  const windows = probes.map(day => {
    if (day.context !== 'reply' || !day.tasks.length || day.tasks.some(t => t.t >= 120))
      throw RangeError('expected a reply observation window')
    const a = replay(day, fixed), b = replay(day, joint)
    return {users:day.tasks.length, fixed:a, joint:b,
            deltaSeconds:a.bad || b.bad ? null : b.end - a.end}
  })
  return {fixed, joint, windows}
}

// Only the two candidate view names are shared with the queue exercise.
export function syntheticTrials({fixed, joint}) {
  const task = 'reply', device = 'mobile'
  const candidates = [fixed, joint].map(({view}) => ({id:view, version:1, tags:[task,device]}))
  const events = []
  for (const [index,{id:view,version}] of candidates.entries()) {
    for (let i=0; i<3; i++) {
      const base = {schema:1, trial:view+i, selector:'research', task, device, view, version}
      events.push({...base, kind:'start', ms:0})
      if (index && !i) events.push({...base, kind:'wrong', ms:1000})
      events.push({...base, kind:'finish', ms:(index ? 4000 : 5000) + i*100})
    }
  }
  const {stats, invalid} = behavior(events)
  const candidate = selectors.find(x => x.id === 'insight').choose({stats,task,device,candidates})
  return {stats, invalid, candidate}
}

// Independent arithmetic check on known first-action outcomes, not the queue p95.
export function syntheticDays() {
  const baseline = {context:'reply', forecast:10, early:100, cutoff:11, lastDay:0}
  const days = Array.from({length:32}, (_,i) => {
    const assignment = i % 2 ? [0,1] : [1,0]
    const events = assignment.map((arm,id) => ({id, seconds:(arm ? 10 : 13) + (i % 4 < 2 ? 1 : -1)}))
    return {id:i+1, context:'reply', cutoff:11, assignment, events}
  })
  // Test flags only: no users were assigned and no causal effect was measured.
  return {baseline, randomized:true, isolated:true, plannedDays:32, days}
}

export function firstActions({days, ...design}) {
  const pairs = days.map(({id, context, cutoff, assignment, events}) =>
    ({id, context, cutoff, ...summarize(assignment, events, cutoff)}))
  return diagnose({...design, days:pairs})
}

if (import.meta.main) {
  if (process.argv[2] === '--receipts') {
    let receipts
    try { receipts = receiptSummary(JSON.parse(readFileSync(0, 'utf8'))) }
    catch { throw TypeError('expected an anonymized JSON array on stdin') }
    console.log(JSON.stringify({receipts}, null, 2))
  } else if (process.argv.length === 2) {
    const arrival = compareWindows(syntheticWindows())
    const synthetic = {arrival, behavior:arrival && syntheticTrials(arrival), firstAction:firstActions(syntheticDays())}
    console.log(JSON.stringify({synthetic}, null, 2))
  } else throw TypeError('usage: insight_pilot.mjs [--receipts]')
}
