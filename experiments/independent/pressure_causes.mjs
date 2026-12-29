// Reproduce the changing-load counterexamples. Indices start at 0.
// Admission times are frozen for diagnosis only, never supplied to a live policy.
import assert from 'node:assert/strict'
import {createPlanner} from '../../modules/insight/joint.mjs'
import {rollingDrain} from '../../modules/insight/rolling.mjs'
import {adaptive} from '../../modules/insight/adaptive.mjs'
import geometry from '../../modules/insight/geometry.example.json' with {type:'json'}
import old from './stability.json' with {type:'json'}
import {variableDays} from './insight_adaptive.mjs'

const planner=createPlanner(geometry)
const sum=values=>values.reduce((a,b)=>a+b,0)

function replay(day,capacity,policy,isolated=false) {
  const size=day.tasks.length
  const r=planner.replay(day,old.methods.rolling,{...policy,trace:true,
    horizon:isolated?500:300, limit:isolated?size:200})
  assert.equal(r.bad,0)
  assert.equal(r.finished,size)
  assert.equal(r.events.length,6*size)
  const held=r.timeline.slice(0,180).map(x=>x.held||0)
  if(isolated) {
    // Diagnostic only. Ensure all foreground calls finish before draining.
    const q=r.timeline[199]
    assert.ok(r.events.every(x=>x.t<200) && !q.dbWait && !q.netWait && q.stock===size)
    return {front:r.front,held}
  }
  const done=r.delays.map((dt,i)=>dt+day.tasks[i].t)
  const left=done.filter(t=>t>=180).length
  const drains=r.timeline.map(x=>x.drained)
  let count=0
  for(let t=0;t<drains.length;t++) {
    count+=drains[t]-(drains[t-20]||0)
    assert.ok(count<=capacity)
  }
  const blocks=Array.from({length:9},(_,i)=>sum(drains.slice(i*20,i*20+20)))
  assert.equal(size-sum(blocks),left)
  return {left,blocks,front:r.front,last:Math.max(...done),held}
}

function paired(day,capacity) {
  const slots=new Map()
  const controller=adaptive({capacity})
  const fixed=replay(day,capacity,{drain:rollingDrain(3,capacity)})
  const fifo=replay(day,capacity,{drain:controller.drain,admit:(...args)=>{
    const x=controller.admit(...args)
    if(x) slots.set(args[0],x)
    return x
  }})
  if(capacity===42) return {fixed,fifo}
  const admit=t=>slots.get(t)
  const batch=replay(day,capacity,adaptive({mode:'batchOnly',capacity}))
  const split=replay(day,capacity,{admit,drain:rollingDrain(3,capacity)})
  assert.deepEqual(split.held,fifo.held)
  const result={fixed,fifo,batch,split}
  if(fifo.front>fixed.front) {
    // Compare the same first requests with and without holds. Remove competition
    // for DB slots in both arms. Do not use these runs to score completion.
    const isolate=gate=>{
      const take=rollingDrain(1,capacity)
      return replay(day,capacity,{admit:gate,drain:(t,...args)=>t<200?0:take(t,...args)},true)
    }
    const alone=isolate(admit)
    assert.deepEqual(alone.held,fifo.held)
    result.screenDeltaWithoutDrains=alone.front-isolate().front
  }
  return result
}

export function diagnose() {
  const days=variableDays(243864)
  const rows=days.map(day=>paired(day,40)), wider=days.map(day=>paired(day,42))
  const late=rows.flatMap((r,i)=>r.fifo.left>r.fixed.left?[i]:[])
  const slow=rows.filter(r=>r.fifo.front>r.fixed.front)
  assert.deepEqual(late,[26,88])
  assert.equal(slow.length,52)
  const compare=mode=>{
    const metric=k=>{
      const delta=wider.map((r,i)=>r[mode][k]-rows[i][mode][k])
      return {improve:delta.filter(x=>x<0).length,worse:delta.filter(x=>x>0).length,
        worst:Math.max(...delta)}
    }
    return {left40:sum(rows.map(r=>r[mode].left)),left42:sum(wider.map(r=>r[mode].left)),
      left:metric('left'),front:metric('front'),last:metric('last')}
  }
  const details=late.map(i=>{
    const brief=({held,...stats})=>stats
    const r=rows[i]
    return {index:i,requests:days[i].tasks.length,firstHeld:r.fifo.held.findIndex(n=>n>0),
      fixed:brief(r.fixed),waitOnly:brief(r.batch),splitFixedWait:brief(r.split),fifo:brief(r.fifo),
      fixed42:brief(wider[i].fixed),fifo42:brief(wider[i].fifo)}
  })
  return {windows:rows.length,details,screen:{worse:slow.length,
    stillWorseWithFixedWait:slow.filter(r=>r.split.front>r.fixed.front).length,
    stillWorseWithWaitOnly:slow.filter(r=>r.batch.front>r.fixed.front).length,
    bothDrainsDelayed:{worse:slow.filter(r=>r.screenDeltaWithoutDrains>0).length,
      same:slow.filter(r=>r.screenDeltaWithoutDrains===0).length}},
    capacity:{fixed:compare('fixed'),fifo:compare('fifo')}}
}

if(import.meta.main) console.log(JSON.stringify(diagnose(),null,2))
