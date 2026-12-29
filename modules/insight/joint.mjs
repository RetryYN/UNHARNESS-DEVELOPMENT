// Offline counterfactual replay. No telemetry, commands or live reconfiguration.
import {p95} from './load.mjs'

// Latencies are integer ticks. Avoid sorting two arrays in every replay.
function tickP95(values, horizon) {
  if(!values.length || horizon>2048 || values.length<24) return p95(values)
  const bins=new Uint32Array(horizon)
  for(const value of values) bins[value]++
  let remaining=Math.ceil(values.length*.95)
  for(let i=0;i<bins.length;i++) if((remaining-=bins[i])<=0) return i
  throw RangeError('invalid delay')
}

const contexts = ['monitor','reply']
const active = 120
const sum = xs => xs.reduce((a,b) => a+b, 0)
const mean = xs => sum(xs)/xs.length
const phases = () => Array(20).fill(0)
const peak = xs => xs.indexOf(Math.max(...xs))
const gap = (a,b) => Math.min(Math.abs(a-b),20-Math.abs(a-b))

function profile({tasks}) {
  const counts=phases()
  for(const u of tasks) counts[u.t%20]++
  return counts.map(c=>c/6)
}
const averageProfile = days => {
  const counts = days.map(profile)
  return phases().map((_,i)=>mean(counts.map(c=>c[i])))
}

export function best(scores, keep=()=>true) {
  const valid=scores.filter(s=>!s.bad && keep(s.plan))
  return valid.sort((a,b)=>a.end-b.end || a.front-b.front || a.avg-b.avg)[0]?.plan
}

export function predict(model,context) {
  if(!model) return null
  return Object.hasOwn(model.byType,context) ? model.byType[context] :
    {forecast:model.forecast, methods:{joint:model.shared}}
}

const name = s => typeof s==='string' && s.trim().length>0
const count = n => Number.isSafeInteger(n) && n>=0

// Keep the drain interval for unfinished work and simulated shifts.
function checkWindow(days) {
  for(const day of days) {
    if(day.tasks.some(u=>!count(u.t) || u.t>=active)) throw RangeError('observation window')
  }
}

