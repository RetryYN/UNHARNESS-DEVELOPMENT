import {rollingDrain} from './rolling.mjs'

// Offline only. Use one controller per continuous replay, not per wave.
// Capacity is an experiment input, not a way to change a live allowance.
export function adaptive({mode='fifo',capacity=40,deadline=180,eco=false}={}) {
  if(!['fifo','deferRefresh','batchOnly'].includes(mode) ||
      typeof eco!=='boolean' || !Number.isSafeInteger(deadline) || deadline<=0) throw RangeError('policy')
  const defer = mode==='deferRefresh'
  const take=rollingDrain(1,capacity)
  let busy=false, keepTiming=false
  let since=null, burst=-Infinity, last=-Infinity, readAt=-Infinity

  function admit(t,n,db,net,stock,reads,standard=true) {
    if(reads) readAt=t
    if(n) {
      // The six operations and two input ticks matter. A partial initial
      // window shorter than 7 ticks cannot drain anything. With 16+ ticks
      // the original order can already fit 40 in the reference burst.
      if(standard && n>=db && db===18 && net===18 && t-last>=12 && t-burst>=20) {
        const partial=(deadline-t)%20
        keepTiming=partial<7 || partial>=16
        if(mode!=='batchOnly' && !keepTiming && t-readAt>=20 && stock<db*1.5) {
          busy=stock>0
          burst=t
        }
      }
      if(t-last>=20 && n<db) keepTiming=false
      last=t
    }
    const age=t-burst
    if(age<8) {
      // Use the spare half-ticks between dependent reads only on an empty queue.
      let starts=0
      if(age===0) starts=db
      else if(defer && age===2) starts=12
      else if(!defer && !busy && (age===1 || age===3)) starts=9
      return {starts,pause:defer}
    }
    // Only independent refresh reads can be held across the end of a busy window.
    if(defer && age>=18 && age<20) return {starts:n,pause:true}
  }

  function drain(t,pending,db) {
    const age=t-burst
    if(since===null) since=t
    // A write becomes eligible on the tick after it is committed. Keep the
    // original three-second delay for mixed traffic; subsequent arrivals never reset it.
    let wait=3
    if(!keepTiming && t-readAt>=20) {
      if(age<9 || pending>=db) wait=1
      else if(eco && age>=20) wait=pending>=db/2 ? 2 : 4
      else if(pending*3>=db*2) wait=2
    }
    // With unfinished work at a second burst, coalesce the two small
    // releases. The pause is at most five ticks and never crosses the deadline.
    if(busy && t-readAt>=20 && (defer ? age===6 : age>=15 && age<20) &&
       t+(defer?1:20-age)<deadline) return 0
    if(t-since+1<wait) return 0
    // Leave capacity for the second cohort's writes during the first two drains.
    const n=take(t,pending,age<8 && !busy ? Math.min(db,defer?6:9) : db)
    if(n===pending) since=null
    return n
  }
  return {admit,drain}
}
