// Offline policy for one replay. The first eligible tick is one second after a write.
// Coalesce arrivals behind that first write. Later arrivals cannot postpone the timer.
export function rollingDrain(wait, capacity=40) {
  if (!Number.isSafeInteger(wait) || wait < 1) throw RangeError('wait')
  if (!Number.isSafeInteger(capacity) || capacity<1) throw RangeError('capacity')
  const recent = []
  let due = null, room = capacity
  return (t, pending, db) => {
    if (due === null) due = t + wait - 1
    if (t < due) return 0
    while (recent.length && recent[0].t <= t - 20) room += recent.shift().n
    const n = Math.min(room, pending, db)
    if (n) recent.push({t,n})
    room -= n
    if (n === pending) due = null
    return n
  }
}
