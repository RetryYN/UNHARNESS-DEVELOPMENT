// Only prior estimates and concurrent summaries reach the analyst.
// No policy names, generator parameters or latent outcomes.
export const margin=0.5, shareMargin=5
const minDays=32
const mean=xs=>xs.reduce((a,b)=>a+b,0)/xs.length
const integer=Number.isSafeInteger
const inRange=(v,cap)=>Number.isFinite(v) && v>=0 && v<=cap
const held=reason=>({verdict:'hold',reason})

// Compare the daily assignment manifest with the entire first-action log.
// A confirmed timeout is a capped outcome. A lost record is not a timeout.
export function summarize(assignment,events,cutoff) {
  if(!inRange(cutoff,29)||!Array.isArray(assignment)||!Array.isArray(events)||events.length!==assignment.length)
    return null
  const group=()=>({n:0,sum:0,early:0})
  const counts=[group(),group()], seen=new Set()
  for(const e of events) {
    if(!integer(e?.id)||e.id<0||e.id>=assignment.length||seen.has(e.id)) return null
    seen.add(e.id)
    const arm=assignment[e.id]
    if(arm!==0 && arm!==1) return null
    const delay=e.timeout===true && e.seconds===undefined?30:e.seconds
    if(!inRange(delay,30) || (e.timeout===true && e.seconds!==undefined)) return null
    counts[arm].n++
    counts[arm].sum+=delay
    if(delay<=cutoff) counts[arm].early++
  }
  return {control:counts[0],treated:counts[1]}
}

function valid(group,cutoff) {
  return integer(group?.n) && group.n>0 && inRange(group.sum,30*group.n) &&
    integer(group.early) && inRange(group.early,group.n) &&
    group.sum<=group.early*cutoff+(group.n-group.early)*30 &&
    (group.n===group.early || group.sum>(group.n-group.early)*cutoff)
}

// Paired day-level differences conditional on a fixed forecast.
// 2.4 SE is a diagnostic rule, not a promise of simultaneous coverage.
export function interval(values,tolerance=margin) {
  const value=mean(values)
  const variance=values.reduce((s,x)=>s+(x-value)**2,0)/(values.length-1)
  const radius=2.4*Math.sqrt(variance/values.length)
  const lo=value-radius, hi=value+radius
  const state=lo>tolerance?'above':hi< -tolerance?'below':
    lo>=-tolerance && hi<=tolerance?'small':'hold'
  return {value,lo,hi,state}
}

export function diagnose({baseline,days,randomized,isolated,plannedDays}={}) {
  if(randomized!==true || isolated!==true) return held('design')
  if(!baseline || !integer(baseline.lastDay) || !inRange(baseline.forecast,30) ||
    !inRange(baseline.early,100) || !inRange(baseline.cutoff,29) ||
    !['monitor','reply'].includes(baseline.context)) return held('forecast')
  if(!Array.isArray(days) || days.length<minDays || days.length!==plannedDays)
    return held('sample')
  const seen=new Set(), a=[], b=[], earlyA=[], earlyB=[]
  let n=0
  for(const day of days) {
    if(!integer(day?.id) || day.id<=baseline.lastDay || seen.has(day.id) ||
       day.context!==baseline.context || day.cutoff!==baseline.cutoff) return held('scope')
    seen.add(day.id)
    const {control:c,treated:t}=day
    if(!valid(c,day.cutoff)||!valid(t,day.cutoff)||Math.abs(c.n-t.n)>1) return held('records')
    n+=c.n+t.n
    a.push(c.sum/c.n)
    b.push(t.sum/t.n)
    earlyA.push(100*c.early/c.n)
    earlyB.push(100*t.early/t.n)
  }
  const {forecast,cutoff}=baseline
  return {n,days:days.length,cutoff,...compare(forecast,a,b,margin),
    early:compare(baseline.early,earlyA,earlyB,shareMargin)}
}

function compare(forecast,a,b,tolerance) {
  const drift=interval(a.map(v=>v-forecast),tolerance)
  const effect=interval(b.map((v,i)=>v-a[i]),tolerance)
  const total=interval(b.map(v=>v-forecast),tolerance)
  const verdict=[drift,effect].some(s=>s.state==='hold')?'hold':
    drift.state==='small'?(effect.state==='small'?'small':'effect'):
      effect.state==='small'?'drift':'both'
  return {forecast,control:mean(a),treated:mean(b),drift,effect,total,verdict}
}
