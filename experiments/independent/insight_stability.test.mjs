import test from 'node:test'
import assert from 'node:assert/strict'
import {createPlanner} from '../../modules/insight/joint.mjs'
import geometry from '../../modules/insight/geometry.example.json' with {type:'json'}
import {syntheticWindows} from './insight_pilot.mjs'

import {study, holdout} from './insight_stability.mjs'
import {audit} from './insight_probe.mjs'
import {rollingDrain} from '../../modules/insight/rolling.mjs'
import result from './stability.json' with {type:'json'}

const planner=createPlanner(geometry)
const {probes}=syntheticWindows()

test('a drain policy can defer every job without hiding unfinished work', () => {
  const r=planner.replay(probes[0],planner.fixed,{drain:()=>0})
  assert.deepEqual([r.writes,r.finished,r.bad,r.end], [54,0,54,null])
})

test('only committed jobs are eligible and DB slots cannot be overdrawn', () => {
  for (const invalid of [-1,0.5,100]) {
    assert.throws(()=>planner.replay(probes[0],planner.fixed,{drain:()=>invalid}), /drain count/)
  }
  assert.throws(()=>planner.replay(probes[0],planner.fixed,{drain:()=>0,schedule:()=>planner.fixed}),/policy/)
  const observed = []
  planner.replay(probes[0],planner.fixed,{drain:(t,n,db)=>{
    observed.push([t,n])
    return Math.min(n,db)
  }})
  assert.deepEqual(observed.slice(0,3),[[17,3],[18,3],[19,3]])
})

test('the first timer is not postponed and the rolling budget recovers in exact portions', () => {
  assert.throws(()=>rollingDrain(0), /wait/)
  const next = rollingDrain(3)
  assert.deepEqual([next(1,1,18),next(2,9,18),next(3,23,18)], [0,0,18])
  assert.deepEqual([4,5,6,21,22,23,24,25].map(t=>next(t,40,18)),[18,4,0,0,0,18,18,4])
  assert.equal(rollingDrain(3)(1,1,18),0)
})

test('a one-second phase adjustment moves the cliff instead of eliminating it', () => {
  const {old,ablation:a,methods} = result
  assert.deepEqual(old.map(x=>x.batch18), [9,6])
  assert.deepEqual(old.map(x=>x.sameSecond), [0,18])
  assert.deepEqual(old.map(x=>x.maxDbWait+x.maxNetWait), [0,0])
  assert.deepEqual(a.focus18,[8,25])
  assert.deepEqual(a.joint,a.focus18)
  assert.deepEqual(a.focus0,a.fixed)
  assert.deepEqual(a.grace,[9,8])
  const day = {tasks:probes[1].tasks.map(x=>({...x,t:x.t+1}))}
  assert.equal(planner.replay(day,{...methods.joint,phase:19}).end,25)
})

test('an independent scan of all sliding windows checks conservation and the 40-job cap', () => {
  const p = result.methods.rolling
  for (const day of Object.values(holdout()).flat()) {
    assert.ok(day.tasks.every(x=>x.t>=0 && x.t<120))
    const r = planner.replay(day,p,{trace:true,drain:rollingDrain(p.wait)})
    assert.equal(r.finished+r.timeline.at(-1).stock,r.writes)
    for (let i=0;i<r.timeline.length;i++) {
      assert.ok(r.timeline.slice(i,i+20).reduce((n,x)=>n+x.drained,0)<=40)
      assert.ok(r.timeline[i].drained<=p.db)
    }
  }
})

test('stable tails trade some best cases and DB activity for fewer late responses', () => {
  assert.deepEqual(study(),result)
  for (const p of Object.values(result.methods)) assert.equal(p.net+p.db,36)
  const {phase,jitter,overload} = result.holdout
  assert.equal(result.methods.rolling.view,'grid')
  assert.equal(result.calibration.wait,3)
  assert.deepEqual(phase.stats.rolling.end,[9,9])
  assert.equal(phase.paired.joint.slower,1)
  assert.equal(jitter.paired.joint.faster,128)
  assert.ok(jitter.stats.rolling.busySeconds>jitter.stats.joint.busySeconds)
  assert.ok(jitter.stats.rolling.busySeconds<jitter.stats.immediate.busySeconds)
  assert.equal(overload.stats.rolling.bad,40)
  assert.equal(overload.stats.rolling.pooled,null)
  assert.deepEqual(overload.paired,{})
})

test('volume-only forecast and mixed read/write traffic use fixed plans', () => {
  const x = audit()
  assert.deepEqual([x.joint.errorP95, x.five.errorP95, x.rolling.errorP95], [17,6,4])
  assert.deepEqual([x.joint.mixedP95, x.five.mixedP95, x.rolling.mixedP95], [25,11,10])
  for (const [key, record] of Object.entries(x))
    assert.equal(record.batches, result.holdout.jitter.stats[key].busySeconds)
  assert.ok(x.immediate.rollingVersusThis.slower > 0)
})
