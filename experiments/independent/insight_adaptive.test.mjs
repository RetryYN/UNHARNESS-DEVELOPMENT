import {test} from 'node:test'
import assert from 'node:assert/strict'
import {createPlanner} from '../../modules/insight/joint.mjs'
import {adaptive} from '../../modules/insight/adaptive.mjs'
import {rollingDrain} from '../../modules/insight/rolling.mjs'
import geometry from '../../modules/insight/geometry.example.json' with {type:'json'}
import {holdout} from './insight_stability.mjs'
import {study} from './insight_adaptive.mjs'
import expectedStudy from './adaptive.json' with {type:'json'}
import old from './stability.json' with {type:'json'}

const planner=createPlanner(geometry), plan=old.methods.rolling
const replay=(day,opts)=>planner.replay(day,plan,{trace:true,...opts})
const day=holdout().overload[0]
test('same requests, no capacity reset, no truncation or new deadline',()=>{
  const reference=replay(day,{drain:rollingDrain(3)})
  assert.equal(reference.bad,40)
  for(const [mode,expected] of [['fifo',13],['deferRefresh',10]]) {
    const run=replay(day,adaptive({mode}))
    assert.equal(run.bad,expected)
    assert.deepEqual(run.blocks,reference.blocks)
    assert.equal(run.refused,0)
    assert.equal(run.events.length,day.tasks.length*6)
    assert.equal(run.timeline.length,180)
    assert.equal(run.writes,360)
    assert.equal(run.finished+run.pending,360)
    assert.equal(run.timeline.at(-1).stock,expected)
    assert.equal(run.timeline[19].drained+run.timeline[18].drained+run.timeline[17].drained,mode==='fifo'?27:30)
    for(let i=0;i<180;i++) assert.ok(run.timeline.slice(i,i+20).reduce((s,x)=>s+x.drained,0)<=40)
  }
})

test('countdown responds to load, independent of later arrivals',()=>{
  const normal=adaptive()
  assert.equal(normal.drain(1,2,18),0)
  assert.equal(normal.drain(2,12,18),12)
  assert.equal(normal.drain(3,18,18),18)
  assert.equal(normal.drain(4,1,18),0)
  assert.equal(normal.drain(5,2,18),0)
  assert.equal(normal.drain(6,3,18),3)
  assert.equal(normal.drain(7,18,18),7)
  assert.equal(normal.drain(20,18,18),0)
  assert.equal(normal.drain(22,18,18),12)
  const eco=adaptive({eco:true})
  assert.deepEqual([1,2,3,4].map(t=>eco.drain(t,2,18)),[0,0,0,2])
})

test('no future information, same capacity history when observing overtime',()=>{
  for(const mode of ['fifo','deferRefresh']) {
    const r=replay(day,adaptive({mode}))
    const later=replay(day,{...adaptive({mode}),horizon:300})
    assert.deepEqual(later.timeline.slice(0,180),r.timeline)
    assert.equal(later.bad,0)
    assert.equal(later.finished,360)
    assert.equal(later.timeline.filter(x=>x.drained).length,28)
    const prefix=replay({tasks:day.tasks.filter(t=>t.t<70)},adaptive({mode}))
    assert.deepEqual(r.timeline.slice(0,70),prefix.timeline.slice(0,70))
    const larger=[41,42].map(capacity=>replay(day,adaptive({mode,capacity})).bad)
    assert.deepEqual(larger,mode==='fifo'?[5,0]:[2,0])
  }
})

test('no special admission for short bursts of mixed traffic or unknown geometry',()=>{
  const mixed={tasks:day.tasks.map((x,i)=>({...x,reply:i%3!==0}))}
  const r=replay(mixed,adaptive({mode:'deferRefresh'}))
  assert.equal(r.bad,0)
  assert.ok(r.timeline.every(row=>row.held===0))
  const custom=createPlanner(geometry.map(x=>({...x,send:['read','write','read']})))
  const alt=custom.replay(day,plan,{trace:true,...adaptive()})
  assert.ok(alt.timeline.every(row=>row.held===0))
  const noRoom=replay(day,{...adaptive(),limit:0})
  assert.equal(noRoom.bad,360)
  assert.equal(noRoom.refused,360)
  assert.equal(noRoom.finished,0)
})

test('invalid options fail before simulating a different workload',()=>{
  for(const opts of [{mode:'none'},{capacity:0},{deadline:1.5},{eco:'yes'}])
    assert.throws(()=>adaptive(opts),RangeError)
  assert.throws(()=>replay(day,{admit(){}}),TypeError)
  assert.throws(()=>replay(day,{...adaptive(),horizon:179}),RangeError)
  assert.throws(()=>replay(day,{...adaptive(),admit:()=>({starts:-1,pause:true})}),RangeError)
})

test('paired results include slow cases, held-out seeds and overload failures',()=>{
  const result=study()
  assert.deepEqual(result,expectedStudy)
  const v=result.validation
  assert.equal(v.fifo.tasks,62208)
  assert.equal(v.fifo.p95,v.fixed3.p95)
  assert.ok(v.fifo.mae<=v.fixed3.mae)
  assert.ok(v.eco.commits<v.fifo.commits && v.eco.slower>v.fifo.slower)
  for(const mode of ['fifo','deferRefresh']) {
    assert.ok(result.phaseLeft[mode].every((n,i)=>n<=result.phaseLeft.fixed3[i]))
    assert.ok(result.variable[mode].worse>0)
  }
})
