// A request is one unit at the network entrance and one shared DB slot.
// Committed writes also generate a downstream job. No real request is made.
export const defaults={seconds:120,net:24,db:12,limit:200,period:20,phase:0,batch:40}

export function example(span=1){
  if(!Number.isInteger(span)||span<1||span>20) throw RangeError('arrival span')
  // Identical order and volume in each of six 20-second windows. The groups
  // represent independent work, not 40 answers to the same question.
  const items=[]
  for(let base=0;base<120;base+=20) {
    for(let group=0;group<20;group++) {
      const t=base+Math.floor(group*span/20)
      for(let i=0;i<9;i++) items.push({t,kind:i<7?'read':'write',
        key:i<4?'一覧更新':i<7?'詳細照会':'返信確定'})
    }
  }
  return items
}

export function p95(values){
  if(!values.length) return null
  const sorted=[...values].sort((a,b)=>a-b)
  return sorted[Math.ceil(0.95*sorted.length)-1]
}

export function simulate(events,options={}){
  const config={...defaults,...options}
  const {seconds,net,db,limit,period,phase,batch}=config
  for(const [key,value] of Object.entries(config)){
    if(!Object.hasOwn(defaults,key)||!Number.isSafeInteger(value)||
      value<(['phase','batch'].includes(key)?0:1)) throw RangeError('invalid '+key)
  }
  if(seconds>86400||phase>=period) throw RangeError('invalid time window')
  if(!Array.isArray(events)) throw TypeError('events')
  const arrivals=Array.from({length:seconds},()=>[])
  for(const event of events) {
    if(!Number.isInteger(event?.t)||event.t<0||event.t>=seconds||
       !['read','write'].includes(event.kind)||typeof event.key!=='string'||!event.key.trim())
      throw TypeError('invalid event')
    arrivals[event.t].push(event)
  }
  // Three cursors: received, crossed the link, served.
  const fifo=[], committed=[], rows=[], servedWait=[], jobAge=[]
  let moved=0, served=0, finished=0, running=0, refused=0
  let peakNet=0,peakDb=0,peakStock=0,peakIn=0,maxAge=0
  for(let t=0;t<seconds;t++){
    for(const event of arrivals[t]) fifo.push(event)
    moved+=Math.min(net,fifo.length-moved)
    const due=t%period===phase
    if(due&&!running) running=Math.min(batch,committed.length-finished)
    const drained=Math.min(db,running)
    running-=drained
    for(let i=0;i<drained;i++) jobAge.push(t-committed[finished++])
    let read=0,write=0,rejected=0
    for(let slots=db-drained;slots>0&&served<moved;slots--){
      const event=fifo[served++]
      if(event.kind==='read') read++
      else if(committed.length-finished>=limit) {rejected++;refused++;continue}
      else {write++;committed.push(t)}
      servedWait.push(t-event.t)
    }
    const stock=committed.length-finished
    const oldest=stock?t-committed[finished]:0
    const netWait=fifo.length-moved, dbWait=moved-served
    peakNet=Math.max(peakNet,netWait)
    peakDb=Math.max(peakDb,dbWait)
    peakStock=Math.max(peakStock,stock)
    peakIn=Math.max(peakIn,arrivals[t].length)
    maxAge=Math.max(maxAge,oldest)
    rows.push({t,arrivals:arrivals[t].length,netWait,dbWait,read,write,rejected,
      drained,stock,running,oldest,due})
  }
  return {rows,peakNet,peakDb,peakStock,peakIn,maxAge,refused,finished,
    writes:committed.length,completed:servedWait.length,waiting:fifo.length-served,
    p95Wait:p95(servedWait),p95Job:p95(jobAge),endStock:committed.length-finished}
}

// Extend one synthetic 120 s pattern to 20 minutes without resetting either
// queue, the batch schedule or the running reservation between windows.
export function outlook(span,options={}){
  const source=example(span)
  const events=Array.from({length:10},(_,i)=>source.map(e=>({...e,t:e.t+120*i}))).flat()
  const run=simulate(events,{...options,seconds:1200})
  return {firstRejected:run.rows.find(x=>x.rejected)?.t??null,
    stocks:run.rows.filter(x=>x.t%120===119).map(x=>x.stock),
    waiting:run.waiting, refused:run.refused, oldest:run.rows.at(-1).oldest}
}
