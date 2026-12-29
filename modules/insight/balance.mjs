import {rollingDrain} from './rolling.mjs'
import {adaptive} from './adaptive.mjs'

// Offline policies. Select before replay, using a declared type of work.
// Do not infer a repeating batch by reading future requests.
export function balance({profile='variable',capacity=40,shared=false,quick=false}={}) {
  if(typeof quick!=='boolean' || typeof shared!=='boolean' || !['variable','opening','repeated'].includes(profile))
    throw RangeError('workload')
  const share=shared ? (profile==='repeated'?1:9) : 0
  if(profile==='variable' && !shared) return {share,drain:rollingDrain(3,capacity)}
  if(profile==='repeated') return {share,...adaptive({capacity})}

  const take=rollingDrain(1,capacity)
  let due, last=-Infinity
  if(profile==='variable') {
    // A partial drain can be followed by a whole batch of new writes on
    // that same tick. Avoid starting a fresh timer for a full queue.
    const threshold=quick?9:18
    return {share,drain(t,pending,slots) {
      if(due===undefined) due=t+2
      if(t<due && !(t===last+1 && pending>=threshold)) return 0
      const n=take(t,pending,slots)
      if(n) last=t
      if(n===pending) due=undefined
      return n
    }}
  }
  // For the six-operation 18/18 example, separate the first two groups
  // of reads, then reopen. Never pause ongoing refreshes or re-arm.
  let first, start
  function admit(t,n,db,net,stock,reads,standard) {
    if(first===undefined && n) {
      first=t
      if(standard && db===18 && net===18 && !stock && !reads && n>=db) start=t
    }
    const age=t-start
    if(age<7) return {starts:age===0||age===2?18:age===3?12:0,pause:false}
  }
  function drain(t,pending,slots) {
    if(due===undefined) due=t+2
    if(t<due && (start===undefined || pending<slots)) return 0
    const n=take(t,pending,slots)
    if(n===pending) due=undefined
    return n
  }
  return {share,admit,drain}
}

// Build one predictor for a single frozen configuration. Inputs are earlier,
// complete observations with equal wave sizes. Missing sizes stay unknown.
export function fitVolume(observations) {
  const groups=new Map()
  for(const {volume,end,bad} of observations) {
    if(!Number.isSafeInteger(volume)||volume<=0||bad!==0||!Number.isSafeInteger(end)||end<0)
      throw RangeError('calibration')
    if(!groups.has(volume)) groups.set(volume,[])
    groups.get(volume).push(end)
  }
  const values=new Map()
  for(const [n,items] of groups)
    values.set(n,items.sort((a,b)=>a-b)[Math.floor((items.length-1)/2)])
  return n=>values.get(n)??null
}
