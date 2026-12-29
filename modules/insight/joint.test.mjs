import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {simulate} from './load.mjs'
import {best, createPlanner, predict} from './joint.mjs'

const rows=JSON.parse(readFileSync(new URL('geometry.example.json',import.meta.url)))
const {candidates, fixed, replay, train, evaluate, controller}=createPlanner(rows)
const contexts=['monitor','reply']
// Synthetic windows with an advance notice type. Only the notice is available
// to the selector. The task mix, device, volume and jitter are unobserved.
function sample(seed, context) {
  let state = seed
  function draw(n) {
    state = (Math.imul(1664525,state)+1013904223) >>> 0
    return Math.floor(state * n / 4294967296)
  }
  const tasks = [], reminder = context === 'reply'
  const dayOffset = draw(3)-1
  for(let wave=0;wave<6;wave++) {
    const start = 20*wave+(reminder?9:2)+dayOffset+draw(3)-1
    const count = (reminder?44:70)+draw(9)-4
    for(let i=0;i<count;i++) {
      const reply = draw(100)<(reminder?70:14)
      const target = reply?'R-04':draw(10)<8?'R-01':['R-05','R-09'][draw(2)]
      const device = draw(100)<(reminder?70:30)?'narrow':'wide'
      tasks.push({t:start+draw(3)+draw(3), reply, target, device})
    }
  }
  return {context,tasks}
}

function block(first,n,mix=true) {
  // Disperse adjacent seeds before the first draw (daily timing offset).
  return Array.from({length:n},(_,i)=>{
    let x=Math.imul(2654435761,first+i)
    if(mix) {
      x=Math.imul(x^(x>>>16),0x85ebca6b)
      x=Math.imul(x^(x>>>13),0xc2b2ae35)
      x^=x>>>16
    }
    return sample(x,contexts[i%2])
  })
}

const history=block(1,6)
const model=train(history)

test('measured operation signatures cover every tested layout and width',()=>{
  assert.equal(new Set(rows.map(g=>g.view+g.device)).size,6)
  for(const g of rows) {
    assert.deepEqual(g.open,['read','read'])
    assert.deepEqual(g.send,['read','write','read','read'])
    assert.equal(g.order.length,9)
    for(const id of g.order) assert.ok(g.y[id]>0)
  }
})

test('all plans spend the same foreground and downstream budgets',()=>{
  assert.equal(new Set(candidates.map(p=>JSON.stringify(p))).size,525)
  for(const p of candidates) {
    assert.equal(p.net+p.db,36)
    assert.ok(p.phase>=0 && p.phase<p.period)
    const day={tasks:Array.from({length:170},()=>({device:'wide',t:0,reply:true,target:'R-04'}))}
    const r=replay(day,p)
    assert.equal(r.writes+r.refused,170)
    assert.equal(r.finished,170)
    assert.equal(r.bad,0)
  }
})

test('each causal stream has the same waiting, reservations and throughput as the original simulator',()=>{
  for(const plan of [fixed,candidates[234],candidates.at(-1)]) {
    const {view,...config}=plan
    const day=history[1]
    const r=replay(day,plan,{trace:true,limit:11})
    const old=simulate(r.events,{...config,batch:2*plan.period,seconds:180,limit:11})
    assert.deepEqual(r.timeline,old.rows.map(({netWait,dbWait,stock,drained})=>({netWait,dbWait,stock,drained})))
    assert.equal(r.finished,old.finished)
    assert.equal(r.refused,old.refused)
    assert.equal(r.finished+r.bad,day.tasks.filter(u=>u.reply).length)
  }
})

test('both paths count from intent, never discarding refused or unfinished tasks',()=>{
  const task={t:0,device:'narrow',target:'R-04',reply:true}
  const one={tasks:[task]}
  const r=replay(one,fixed,{trace:true})
  assert.deepEqual(r.events.map(e=>e.t),[1,2,5,6,7,8])
  assert.equal(r.end,20)
  assert.equal(r.front,8)
  assert.equal(r.at120,0)
  assert.equal(replay(one,fixed,{limit:0}).refused,1)
  const tail=replay({tasks:[{...task,t:170}]},fixed)
  assert.equal(tail.pending,1)
  assert.equal(tail.end,null)
  assert.equal(best([{plan:fixed,bad:1,end:0}]),undefined)
  assert.equal(best([{plan:fixed,bad:1,end:0},{plan:candidates[1],bad:0,end:1}]),candidates[1])
})

test('zero scan time removes the layout effect at identical capacities and schedule',()=>{
  for(const day of history.slice(0,2)) {
    const baseline=replay(day,fixed,{scan:false})
    for(const view of ['grid','list','focus'])
      assert.deepEqual(replay(day,{...fixed,view},{scan:false}),baseline)
  }
})

