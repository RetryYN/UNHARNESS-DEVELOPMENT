// CPU and deadlines are separate measurements. Profiles are fixed before replay.
import assert from 'node:assert/strict'
import {createPlanner} from '../../modules/insight/joint.mjs'
import {balance,fitVolume} from '../../modules/insight/balance.mjs'
import {p95} from '../../modules/insight/load.mjs'
import geometry from '../../modules/insight/geometry.example.json' with {type:'json'}
import old from './stability.json' with {type:'json'}
import {holdout,wave} from './insight_stability.mjs'
import {forecast,mixed} from './insight_probe.mjs'
import {variableDays} from './insight_adaptive.mjs'

const planner=createPlanner(geometry), plan=old.methods.rolling
const presets={
  fixed:[40,false],fixed42:[42,false],previous:[40,false,'repeated'],
  pool:[40,true],pool42:[42,true],quick:[40,true,'variable',true],quick42:[42,true,'variable',true],
  opening:[40,true,'opening'],opening42:[42,true,'opening'],
  repeat:[40,true,'repeated'],repeat42:[42,true,'repeated']
}
const variable=['fixed','fixed42','previous','pool','pool42','quick','quick42']
const names=Object.keys(presets)
const entries=(keys,f)=>Object.fromEntries(keys.map(k=>[k,f(k)]))
const sum=xs=>xs.reduce((a,b)=>a+b,0)
const round=x=>+x.toFixed(4)
const average=xs=>round(sum(xs)/xs.length)
function replay(day,key,trace=true,horizon=300) {
  const [capacity,shared,profile,quick]=presets[key]
  return planner.replay(day,plan,{...balance({capacity,shared,profile,quick}),trace,horizon})
}
function sample(day,key) {
  const r=replay(day,key)
  assert.equal(r.bad,0)
  assert.equal(r.finished,day.tasks.filter(x=>x.reply).length)
  const times=r.delays.map((dt,i)=>day.tasks[i].t+dt)
  const batches=r.timeline.map(x=>x.drained)
  let occupied=0
  for(let t=0;t<batches.length;t++) {
    occupied+=batches[t]-(batches[t-20]||0)
    assert.ok(occupied<=presets[key][0])
  }
  return {left:times.filter(t=>t>=180).length,front:r.front,p95:r.end,
    last:Math.max(...times),commits:batches.filter(Boolean).length}
}

function compare(days,keys=variable,reference='fixed') {
  const ref=days.map(d=>sample(d,reference))
  return entries(keys,k=>{
    const all=k===reference?ref:days.map(d=>sample(d,k))
    return entries(Object.keys(all[0]),metric=>{
      const values=all.map(x=>x[metric])
      const diff=values.map((x,i)=>x-ref[i][metric])
      return {sum:sum(values),better:diff.filter(x=>x<0).length,
        worse:diff.filter(x=>x>0).length,maxIncrease:Math.max(0,...diff)}
    })
  })
}
const regular=seeds=>seeds.flatMap(seed=>holdout(seed).jitter)
const calibration=regular([731,20261224,24689,678,1717])
function accuracy(days,key) {
  const fit=fitVolume(calibration.map(d=>{
    const {end,bad}=replay(d,key,false,180)
    return {volume:d.tasks.length,end,bad}
  }))
  const frozen=new Map([...new Set(days.map(d=>d.tasks.length))].map(n=>
    [n,replay(forecast(n/6),key,false,180).end]))
  const rows=days.map(d=>replay(d,key,true,180))
  assert.ok(rows.every(r=>!r.bad))
  const errors=forecast=>rows.map((r,i)=>{
    const y=forecast(days[i].tasks.length)
    assert.ok(Number.isFinite(y))
    return Math.abs(y-r.end)
  })
  const delays=rows.flatMap(r=>r.delays).sort((a,b)=>a-b)
  const err=errors(fit)
  return {count:delays.length,p95:p95(delays),p99:delays[Math.ceil(.99*delays.length)-1],
    oldMae:average(errors(n=>frozen.get(n))),mae:average(err),errorP95:p95(err)}
}

export function study() {
  const burst=holdout().overload[0]
  const prior=regular([12893,39220,718261,100076])
  const unseen=regular([3181,7951,517933,963744])
  const different=[21991,51693,91019,540193].flatMap(seed=>variableDays(seed))
  const reserved=[803677,814711,753017,886339,901651,910361,912991,973691].flatMap(seed=>variableDays(seed))
  const final=regular([83077,142495,187233,593205])
  const phases=Array.from({length:18},(_,i)=>wave(60,i))
  return {
    burst:entries(names,k=>sample(burst,k)),
    changing:compare(variableDays()),unseen:compare(different),
    reserved:compare(reserved),
    widerPool:compare(reserved,['pool42'],'pool').pool42,
    widerRegular:compare(final,['pool42'],'pool').pool42,
    finalAccuracy:entries(variable,k=>accuracy(final,k)),finalSpeed:compare(final),
    phases:compare(phases,names),mixed:compare(mixed()),
    priorAccuracy:entries(variable,k=>accuracy(prior,k)),
    unseenAccuracy:entries(variable,k=>accuracy(unseen,k)),
    ordinary:compare(unseen)
  }
}

// Identical work per comparison, including late completions. No trace serialization timed.
const cohorts=()=>({normal:holdout().jitter,changing:variableDays(),
  burst:Array(43).fill(holdout().overload[0])})
const timed=(name)=>name==='burst'?names:variable
export function orders() {
  const sets=cohorts()
  return entries(Object.keys(sets),name=>entries(timed(name),k=>sets[name].flatMap(d=>{
    const r=replay(d,k)
    assert.equal(r.bad,0)
    return r.timeline.map(x=>x.drained).filter(Boolean)
  })))
}
function cpu() {
  const sets=cohorts()
  return entries(Object.keys(sets),name=>{
    const keys=timed(name), samples=entries(keys,()=>[])
    const rounds=keys.length*(keys.length===7?5:3)
    for(let i=-keys.length;i<rounds;i++) for(let j=0;j<keys.length;j++) {
      const k=keys[(i+j+keys.length)%keys.length]
      const start=process.cpuUsage()
      let n=0
      for(const d of sets[name]) n+=replay(d,k,false).finished
      const {user,system}=process.cpuUsage(start)
      assert.equal(n,sum(sets[name].map(d=>d.tasks.length)))
      if(i>=0) samples[k].push((user+system)/1000)
    }
    return {rounds,ms:entries(keys,k=>{
      const s=samples[k].sort((a,b)=>a-b)
      return {median:round(s[rounds>>1]),p95:p95(s)}
    })}
  })
}
if(import.meta.main) console.log(JSON.stringify(process.argv[2]==='--batches'?orders():
  process.argv[2]==='--cpu'?cpu():study(),null,2))
