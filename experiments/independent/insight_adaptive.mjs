// Offline comparison. Predictions see only the volume and the frozen historical shape.
import {createPlanner} from '../../modules/insight/joint.mjs'
import {rollingDrain} from '../../modules/insight/rolling.mjs'
import {adaptive} from '../../modules/insight/adaptive.mjs'
import geometry from '../../modules/insight/geometry.example.json' with {type:'json'}
import {holdout,wave} from './insight_stability.mjs'
import {forecast,mixed} from './insight_probe.mjs'
import old from './stability.json' with {type:'json'}

const planner=createPlanner(geometry), plan=old.methods.rolling
const names=['fixed3','batchOnly','fifo','eco','deferRefresh']
const byMode=f=>Object.fromEntries(names.map(k=>[k,f(k)]))
const sum=xs=>xs.reduce((a,b)=>a+b,0)
const quantile=(xs,p=.95)=>xs.toSorted((a,b)=>a-b)[Math.ceil(xs.length*p)-1]
const round=x=>Number(x.toFixed(3))
function run(day,mode,capacity=40,horizon=180,trace=true) {
  const policy=mode==='fixed3'?{drain:rollingDrain(3)}:adaptive({mode:mode==='eco'?'fifo':mode,capacity,eco:mode==='eco'})
  return planner.replay(day,plan,{...policy,horizon,trace})
}
function completed(day,mode,trace=true) {
  const r=run(day,mode,40,180,trace)
  if(r.bad || r.finished!==day.tasks.filter(u=>u.reply).length) throw Error('incomplete')
  return r
}
const batches=r=>r.timeline.filter(x=>x.drained).map(x=>x.drained)

// Per comparison only. Plan, method, geometry, capacity and shape are constant.
// Never share realised observations, live controllers or an actual queue.
function predictVolume(mode,cache) {
  const seen=new Map()
  return n=>{
    if(cache && seen.has(n)) return seen.get(n)
    const value=completed(forecast(n),mode,false).end
    if(cache) seen.set(n,value)
    return value
  }
}

function compare(days,knownVolume=true) {
  const reference=days.map(d=>completed(d,'fixed3').end)
  return byMode(mode=>{
    const predict=predictVolume(mode,true)
    const predicted=knownVolume?days.map(d=>predict(d.tasks.length/6)):null
    const rows=days.map(d=>completed(d,mode))
    const all=rows.flatMap(r=>r.delays)
    const delta=rows.map((r,i)=>r.end-reference[i])
    const error=predicted?.map((x,i)=>Math.abs(x-rows[i].end))
    return {windows:days.length,tasks:all.length,p95:quantile(all),p99:quantile(all,.99),
      ...(error?{mae:round(sum(error)/error.length),errorP95:quantile(error)}:{}),
      commits:sum(rows.map(r=>batches(r).length)),
      faster:delta.filter(x=>x<0).length,slower:delta.filter(x=>x>0).length,worst:Math.max(...delta)}
  })
}

function pressure(day,mode,capacity) {
  const r=run(day,mode,capacity)
  const extended=run(day,mode,capacity,300)
  if(extended.bad || extended.finished!==day.tasks.length || r.refused) throw Error('loss')
  const last=extended.timeline.findLastIndex(x=>x.drained)
  const peak=Math.max(...extended.timeline.map((_,i)=>sum(extended.timeline.slice(i,i+20).map(x=>x.drained))))
  if(peak>capacity) throw Error('capacity')
  return {left:r.bad,peak,commits:batches(extended).length,lastDrain:last,
    lastComplete:Math.max(...extended.delays.map((d,i)=>d+day.tasks[i].t)),
    frontP95:extended.front,allP95:extended.end,peakHeld:Math.max(...r.timeline.map(x=>x.held||0))}
}
// Unequal waves, changing gaps and start phases. No volume assumed by the controller.
export function variableDays(seed=243864) {
  const next=n=>Math.floor(n*((seed=(Math.imul(seed,1664525)+1013904223)>>>0)/2**32))
  return Array.from({length:128},()=>({tasks:Array.from({length:6},(_,i)=>{
    const d=wave([12,24,39,54,60,66,72][next(7)],next(18),1)
    return d.tasks.map(u=>({...u,t:u.t+20*i}))
  }).flat()}))
}
function variableLoad() {
  const days=variableDays()
  const rows=byMode(k=>days.map(day=>pressure(day,k,40)))
  return byMode(k=>{
    const delta=rows[k].map((x,i)=>x.left-rows.fixed3[i].left)
    return {total:sum(rows[k].map(x=>x.left)),improve:delta.filter(x=>x<0).length,
      worse:delta.filter(x=>x>0).length,worst:Math.max(...delta),
      screenSlower:rows[k].filter((x,i)=>x.frontP95>rows.fixed3[i].frontP95).length}
  })
}

