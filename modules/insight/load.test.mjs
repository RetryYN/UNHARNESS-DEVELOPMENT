import assert from 'node:assert/strict'
import test from 'node:test'
import { simulate, example, outlook, p95 } from './load.mjs'

const base = {seconds:120, net:24, db:12, limit:200, period:20, phase:0, batch:40}
const at = (t, pattern) => [...pattern].map(c => ({
  t, kind:c === 'w' ? 'write' : 'read', key:'R-04'
}))
function run(events, overrides) {
  return simulate(events, {...base,...overrides}).rows
}

test('the final tick keeps both queues and never drains the new write immediately', () => {
  const rows = run(at(119,'wrr'), {net:2,db:1,phase:19})
  assert.equal(rows.length,120)
  assert.ok(rows.slice(0,-1).every(r=>r.arrivals+r.read+r.write+r.stock===0))
  const last = rows.at(-1)
  assert.deepEqual([last.t,last.arrivals,last.netWait,last.dbWait,last.write,last.read,
    last.drained,last.stock,last.oldest], [119,3,1,1,1,0,0,1,0])
})

test('both queues preserve input order within a tick and ahead of newer arrivals', () => {
  const rows = run([...at(0,'rwwr'), ...at(1,'w')], {seconds:5,net:2,db:1,batch:0})
  assert.deepEqual(rows.map(r=>[r.netWait,r.dbWait,r.read,r.write,r.oldest]), [
    [2,1,1,0,0], [1,2,0,1,0], [0,2,0,1,1], [0,1,1,0,2], [0,0,0,1,3]
  ])
})

test('saturation rejects only writes, consumes a DB slot and frees space on drain', () => {
  const rows = run([...at(0,'wwrr'), ...at(1,'w')], {seconds:5,db:2,limit:1,period:2,batch:1})
  assert.deepEqual(rows.map(r=>[r.read,r.write,r.rejected,r.dbWait,r.drained,r.stock]), [
    [0,1,1,2,0,1], [2,0,0,1,0,1], [0,1,0,0,1,1], [0,0,0,0,0,1], [0,0,0,0,1,0]
  ])
})

test('a two-tick reservation takes priority up to the next boundary and includes only old stock', () => {
  const rows = run([...at(0,'ww'), ...at(1,'ww'), ...at(2,'wr')], {seconds:7,db:2,period:2,batch:4})
  assert.deepEqual(rows.map(r=>[r.stock,r.running,r.drained,r.dbWait,r.oldest]), [
    [2,0,0,0,0], [4,0,0,0,1], [2,2,2,2,1], [0,0,2,2,0],
    [1,0,0,0,0], [1,0,0,0,1], [0,0,1,0,0]
  ])
})

test('phase and batch size alone change residual stock under identical traffic', () => {
  const events = [...at(0,'www'),...at(1,'ww'),...at(2,'w')]
  const observe = (phase,batch) => run(events,{seconds:6,period:3,phase,batch}).map(r=>r.stock)
  assert.deepEqual(observe(2,0), [3,5,6,6,6,6])
  assert.deepEqual(observe(2,2), [3,5,4,4,4,2])
  assert.deepEqual(observe(0,2), [3,5,6,4,4,4])
  assert.deepEqual(observe(2,8), [3,5,1,1,1,0])
})

test('per-tick conservation, capacity and oldest outstanding age across asymmetric bottlenecks', () => {
  const ticks = Array.from({length:120}, (_,t) => at(t, t%13===0 ? 'wwr'.repeat(20) : 'rwwrw'))
  const input = Object.freeze(ticks.flat().map(e=>Object.freeze(e)))
  for (const options of [base, {...base,net:8,db:20,phase:19}, {...base,db:4,period:7,phase:3,limit:9}]) {
    const {rows} = simulate(input,options)
    assert.equal(rows.length, ticks.length)
    let arrivals=0, completed=0, drained=0, netWait=0
    const writtenAt=[]
    for (const [t,r] of rows.entries()) {
      assert.equal(r.t,t)
      assert.equal(r.arrivals,ticks[t].length)
      arrivals+=r.arrivals
      completed+=r.read+r.write+r.rejected
      netWait=Math.max(0,netWait+r.arrivals-options.net)
      assert.equal(r.netWait,netWait)
      assert.equal(arrivals,completed+r.netWait+r.dbWait)
      assert.ok(r.read+r.write+r.rejected+r.drained<=options.db)
      drained+=r.drained
      assert.ok(drained<=writtenAt.length)
      for (let n=0;n<r.write;n++) writtenAt.push(t)
      assert.equal(r.stock,writtenAt.length-drained)
      assert.ok(r.running>=0 && r.running<=r.stock && r.stock<=options.limit)
      assert.equal(r.oldest,t-(writtenAt[drained]??t))
    }
  }
})

test('invalid event shapes, times and capacity parameters fail explicitly', () => {
  const [event]=at(1,'w')
  for (const patch of [{kind:'delete'},{key:''},{t:-1},{t:120},{t:1.5}]) {
    assert.throws(()=>run([{...event,...patch}]))
  }
  for (const patch of [{seconds:0},{net:0},{db:-1},{limit:0},{period:1.5},
    {phase:-1},{phase:20},{batch:-1},{batch:0.5}]) {
    assert.throws(()=>run([event],patch))
  }
})

test('equal volume does not imply equal peaks and percentiles exclude unfinished work',()=>{
  assert.equal(p95([]),null)
  assert.equal(p95(Array.from({length:20},(_,i)=>20-i)),19)
  for(const [span,options,expected] of [
    [1,{},[180,124,17,17,40]],
    [1,{phase:15},[180,84,14,14,0]],
    [20,{},[9,28,3,17,40]],
    [20,{period:5,batch:10},[9,7,1,4,10]]
  ]){
    const s=simulate(example(span),options)
    assert.deepEqual([s.completed,s.waiting,s.refused,s.writes],[1080,0,0,240])
    assert.deepEqual([s.peakIn,s.peakDb,s.p95Wait,s.p95Job,s.endStock],expected)
  }
  const stopped=simulate(example(),{batch:0})
  assert.deepEqual([stopped.p95Job,stopped.refused,stopped.endStock],[null,40,200])
})
test('a short passing sample can hide overflow after three minutes',()=>{
  const short=simulate(example(),{batch:20})
  assert.deepEqual([short.refused,short.endStock],[0,140])
  const extended=outlook(1,{batch:20})
  assert.equal(extended.firstRejected,189)
  assert.deepEqual(extended.stocks.slice(0,3),[140,200,200])
  assert.equal(extended.refused,1020)
  const control=outlook(1)
  assert.equal(control.firstRejected,null)
  assert.deepEqual(control.stocks,Array(10).fill(40))
})
