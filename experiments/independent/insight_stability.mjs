// Offline reproduction. Calibration and holdout days never share observations.
import {createPlanner, predict} from '../../modules/insight/joint.mjs'
import {simulate, p95} from '../../modules/insight/load.mjs'
import {rollingDrain} from '../../modules/insight/rolling.mjs'
import geometry from '../../modules/insight/geometry.example.json' with {type:'json'}
import {syntheticWindows, syntheticTrials} from './insight_pilot.mjs'

const planner = createPlanner(geometry)
const max = xs => Math.max(...xs)
const sum = xs => xs.reduce((a,b) => a+b, 0)
const entries = (obj, f) => Object.fromEntries(Object.entries(obj).map(([k,v]) => [k,f(v)]))
const run = (day, plan) => planner.replay(day, plan,
  {trace:true, drain:plan.wait ? rollingDrain(plan.wait) : undefined})

export function wave(n, phase, waves=6) {
  return {context:'reply', tasks:Array.from({length:n*waves}, (_,i) => ({
    t:20*Math.floor(i/n) + phase + i%n%3, reply:true,
    device:i%3 ? 'narrow' : 'wide', target:'R-04'
  }))}
}

// With the layout fixed, prefer a short worst tail. Limit the cost of splitting
// a burst by counting the seconds spent draining relative to the ideal packed case.
export function calibrate(base) {
  const days = [6,15,24].map(n => wave(n,9))
  const scores = [1,2,3,4,5].map(wait => {
    const rows = days.map(day => run(day, {...base,wait}))
    const extra = rows.map(r => busy(r) - 6*Math.ceil((r.writes/6)/base.db))
    return {wait, bad:sum(rows.map(r=>r.bad)), extra:max(extra), end:rows.map(r=>r.end)}
  })
  const pick = scores.filter(x=>!x.bad && x.extra<=0)
    .sort((a,b)=>max(a.end)-max(b.end) || sum(a.end)-sum(b.end) || a.wait-b.wait)[0]
  return {scores,wait:pick?.wait ?? null}
}
const busy = r => r.timeline.filter(row => row.drained>0).length

export function holdout(seed=731) {
  const rand = span => {
    seed = (Math.imul(1664525,seed) + 1013904223) >>> 0
    return Math.floor((seed/2**32)*span)
  }
  const jitter = [3,9,12,18,21,27,33,39].flatMap(n =>
    Array.from({length:16}, () => {
      const day = wave(n, 0)
      const phase = Array.from({length:6}, () => 4+rand(11))
      day.tasks.forEach((task,i) => {
        task.t += phase[Math.floor(i/n)] + rand(7)-3
        task.device = rand(2) ? 'wide' : 'narrow'
      })
      return day
    }))
  return {phase:Array.from({length:20},(_,i)=>wave(9,i,5)), jitter,
    overload:[wave(60,10)]}
}

function traceBoundary(day, plan) {
  const {net, db, phase, period} = plan
  const r = run(day, plan)
  const q = simulate(r.events,{net,db,phase,period,batch:2*period,seconds:180})
  if (q.rows.some((row,t) => row.drained!==r.timeline[t].drained || row.stock!==r.timeline[t].stock))
    throw Error('independent queue mismatch')
  return {writes:q.rows.slice(0,20).filter(x=>x.write).map(x=>[x.t,x.write]),
    sameSecond:sum(q.rows.filter(x=>x.due).map(x=>x.write)), maxDbWait:q.peakDb, maxNetWait:q.peakNet,
    batch18:q.rows[18].drained, end:r.end,
    delays:Object.fromEntries([...new Set(r.delays)].map(s => [s,r.delays.filter(x=>x===s).length]))}
}

function summarize(rows, plan) {
  const end = rows.map(r=>r.end), bad = sum(rows.map(r=>r.bad))
  const delays = rows.flatMap(r=>r.delays).sort((a,b)=>a-b)
  const q = p => delays[Math.ceil(p*delays.length)-1]
  const peak20 = max(rows.map(r=>{
    let running = 0
    return max(r.timeline.map(({drained},i)=>{
      running += drained - (r.timeline[i-20]?.drained ?? 0)
      return running
    }))
  }))
  if (plan.wait && peak20>40) throw Error('rolling capacity exceeded')
  return {bad,refused:sum(rows.map(r=>r.refused)),pending:sum(rows.map(r=>r.pending)),
    end:bad ? null : [Math.min(...end),max(end)], front:bad ? null : max(rows.map(r=>r.front)),
    pooled:bad ? null : {p95:q(0.95),p99:q(0.99),worst:delays.at(-1)},
    busySeconds:sum(rows.map(busy)), peak20, peakStock:max(rows.map(r=>r.stock))}
}

function compare(days, methods) {
  const runs = entries(methods,p=>days.map(d=>run(d,p)))
  const stats = Object.fromEntries(Object.keys(methods).map(k=>[k,summarize(runs[k],methods[k])]))
  const paired = {}
  for (const key of ['fixed','joint','five']) {
    if (stats[key].bad || stats.rolling.bad) continue
    const delta = runs.rolling.map((r,i)=>r.end-runs[key][i].end)
    paired[key] = {faster:delta.filter(x=>x<0).length, equal:delta.filter(x=>x===0).length,
      slower:delta.filter(x=>x>0).length, worst:max(delta), p95:p95(delta)}
  }
  return {windows:days.length,tasks:sum(days.map(d=>d.tasks.length)),stats,paired}
}

export function study() {
  const {history,probes} = syntheticWindows()
  const {fixed,joint} = predict(planner.train(history),'reply').methods
  const behavior = syntheticTrials({fixed,joint})
  if (behavior.candidate.id !== fixed.view) throw Error('recheck error rate')
  const base = {...fixed,net:joint.net,db:joint.db}
  const calibration = calibrate(base)
  if (!calibration.wait) return {calibration}
  const methods = {fixed,joint,split:base,rollingOriginalSplit:{...fixed,wait:calibration.wait},
    ten:{...base,period:10},five:{...base,period:5},
    immediate:{...base,wait:1},rolling:{...base,wait:calibration.wait}}
  const changes = {fixed,view:{...fixed,view:joint.view},split:base,phase:{...fixed,phase:joint.phase},
    grid18:{...base,phase:joint.phase},focus0:{...base,view:joint.view},
    focus18:{...fixed,view:joint.view,phase:joint.phase},joint,
    ten:methods.ten,five:methods.five,immediate:methods.immediate,rolling:methods.rolling,
    grace:{...joint,phase:19},rollingOriginalSplit:methods.rollingOriginalSplit}
  return {calibration,methods,old:probes.slice(0,2).map(d=>traceBoundary(d,joint)),
    ablation:entries(changes,p=>probes.slice(0,2).map(d=>run(d,p).end)),
    holdout:entries(holdout(),days=>compare(days,methods))}
}
if (import.meta.main) console.log(JSON.stringify(study(),null,2))