test('no data or unknown notice does not invent a new recommendation',()=>{
  assert.equal(train([]),null)
  assert.equal(train([history[0]]),null)
  assert.equal(predict(null,'reply'),null)
  assert.equal(predict(model,'unknown').methods.joint,model.shared)
  assert.equal(predict(model,'__proto__').methods.joint,model.shared)
})

test('training optimality is checked separately from unknown outcomes',()=>{
  const before=structuredClone(model)
  for(const c of ['monitor','reply']) {
    const methods=evaluate(model,history,'normal')[c].methods
    for(const m of Object.values(methods)) assert.ok(methods.joint.end<=m.end)
  }
  for(const s of ['normal','reverse','shift','neutral']) {
    const future=block(25,6)
    const tasks=structuredClone(future)
    const report=evaluate(model,future,s)
    assert.equal(report.all.users,future.flatMap(d=>d.tasks).length)
    for(const m of Object.values(report.all.methods)) {
      assert.equal(m.win+m.tie+m.loss,6)
      assert.equal(m.bad,0)
    }
    assert.deepEqual(future,tasks)
  }
  assert.deepEqual(model,before)
})

test('batch decisions can use only preceding windows and preserve in-flight work',()=>{
  const day=history[1], observed=[]
  const schedule=b=>{observed.push(b); return {...fixed,period:5,phase:4}}
  const r=replay(day,fixed,{schedule,trace:true})
  assert.equal(observed.length,5)
  const original=replay(day,fixed,{trace:true})
  assert.deepEqual(observed[0],original.blocks[0])
  assert.deepEqual(r.timeline.slice(0,20),original.timeline.slice(0,20))
  assert.equal(r.finished,day.tasks.filter(u=>u.reply).length)
  assert.equal(r.bad,0)
  const choose=controller(model,history,block(49,6))
  for(const type of ['monitor','reply','unknown']) {
    assert.equal(choose(type)({count:0,center:null}),model.shared)
    assert.equal(choose(type)({count:999,center:5}),model.shared)
  }
})

test('the caller supplies each layout, target and device without a global registry',()=>{
  const shape={device:'kiosk',view:'custom',y:{order:150},open:['read'],send:['write']}
  const planner=createPlanner([shape])
  const task={t:0,device:'kiosk',target:'order',reply:true}
  const history=['reply','monitor'].map(context=>({context,tasks:[{...task,reply:context==='reply'}]}))
  const learnt=planner.train(history)
  assert.equal(learnt.shared.view,'custom')
  assert.equal(planner.candidates.length,175)
  shape.y.order=300
  const result=planner.replay(history[0],planner.fixed,{trace:true})
  assert.deepEqual(result.events.map(e=>e.t),[1,4])
  assert.equal(planner.evaluate(learnt,[history[0]]).reply.methods.joint.bad,0)
  assert.equal(planner.evaluate(learnt,[]),null)
  assert.equal(planner.controller(learnt,history,[])('reply')(result.blocks[0]),learnt.shared)
  assert.throws(()=>planner.replay(history[0],fixed),/missing device/)
})

test('reject ambiguous layouts, unknown observations and invalid batch periods',()=>{
  for(const invalid of [[],[rows[0],rows[0]],[{...rows[0],send:['read']}],
    [{...rows[0],open:['write']}],[{...rows[0],y:{x:-1}}]]) {
    assert.throws(()=>createPlanner(invalid),/geometry|duplicate/)
  }
  for(const change of [{device:'unknown'},{target:'missing'},{reply:1},{t:-1},{t:180}]) {
    const task={...history[0].tasks[0],...change}
    assert.throws(()=>replay({tasks:[task]},fixed),/missing|invalid/)
  }
  assert.throws(()=>replay(history[0],{...fixed,net:0}),/capacity/)
  assert.throws(()=>replay(history[0],fixed,{schedule:()=>({period:1,phase:1})}),/timing/)
  assert.throws(()=>train([...history,{context:'reply',tasks:[{...history[0].tasks[0],t:120}]}]),/window/)
})

test('reject out-of-window observations before shifting or tuning a schedule',()=>{
  const day=t=>({context:'monitor',tasks:[{...history[0].tasks[0],t}]})
  for(const t of [-1,0.5,120,160,179]) {
    assert.throws(()=>evaluate(model,[day(t)],'shift'),/window/)
    assert.throws(()=>controller(model,[day(t)],history),/window/)
    assert.throws(()=>controller(model,history,[day(t)]),/window/)
  }
  assert.equal(evaluate(model,[day(119)],'shift').all.users,1)
})
