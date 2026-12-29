// Offline audit of p95 prediction error and changing traffic. Keep the selection fixed.
import {createPlanner} from '../../modules/insight/joint.mjs'
import {rollingDrain} from '../../modules/insight/rolling.mjs'
import geometry from '../../modules/insight/geometry.example.json' with {type:'json'}
import {holdout} from './insight_stability.mjs'
import results from './stability.json' with {type:'json'}

const planner = createPlanner(geometry)
const policies = ['joint','five','rolling','immediate']
function run(day, policy) {
  const p = results.methods[policy]
  const r = planner.replay(day, p, {trace:true, drain:p.wait ? rollingDrain(p.wait) : undefined})
  if (r.bad || r.finished !== day.tasks.filter(x=>x.reply).length) throw Error('incomplete sample')
  return r
}
const p95 = values => values.toSorted((a,b)=>a-b)[Math.ceil(values.length*.95)-1]

// Only volume is known. Before each window assume the historical arrival time,
// width mix and target. Do not use that window's realised jitter or queue depth.
export function forecast(n) {
  return {tasks:Array.from({length:6*n}, (_,i)=>({
    t:20*Math.floor(i/n)+9+i%n%3, reply:true, target:'R-04', device:i%3?'narrow':'wide'
  }))}
}

export function mixed() {
  let seed = 3171
  const uniform = () => ((seed = (Math.imul(seed, 1664525)+1013904223)>>>0)/2**32)
  return Array.from({length:64},(_,k)=>({
    tasks:Array.from({length:[40,100,200,300][k%4]},()=>({
      t:Math.floor(120*uniform()), reply:uniform() < 0.5, device:uniform()<0.5?'narrow':'wide',
      target:'R-0'+(1+Math.floor(uniform()*9))
    })).sort((a,b)=>a.t-b.t)
  }))
}

export function audit(batches=false) {
  const days=holdout().jitter, other=mixed(), output={}
  for (const policy of policies) {
    const scheduled = days.map(day => run(forecast(day.tasks.length / 6), policy).end)
    const shifted = days.map(day => run(day,policy))
    const executed = shifted.flatMap(r=>r.timeline.map(x=>x.drained).filter(n=>n>0))
    if (batches) { output[policy]=executed; continue }
    const error = shifted.map((r,i)=>Math.abs(r.end-scheduled[i]))
    const mix = other.map(d=>run(d,policy))
    output[policy]={
      meanAbsoluteError:+(error.reduce((a,b)=>a+b)/error.length).toFixed(2),
      errorP95:p95(error), batches:executed.length, mixedP95:p95(mix.flatMap(r=>r.delays)),
      mixedWindows:mix.map(r=>r.end)
    }
  }
  if (!batches) for (const policy of policies) {
    const delta=output.rolling.mixedWindows.map((value,i)=>value-output[policy].mixedWindows[i])
    output[policy].rollingVersusThis={faster:delta.filter(x=>x<0).length,
      same:delta.filter(x=>x===0).length, slower:delta.filter(x=>x>0).length,worst:Math.max(...delta)}
  }
  if (!batches) for (const policy of policies) delete output[policy].mixedWindows
  return output
}
if (import.meta.main) console.log(JSON.stringify(audit(process.argv[2]==='--batches')))