export function study() {
  const {jitter,overload}=holdout()
  // Keep earlier cohorts for comparison. Reserve a final set after selecting the latency policy.
  const fresh=[20261224,24689,678,1717].flatMap(seed=>holdout(seed).jitter)
  const validation=[12893,39220,718261,100076].flatMap(seed=>holdout(seed).jitter)
  const other=mixed()
  const phases=Array.from({length:18},(_,i)=>wave(60,i))
  const phaseLeft=byMode(k=>phases.map(d=>pressure(d,k,40).left))
  return {original:compare(jitter),fresh:compare(fresh),validation:compare(validation),mixed:compare(other,false),
    pressure:byMode(mode=>pressure(overload[0],mode,40)),
    wider:Object.fromEntries(['fifo','deferRefresh'].map(k=>[k,[41,42].map(c=>pressure(overload[0],k,c))])),
    phaseLeft,variable:variableLoad()}
}

function pressureCpu() {
  const day=holdout().overload[0], times=byMode(()=>[])
  for(let i=-5;i<30;i++) for(let j=0;j<names.length;j++) {
    const mode=names[(i+j+names.length)%names.length]
    const start=process.cpuUsage()
    for(let rep=0;rep<43;rep++) {
      const r=run(day,mode,40,300,false)
      if(r.bad || r.finished!==360) throw Error('pressure truncated')
    }
    const {user,system}=process.cpuUsage(start)
    if(i>=0) times[mode].push((user+system)/1000)
  }
  return byMode(k=>round((quantile(times[k],.5)+quantile(times[k],.5+1/30))/2))
}

export function costs() {
  const days=holdout().jitter
  const trials=[['fixed3',false],['fixed3',true],['fifo',false],['fifo',true],['eco',true]]
  const rounds=30
  const times=trials.map(()=>[])
  const checks=trials.map(()=>0)
  for(let i=-trials.length;i<rounds;i++) for(let j=0;j<trials.length;j++) {
    const k=(i+j+trials.length)%trials.length, [mode,cache]=trials[k]
    const start=process.cpuUsage()
    const predict=predictVolume(mode,cache)
    let checksum=0
    for(const d of days) {
      const y=predict(d.tasks.length/6)
      checksum+=Math.abs(completed(d,mode,false).end-y)
    }
    const {user,system}=process.cpuUsage(start)
    if(i>=0) {
      times[k].push((user+system)/1000)
      checks[k]+=checksum
    }
  }
  if(checks[0]!==checks[1] || checks[2]!==checks[3]) throw Error('forecast cache mismatch')
  return {node:process.version,rounds,pressureReplayMs:pressureCpu(),results:trials.map(([mode,cache],i)=>({
    mode,cache,checksum:checks[i],medianMs:round((quantile(times[i],.5)+quantile(times[i],.5+1/rounds))/2),
    p95Ms:round(quantile(times[i]))}))}
}
export function orders(pressureTest=false) {
  return byMode(mode=>{
    if(!pressureTest) return holdout().jitter.flatMap(d=>batches(completed(d,mode)))
    const r=run(holdout().overload[0],mode,40,300)
    if(r.bad || r.finished!==360) throw Error('pressure truncated')
    return batches(r)
  })
}
if(import.meta.main) {
  const flag=process.argv[2]
  const data=flag==='--batches'?orders(process.argv[3]==='--pressure'):
    flag==='--cpu'?costs():study()
  console.log(JSON.stringify(data,null,2))
}
