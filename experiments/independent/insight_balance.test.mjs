import test from 'node:test'
import assert from 'node:assert/strict'
import {createPlanner} from '../../modules/insight/joint.mjs'
import {rollingDrain} from '../../modules/insight/rolling.mjs'
import {balance,fitVolume} from '../../modules/insight/balance.mjs'
import {p95} from '../../modules/insight/load.mjs'
import {diagnose} from './pressure_causes.mjs'
import {study} from './insight_balance.mjs'
import {holdout} from './insight_stability.mjs'
import geometry from '../../modules/insight/geometry.example.json' with {type:'json'}
import old from './stability.json' with {type:'json'}

const planner=createPlanner(geometry), plan=old.methods.rolling
const {overload:[burst]}=holdout()
const run=(day,options)=>planner.replay(day,plan,{trace:true,horizon:300,drain:rollingDrain(3),...options})

test('use only the already observed DB queue and conserve the 36 shared slots',()=>{
  const r=run(burst,{share:9})
  assert.equal(r.front,26)
  for(const [i,row] of r.timeline.entries()) {
    const previous=i?r.timeline[i-1].dbWait:0
    assert.equal(row.shift,Math.min(9,Math.floor(previous/2)))
    assert.ok(row.drained<=plan.db+row.shift)
  }
  for(const share of [-1,1.5,10]) assert.throws(()=>run(burst,{share}),RangeError)
})

test('no future inputs or extension of the deadline can change choices already made',()=>{
  for(const profile of ['variable','opening','repeated']) for(const capacity of [40,42]) {
    const policy=()=>balance({shared:true,profile,capacity})
    const full=run(burst,policy())
    assert.deepEqual(run({tasks:burst.tasks.filter(x=>x.t<70)},policy()).timeline.slice(0,70),
      full.timeline.slice(0,70))
    const short=run(burst,{...policy(),horizon:180})
    assert.deepEqual(short.timeline,full.timeline.slice(0,180))
    assert.equal(short.bad,full.delays.filter((dt,i)=>burst.tasks[i].t+dt>=180).length)
    assert.equal(full.events.length,2160)
    assert.equal(full.finished,360)
    assert.equal(full.refused,0)
    assert.equal(full.end,p95(full.delays))
  }
  assert.deepEqual(run(burst,balance()),run(burst))
  assert.throws(()=>balance({profile:'automatic'}),RangeError)
  assert.throws(()=>balance({shared:1}),RangeError)
  assert.throws(()=>balance({capacity:0}),RangeError)
})

test('profile-specific history rejects incomplete calibration and unknown sizes stay unknown',()=>{
  const data=[9,18,11].map(end=>({volume:100,end,bad:0}))
  const fit=fitVolume(data)
  data[0].end=99
  assert.equal(fit(100),11)
  assert.equal(fit(101),null)
  assert.throws(()=>fitVolume([{volume:100,bad:1,end:5}]),RangeError)
  assert.throws(()=>fitVolume([{volume:10,bad:0,end:null}]),RangeError)
})

test('reproduce the two missed deadlines, release shape and DB isolation',()=>{
  const result=diagnose()
  assert.equal(result.capacity.fixed.left40,507)
  assert.equal(result.capacity.fixed.front.worse,34)
  assert.equal(result.capacity.fifo.left40,439)
})

test('separate the 5% increase from scheduling and retain the counterexamples',()=>{
  const r=study()
  assert.deepEqual(r.burst.opening,{left:22,front:28,p95:71,last:185,commits:27})
  assert.deepEqual(r.burst.repeat42,{left:0,front:35,p95:67,last:179,commits:27})
  assert.equal(r.changing.previous.front.worse,52)
  assert.equal(r.changing.previous.left.worse,2)
  assert.equal(r.changing.pool.front.worse,0)
  assert.equal(r.changing.pool.last.worse,0)
  assert.equal(r.reserved.fixed.left.sum,5508)
  assert.equal(r.reserved.pool42.left.sum,2735)
  assert.equal(r.reserved.pool42.last.worse,0)
  assert.equal(r.widerPool.front.worse,157)
  assert.equal(r.finalSpeed.pool42.last.worse,8)
  assert.ok(r.finalAccuracy.pool42.mae<r.finalAccuracy.fixed.mae)
  assert.equal(r.finalAccuracy.pool42.count,62208)
})
