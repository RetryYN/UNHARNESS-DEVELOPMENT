import test from 'node:test'
import assert from 'node:assert/strict'
import {diagnose,interval,summarize} from './attribution.mjs'

function fixture() {
  const baseline={context:'reply',forecast:10,early:100,cutoff:12,lastDay:255}
  const days=Array.from({length:48},(_,i)=>({id:256+i,context:'reply',cutoff:12,
    control:{n:20,sum:260,early:0},treated:{n:20,sum:200,early:20}}))
  return {randomized:true,isolated:true,plannedDays:days.length,baseline,days}
}

test('only group records are needed, even if treatment exactly matches forecast',()=>{
  const sample=fixture(),r=diagnose(sample)
  assert.equal(r.verdict,'both')
  assert.equal(r.drift.value,3)
  assert.equal(r.effect.value,-3)
  assert.equal(r.total.value,0)
  assert.equal(r.early.effect.value,100)
  assert.equal(r.early.total.value,0)
  assert.deepEqual(diagnose({...sample,label:'aa',truth:'small',shift:0,action:'none'}),r)
})

test('same treated outcome without a contemporary control cannot identify its cause',()=>{
  const s=fixture()
  for(const d of s.days) d.control=structuredClone(d.treated)
  const noChange=diagnose(s)
  assert.equal(noChange.verdict,'small')
  assert.equal(noChange.treated,diagnose(fixture()).treated)
  for(const d of s.days) delete d.control
  assert.equal(diagnose(s).reason,'records')
})

test('missing, duplicate, unbalanced and incompatible records force abstention',()=>{
  for(const corrupt of [
    s=>{s.randomized=false},s=>{s.isolated=false},s=>{s.days.pop()},
    s=>{s.days=s.days.slice(0,8);s.plannedDays=8},
    s=>{s.days[0].treated.n=23},s=>{s.days[0].treated.sum=NaN},
    s=>{s.days[0].control.early=20},s=>{s.days[0].treated.early=0},
    s=>{s.days[0].control.early=-1},s=>{s.days[0].id=s.days[1].id},
    s=>{s.baseline.lastDay=300},s=>{s.baseline.forecast=Infinity},
    s=>{s.days[2].cutoff=15},s=>{s.days[0].context='monitor'}
  ]) {
    const s=fixture()
    corrupt(s)
    assert.equal(diagnose(s).verdict,'hold')
  }
})

test('timeout at 30s is retained but loss of a record never counts as no response',()=>{
  const obs=[{id:0,seconds:21},{id:1,timeout:true}]
  const s=summarize([0,1],obs,12)
  assert.equal(s.control.sum,21)
  assert.deepEqual(s.treated,{n:1,sum:30,early:0})
  for(const broken of [[obs[0]],[obs[0],obs[0]],[obs[0],{id:1,seconds:null}],
    [obs[0],{id:1,seconds:9,timeout:true}],[obs[0],{id:2,seconds:10}]])
    assert.equal(summarize([0,1],broken,12),null)
})

test('uncertainty overlapping the practical margin is never labeled small',()=>{
  assert.equal(interval([0,0,0]).state,'small')
  assert.equal(interval([0.49,0.51]).state,'hold')
  assert.equal(interval([-2,2]).state,'hold')
  assert.equal(interval([1,1.1,1.2]).state,'above')
})

test('day pairing removes a common shock from the treatment contrast',()=>{
  const s=fixture()
  for(const [i,d] of s.days.entries()) {
    const common=i%2?4:-4
    d.control.sum+=20*common
    d.treated.sum+=20*common
    d.control.early=d.treated.early=common>0?0:20
  }
  const r=diagnose(s)
  assert.ok(r.drift.hi>r.drift.lo)
  assert.equal(r.effect.lo,r.effect.hi)
  assert.equal(r.effect.value,-3)
})

test('forecast error and treatment effects remain separate with raw events',()=>{
  for(const [c,t,verdict] of [[10,10,'small'],[13,13,'drift'],[10,13,'effect'],[13,10,'both']]) {
    const s=fixture()
    for(const d of s.days) Object.assign(d,summarize([0,1],[{id:0,seconds:c},{id:1,seconds:t}],12))
    const r=diagnose(s)
    assert.equal(r.verdict,verdict)
    assert.equal(r.drift.value+r.effect.value,r.total.value)
  }
})