// Input describes the measured operations of each view on each device.
// Never read a browser, a report file, or the sample geometry implicitly.
export function createPlanner(rows) {
  if(!Array.isArray(rows) || !rows.length) throw TypeError('missing view geometry')
  const geometry = new Map()
  for(const {device,view,y,open,send} of rows) {
    if(!name(device) || !name(view) || !y || !Object.keys(y).length ||
       !Object.values(y).every(v=>Number.isFinite(v) && v>=0) ||
       !Array.isArray(open) || !open.length || !open.every(k=>k==='read') ||
       !Array.isArray(send) || !send.every(k=>k==='read'||k==='write') ||
       send.filter(k=>k==='write').length!==1) throw TypeError('invalid view geometry')
    if(!geometry.has(view)) geometry.set(view,new Map())
    const byDevice=geometry.get(view)
    if(byDevice.has(device)) throw TypeError('duplicate view and device')
    byDevice.set(device,{y:{...y},open:[...open],reply:open.concat(send)})
  }
  const views = [...geometry.keys()]
  const standard=new Set(views.filter(view=>[...geometry.get(view).values()].every(g=>
    g.open.length===2 && g.reply.join(',')==='read,read,read,write,read,read')))
  const candidates = views.flatMap(view =>
    [24,21,18,15,12].flatMap(net =>
      [20,10,5].flatMap(period =>
        Array.from({length:period}, (_,phase) => ({view,net,db:36-net,period,phase})))))
  const fixed = candidates.find(p=>p.view===views[0] && p.net===24 && p.period===20 && p.phase===0)

  // Preserve the same intentions across policies. Only the first request is
  // released on arrival. Subsequent requests depend on the preceding response.
  function replay(day, plan, {scan=true,trace=false,limit=200,schedule,drain,admit,horizon=180,share=0}={}) {
    if(!count(horizon)||horizon<180||horizon>86400) throw RangeError('drain horizon')
    if(admit!==undefined && (typeof admit!=='function'||!drain)) throw TypeError('admission policy')
    if(drain!==undefined && (typeof drain!=='function' || schedule)) throw TypeError('drain policy')
    const {view,net,db} = plan
    const canShape=admit && standard.has(view)
    let {period,phase} = plan
    if(!count(net) || !net || !count(db) || !db || !count(limit)) throw RangeError('capacity')
    // Explicitly model fungible workers only. Independent physical limits stay fixed.
    if(!count(share)||share>Math.floor(net/2)) throw RangeError('worker share')
    const checkClock = (period,phase) => {
      if(!count(period) || !count(phase) || phase>=period) throw RangeError('batch timing')
    }
    checkClock(period,phase)
    const ready = Array.from({length:horizon},()=>[])
    const users = day.tasks.map(({t,device,reply,target}) => {
      const g = geometry.get(view)?.get(device)
      if(!g || !name(target) || !Object.hasOwn(g.y,target)) throw TypeError('missing device or target')
      if(!count(t) || t>=horizon || typeof reply!=='boolean') throw TypeError('invalid task')
      const start = t+(scan?Math.floor(g.y[target]/150):0)
      const u = {t,reply,ops:reply?g.reply:g.open, split:g.open.length, i:0,
        front:-1,back:reply?-1:0}
      if(start<horizon) ready[start].push(u)
      return u
    })
    const fifo=[], jobs=[], events=[], timeline=[]
    let held=[]
    let moved=0, served=0, done=0, running=0, stock=0, refused=0, at120=0
    const contacts=phases(), blocks=[]
    let changes=0
    for(let t=0;t<horizon;t++) {
      if(t && t<=active && t%20===0) {
        const n=sum(contacts)
        const observed={count:n,center:n?sum(contacts.map((c,i)=>c*i))/n:null}
        blocks.push(observed)
        contacts.fill(0)
        // No changes in the drain tail. Existing reservations and FIFO survive.
        if(schedule && t<active) {
          const next=schedule(observed)
          checkClock(next.period,next.phase)
          if(next.period!==plan.period || next.phase!==plan.phase) changes++
          period=next.period
          phase=next.phase
        }
      }
      // Optional backpressure is before the network queue. Arrival and latency clocks
      // still start at intent. Already submitted requests always stay in FIFO order.
      const fresh=ready[t]
      let release, pause=false
      if(admit && (held.length || fresh.length)) {
        let starts=0, reads=0
        // First requests are seeded before any follow-up is appended.
        for(const u of fresh) {
          if(u.i) break
          starts++
          if(!u.reply) reads++
        }
        contacts[t%20]+=starts
        const slots=admit(t,starts,db,net,jobs.length-done,reads,canShape)
        if(slots) {
          if(!count(slots.starts)||typeof slots.pause!=='boolean') throw RangeError('admission')
          release=slots.starts
          pause=slots.pause
        }
      }
      const arrivals=held.length ? held.concat(fresh) : fresh
      if(held.length) held=[]
      for(const u of arrivals) {
        if((!u.i && release!==undefined && --release<0) || (pause && u.ops[u.i-1]==='write')) {
          held.push(u)
          continue
        }
        if(!admit && !u.i) contacts[t%20]++
        fifo.push(u)
        if(trace) events.push({t,kind:u.ops[u.i],key:'probe'})
      }
      // Each transferred slot both reduces new arrivals by one and serves one more queued call.
      const shift=share ? Math.min(share,Math.floor((moved-served)/2)) : 0
      const available=db+shift
      moved+=Math.min(net-shift,fifo.length-moved)
      if(drain) {
        const pending=jobs.length-done
        running=pending ? drain(t,pending,available) : 0
        if(!count(running) || running>Math.min(available,pending)) throw RangeError('drain count')
      } else if(t%period===phase && !running) running=Math.min(period*2,jobs.length-done)
      const drained=Math.min(available,running)
      running-=drained
      for(let i=0;i<drained;i++) jobs[done++].back=t
      for(let slots=available-drained;slots>0 && served<moved;slots--) {
        const u=fifo[served++]
        if(u.ops[u.i++]==='write') {
          if(jobs.length-done>=limit) { refused++; continue }
          jobs.push(u)
        }
        if(u.i===u.ops.length) u.front=t
        else {
          const next=t+1+(u.i===u.split?2:0) // two extra seconds of local input
          if(next<horizon) ready[next].push(u)
        }
      }
      stock=Math.max(stock,jobs.length-done)
      if(t===active-1) at120=jobs.length-done
      if(trace) {
        const row={netWait:fifo.length-moved,dbWait:moved-served,stock:jobs.length-done,drained}
        if(admit) row.held=held.length
        if(share) row.shift=shift
        timeline.push(row)
      }
    }
    const complete=users.filter(u=>u.front>=0 && u.back>=0)
    const bad=users.length-complete.length
    const delays=complete.map(u=>Math.max(u.front,u.back)-u.t)
    return {end:tickP95(delays,horizon), front:tickP95(complete.map(u=>u.front-u.t),horizon),
      avg:delays.length?mean(delays):null, stock, at120, bad, refused, pending:bad-refused,
      writes:jobs.length, finished:done, changes, blocks, ...(trace?{events,timeline,delays}:{})}
  }


  // Empirical conditional forecast. Keep the training trajectories together:
  // averaging away peak jitter would understate queueing. Each historical day
  // has equal weight. Any loss or uncompleted work disqualifies the plan.
  function score(days) {
    return candidates.map(plan=>{
      const runs=days.map(d=>replay(d,plan))
      return {plan, bad:sum(runs.map(r=>r.bad)),end:mean(runs.map(r=>r.end)),
        front:mean(runs.map(r=>r.front)),avg:mean(runs.map(r=>r.avg))}
    })
  }

  function policies(scores,shared) {
    const layout=best(scores,p=>p.net===fixed.net && p.period===fixed.period && p.phase===0)
    const split=layout && best(scores,p=>p.view===layout.view && p.period===fixed.period && p.phase===0)
    const step=split && best(scores,p=>p.view===split.view && p.net===split.net)
    const pin=best(scores,p=>p.view===fixed.view)
    const capacity=best(scores,p=>p.net===fixed.net)
    const clock=best(scores,p=>p.period===fixed.period && p.phase===fixed.phase)
    const methods={fixed,shared,step,pin,capacity,clock,joint:best(scores)}
    return Object.fromEntries(Object.entries(methods).filter(([,plan])=>plan))
  }

  function train(history) {
    if(!history.length || history.some(d=>!d.tasks?.length || !contexts.includes(d.context))) return null
    checkWindow(history)
    const groups=contexts.map(c=>history.filter(d=>d.context===c))
    if(groups.some(g=>!g.length)) return null
    const scores=groups.map(score)
    const pooled=candidates.map((plan,i)=>{
      const value=k=>sum(scores.map((s,j)=>s[i][k]*groups[j].length))/history.length
      return {plan,bad:value('bad'),end:value('end'),front:value('front'),avg:value('avg')}
    })
    const shared=best(pooled)
    if(!shared) return null
    const byType=Object.fromEntries(contexts.map((c,i)=>[c,{
      forecast:averageProfile(groups[i]), methods:policies(scores[i],shared)
    }]))
    return {byType,shared,forecast:averageProfile(history)}
  }

  function scenarioDay(model,d,scenario) {
    const type=scenario==='reverse'?contexts[1-contexts.indexOf(d.context)]:d.context
    const pred=predict(model,type)
    const day=['shift','late'].includes(scenario)?{...d,tasks:d.tasks.map(u=>
      scenario==='late' && u.t<20?u:{...u,t:u.t+5})}:d
    return {pred,day,type}
  }

  function evaluate(model,days,scenario='normal') {
    if(!model || !days.length || days.some(d=>!contexts.includes(d.context) || !d.tasks?.length)) return null
    if(!['normal','shift','reverse','late','neutral'].includes(scenario)) throw RangeError('scenario')
    checkWindow(days)
    const samples=days.map(d=>{
      const {pred,day}=scenarioDay(model,d,scenario)
      const actual=profile(day)
      const runs=Object.fromEntries(Object.entries(pred.methods).map(([k,p])=>
        [k,replay(day,p,{scan:scenario!=='neutral'})]))
      return {day,pred,actual,runs}
    })
    function report(rows) {
      const methods={}
      for(const name of Object.keys(rows[0].runs)) {
        if(!rows.every(r=>r.runs[name])) continue
        const runs=rows.map(r=>r.runs[name])
        const diffs=rows.map(({runs:r})=>Math.sign(r[name].bad-r.shared.bad || r[name].end-r.shared.end))
        const plans=[...new Set(rows.map(r=>r.pred.methods[name]))]
        const latency=k=>runs.some(r=>r[k]==null)?null:mean(runs.map(r=>r[k]))
        methods[name]={plans,end:latency('end'),front:latency('front'),
          stock:Math.max(...runs.map(r=>r.stock)),bad:sum(runs.map(r=>r.bad)),
          at120:mean(runs.map(r=>r.at120)),win:diffs.filter(d=>d<0).length,
          tie:diffs.filter(d=>d===0).length,loss:diffs.filter(d=>d>0).length}
      }
      return {days:rows.length, users:sum(rows.map(r=>r.day.tasks.length)), methods,
        forecast:phases().map((_,i)=>mean(rows.map(r=>r.pred.forecast[i]))),
        actual:averageProfile(rows.map(r=>r.day)),
        error:mean(rows.map(r=>gap(peak(r.pred.forecast),peak(r.actual)))),
        globalError:mean(rows.map(r=>gap(peak(model.forecast),peak(r.actual))))}
    }
    return {all:report(samples),...Object.fromEntries([...new Set(days.map(d=>d.context))].map(c=>
      [c,report(samples.filter(r=>r.day.context===c))]))}
  }

  // Only a better schedule on independent calibration data can replace the
  // shared schedule. Keep the same layout and capacities. Use completed windows
  // of first requests, never latent intentions or future arrivals.
  function controller(model,history,calibration) {
    checkWindow(history)
    checkWindow(calibration)
    const shared=model.shared
    const selectors={}
    for(const c of contexts) {
      const candidate=predict(model,c).methods.joint
      const blocks=history.filter(d=>d.context===c).flatMap(d=>replay(d,shared).blocks)
      const contains=(key,value)=>value!=null && value>=Math.min(...blocks.map(b=>b[key]))
        && value<=Math.max(...blocks.map(b=>b[key]))
      const days=calibration.filter(d=>d.context===c)
      const scores=p=>days.map(d=>replay(d,p))
      const common=scores(shared), alternative=scores(candidate)
      const allowed=days.length>0 && blocks.length>0 && ['view','net','db'].every(k=>candidate[k]===shared[k])
        && !alternative.some(r=>r.bad) && !common.some(r=>r.bad)
        && sum(alternative.map(r=>r.end))<sum(common.map(r=>r.end))
      selectors[c]=b=>allowed && contains('count',b.count) && contains('center',b.center)?candidate:shared
    }
    return c=>Object.hasOwn(selectors,c)?selectors[c]:()=>shared
  }

  return {candidates,fixed,replay,train,evaluate,controller}
}
