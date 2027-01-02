// From the records of the measuring tool and the events of one run to the values of that run. Calculates only: no file, no clock, no process.
import { RULES } from './rules.mjs'

/** The records, one per line. A tool that was stopped may leave half a line at the end; a broken line elsewhere is counted. */
export function read(text) {
  const lines = text.split('\n'), records = []
  let broken = 0
  lines.pop()
  for (const line of lines) try { records.push(JSON.parse(line)) } catch { broken++ }
  return { records, broken }
}
/** Only numbers: Number.isFinite alone would do, but the comparisons of this language also take texts, and count what is missing as zero. */
export const real = (...list) => list.every((one) => typeof one === 'number' && Number.isFinite(one))
/** Has a record every value that is calculated with? What is missing would otherwise count as zero. */
const WHOLE = {
  new: (one) => real(one.at, one.n, one.pid, one.made, one.parent) && typeof one.name === 'string' && typeof one.place === 'string', exit: (one) => real(one.at, one.n, one.cpu) && typeof one.final === 'boolean', lost: (one) => real(one.at),
  check: (one) => real(one.at) && Array.isArray(one.p), s: (one) => real(one.at, one.utc, one.width, one.tool, one.job?.total, one.machine?.free, one.machine?.limit, one.machine?.commit) && Array.isArray(one.p) && one.p.every((row) => row.length === 4 && real(...row))
}
WHOLE.mark = (one) => WHOLE.s(one) && typeof one.name === 'string'
/** How many records are not whole, out of order, said twice, or do not list exactly the processes that began and have not ended. */
export function flaws(records) {
  const alive = new Set(), began = new Set(), names = new Set()
  let found = 0, last = -Infinity
  for (const one of records) {
    if (!WHOLE[one?.t]?.(one) || one.at < last) { found++; continue }
    last = one.at
    if (one.t === 'new') { if (began.has(one.n)) found++; began.add(one.n); alive.add(one.n) }
    if (one.t === 'exit' && !alive.delete(one.n)) found++
    if ((one.t === 's' || one.t === 'mark') && (one.p.length !== alive.size || new Set(one.p.map(([n]) => n)).size !== alive.size || !one.p.every(([n]) => alive.has(n)))) found++
    if (one.t === 'mark') { if (names.has(one.name)) found++; names.add(one.name) }
  }
  return found
}
/** Of the looks at one process, the first at which it stood still: both values before and after within one percent. Chosen without regard to the official value. */
export const calmest = (rows) => { const all = new Map(); for (const row of rows) { const [n, ws, commit, , , ws2, commit2] = row, calm = real(ws, commit, ws2, commit2) && Math.abs(ws - ws2) <= ws / 100 && Math.abs(commit - commit2) <= commit / 100; if (!all.has(n) || (calm && !all.get(n).calm)) all.set(n, { row, calm }) } return [...all.values()].map(({ row, calm }) => calm ? row : [row[0], ...Array(6).fill(null)]) }
const sorted = (list) => [...list].sort((a, b) => a - b)
export const median = (list) => { const all = sorted(list), half = all.length >> 1; return !all.length ? null : all.length % 2 ? all[half] : (all[half - 1] + all[half]) / 2 }
export const percentile = (list, part) => { const all = sorted(list); return all.length ? all[Math.max(0, Math.ceil(part * all.length) - 1)] : null }

/**
 * To whom each process belongs. facts: server {pid}, standIns [{pid, made}], drivers [pid] and begun, the time when the product was started, all as the container saw them.
 * main and attached are the product. By the place of its program first, then by what was recorded, then by its parent.
 */
export function classify(news, { server, standIns, drivers, begun }) {
  const classes = new Map()
  const standIn = (one) => standIns.some(({ pid, made }) => pid === one.pid && Math.abs(made - one.made) < 2000)
  const withStandIn = new Set(news.filter(standIn).map((one) => one.parent)) // The wrapper that started a stand-in.
  for (const one of news) { // In the order in which they were seen, so parents come first.
    const parent = classes.get(one.parent)
    let name
    if (server && one.pid === server.pid && one.made <= server.seen) name = 'main'
    else if (one.place === 'product' || one.place === 'parts') name = 'attached'
    else if (drivers.includes(one.pid)) name = 'driver'
    else if (standIn(one)) name = 'stand-in'
    else if (/^cmd\.exe$/i.test(one.name) && withStandIn.has(one.n)) name = 'stand-in'
    else if (one.made < begun && parent !== 'driver') name = 'base'
    else if (parent === 'main') name = 'attached' // A program of Windows that the product started.
    else if (parent) name = parent
    else name = 'unknown'
    classes.set(one.n, name)
  }
  return classes
}
const PRODUCT = ['main', 'attached']
export const CLASSES = [...PRODUCT, 'stand-in', 'driver', 'base', 'unknown']
const within = (one, [begin, end]) => one.at >= begin && one.at + one.width <= end
const crosses = (one, edge) => one.at < edge && one.at + one.width > edge

/** Is this a range that may be used: its least and its most, no further apart than the plan allows? */
export const firm = (range, most) => Array.isArray(range) && range.length === 2 && real(...range) && range[0] >= 0 && range[0] <= range[1] && range[1] - range[0] <= most + 1e-9
export const widths = (part, rules = RULES) => ({ cpu: rules.width.cores * rules.seconds[part], unseen: rules.width.unseen })
/**
 * The CPU seconds of some classes, and the number of processes never seen, between the two edges: [least, most]. From the raw values of a result alone, so that anyone can do it again.
 * raw: clock [least, most of the time of the container minus that of the tool], edges [{at: [earliest, latest], before, after}] with looks {at, width, total, cpu: [[n, ms]]}, processes [[n, class, made, first seen, 1 if its parent is known, ms when it was first read]].
 */
export function recount({ clock: [low, high], edges, processes }, only) {
  const all = processes.map(([n, name, made, seen, child, first]) => ({ n, name, seen, first, from: made - high - 1, to: child ? made + 1 - low : Math.max(made + 1 - low, seen) })) // When it came into the job. A child is born in it; of another, only that it was in it when it was seen. 1: both clocks are cut to whole ms.
  const [start, end] = edges.map((edge) => { const before = new Map(edge.before.cpu), after = new Map(edge.after.cpu); return { least: ({ n }) => before.get(n) ?? 0, most: ({ n, from, first }) => from > edge.at[1] ? 0 : after.get(n) ?? first ?? Infinity } })
  const mine = all.filter(({ name }) => only.includes(name)), sum = (get) => mine.reduce((total, one) => total + Math.max(0, get(one)), 0) / 1000
  // What the job counted by one look, without all that were ever seen and came before it. Those of which it is not known whether they came before it make the range wider.
  const missed = ({ at, width, total }) => { const sure = all.filter((one) => one.seen <= at || one.to <= at), open = all.filter((one) => !sure.includes(one) && one.from <= at + width); return [total - sure.length - open.length, total - sure.length] }
  const [[before, after], [before2, after2]] = edges.map((edge) => [missed(edge.before), missed(edge.after)])
  return { cpu: [sum((one) => end.least(one) - start.most(one)), sum((one) => end.most(one) - start.least(one))], unseen: [before, after, before2, after2].every(([, most]) => most >= 0) ? [Math.max(0, before2[0] - after[1]), after2[1] - before[0]] : null } // Fewer counted than seen: the count is not to be trusted.
}

/** Everything of one run that later steps need. problems: {kind: 'collection' | 'product', part: 'idle' | 'load', word}. */
export function measureRun({ records, broken = 0, facts, rules = RULES }) {
  const news = records.filter(({ t }) => t === 'new'), samples = records.filter(({ t }) => t === 's'), looks = records.filter(({ t }) => t === 's' || t === 'mark'), marks = new Map(records.filter(({ t }) => t === 'mark').map((one) => [one.name, one]))
  broken += flaws(records)
  const classes = classify(news, facts), problems = [], add = (kind, part, word) => problems.push({ kind, part, word })
  // The value of each process at a record: what it had used by then, also when it had ended before.
  const ended = new Map(), at = new Map(), first = new Map()
  for (const one of records) {
    if (one.t === 'exit') ended.set(one.n, one.cpu)
    if (one.t === 's' || one.t === 'mark') { at.set(one, new Map([...ended, ...one.p.map(([n, cpu]) => [n, cpu])])); for (const [n, cpu] of at.get(one)) if (!first.has(n)) first.set(n, cpu) }
  }
  const same = (one) => real(one.pid, one.made) && news.find((other) => other.pid === one.pid && Math.abs(other.made - one.made) < 2000)
  const sum = (map, only) => { let all = 0; for (const [n, cpu] of map) if (!only || only.includes(classes.get(n))) all += cpu; return all }
  const used = (from, to, only) => sum(at.get(to), only) - sum(at.get(from), only)
  const held = (one, column, only) => one.p.reduce((all, row) => all + (!only || only.includes(classes.get(row[0])) ? row[column] : 0), 0)
  const memory = {}, edgeCount = (bounds) => samples.filter((one) => bounds.some((edge) => crosses(one, edge))).length
  const memoryRow = (one, selected) => [one.at, one.width, Number(selected), held(one, 3, PRODUCT), ...CLASSES.map((name) => held(one, 2, [name]))]
  const ws = ([, , , , main, attached]) => main + attached
  const commit = (row) => row[3]

  const server = news.find((one) => classes.get(one.n) === 'main')
  /** One part between its two edges, each [earliest, latest] in the time of the tool. What the looks just before and just after an edge say is kept, and every value is the least and the most that it can have been. */
  const span = (part, edges, window) => {
    const gone = [`${part}-start`, `${part}-end`].find((name) => !marks.has(name)), seconds = rules.seconds[part]
    if (gone) { add('collection', part, `no-${gone}`); return null }
    const sides = edges.map(([from, to]) => [looks.findLast((one) => one.at + one.width <= from), looks.find((one) => one.at >= to)]), [[initial], [, final]] = sides
    if (sides.flat().some((one) => !one)) { add('collection', part, 'edge-not-seen'); return null }
    const inside = samples.filter((one) => one.at > initial.at && one.at < final.at), all = [...new Set([...sides.flat(), ...inside])].sort((a, b) => a.at - b.at)
    if (!server || !all.every((one) => one.p.some(([n]) => n === server.n))) add('collection', part, 'server-not-seen') // Without it, every sum is smaller than it was, down to nothing.
    if (records.some((one) => one.at <= final.at && (one.t === 'lost' || (one.t === 'exit' && !one.final && one.at > initial.at)))) add('collection', part, 'process-not-read') // To whom it belongs, or what it used in the end, is not known.
    // For memory and missing samples, the whole reading must be within the part for every clock offset.
    const bounds = [edges[0][1], edges[1][0]], complete = samples.filter((one) => within(one, bounds))
    const steady = window && [window[0] + offset - clock[0] + 1, window[1] + offset - clock[1] - 1]
    const rows = memory[part] = complete.map((one) => memoryRow(one, part === 'idle' || Boolean(steady && within(one, steady))))
    const selected = rows.filter((row) => row[2] === 1), peak = (get) => rows.length ? Math.max(...rows.map(get)) : null
    const gap = Math.max(...all.slice(1).map((one, i) => one.at - all[i].at)), lost = Math.max(0, (seconds - complete.length) / seconds)
    if (gap >= rules.collection.gapMs || lost >= rules.collection.lostPart) add('collection', part, 'gaps')
    const [begin, end] = window ?? [initial.at, final.at], some = inside.filter((one) => one.at >= begin && one.at <= end)
    const look = (one) => ({ at: one.at, width: one.width, total: one.job?.total, cpu: [...at.get(one)] }), raw = { clock, edges: edges.map((one, i) => ({ at: one, before: look(sides[i][0]), after: look(sides[i][1]) })), processes: news.map((one) => [one.n, classes.get(one.n), one.made, one.at, one.parent >= 0 ? 1 : 0, first.get(one.n) ?? null]) }
    const { cpu, unseen } = recount(raw, PRODUCT), limits = widths(part, rules)
    if (!firm(cpu, limits.cpu)) add('collection', part, 'cpu-width')
    if (!firm(unseen, limits.unseen)) add('collection', part, 'unseen-width')
    const rates = some.slice(1).map((one, i) => used(some[i], one, PRODUCT) / (one.at - some[i].at))
    return {
      seconds, cpu, unseen, byClass: Object.fromEntries(CLASSES.map((name, i) => [name, { cpu: recount(raw, [name]).cpu, ws: median(selected.map((row) => row[4 + i])) }])), // unseen: processes that Windows counted in the job and the tool never saw.
      ws: median(selected.map(ws)), commit: median(selected.map(commit)), wsPeak: peak(ws), commitPeak: peak(commit),
      cores: some.length > 1 ? used(some[0], some.at(-1), PRODUCT) / (some.at(-1).at - some[0].at) : null, coresP95: percentile(rates, 0.95), gap, lost, samples: complete.length, edgeSamples: { part: edgeCount(bounds), steady: steady ? edgeCount(steady) : null }, tool: (final.tool - initial.tool) / 1000, raw
    }
  }

  // Events carry the time of the container, and the tool its own: the difference must stay the same.
  const offsets = looks.map((one) => one.utc - one.at), offset = median(offsets), clock = [Math.min(...offsets), Math.max(...offsets)], slack = clock[1] - clock[0], jumped = slack > rules.collection.clockMs
  const mine = (utc) => utc - offset // slack: by so much the clock itself moved: always added against the product.
  if (broken) for (const part of ['idle', 'load']) add('collection', part, 'broken-lines')
  if (facts.server && (!real(facts.server.pid, facts.server.seen, facts.begun, ...facts.drivers) || !news.some(({ pid }) => facts.drivers.includes(pid)))) for (const part of ['idle', 'load']) add('collection', part, 'not-identified') // By these the processes are told apart.
  // The idle part begins with the look of its mark. The load begins with the request itself, wherever the marks are.
  const quiet = marks.get('idle-start')?.at, asked = facts.asked, idle = span('idle', [0, rules.seconds.idle].map((after) => [quiet + after * 1000, quiet + after * 1000]))
  if (idle && real(asked) && quiet + rules.seconds.idle * 1000 > asked - clock[1] - 1) add('collection', 'idle', 'mark-after-ask')
  const result = { idle, load: null, base: null, problems, memory, unknown: news.filter((one) => classes.get(one.n) === 'unknown').length, late: null, received: null, evidence: null }
  const begin = marks.get('load-start')
  if (facts.load && facts.server && begin) {
    const wanted = rules.loads[facts.load], { children } = facts
    // What the stand-ins told of each other or of the product, also what came only after the last step.
    for (const { who, word } of facts.faults) if (who !== 'reader') add(word === 'script-fault' ? 'collection' : 'product', 'load', `${who}-${word}`)
    const numbers = new Set(children.map(({ number }) => number)), plan = rules.child
    if (numbers.size < children.length || children.some(({ number }) => !(number >= 1 && number <= wanted.children))) add('collection', 'load', 'children-mixed')
    for (const one of children) { // Each step by the one who did it, in the only possible order. Another run, or a mixed-up value, shows here.
      const steps = [facts.asked, one.asking, one.started, one.ended, one.delivered].filter((each) => each !== undefined && each !== null)
      if (steps.some((each, i) => !real(each) || (i > 0 && each < steps[i - 1]))) add('collection', 'load', `child-${one.number}-time-order`)
      if (one.ended && (one.texts !== plan.texts || one.tools !== plan.tools)) add('collection', 'load', `child-${one.number}-not-all-sent`)
      if (one.received === 'match' && (one.gotTexts !== plan.texts || one.gotTools !== plan.tools || one.why !== '-')) add('collection', 'load', `child-${one.number}-receipt`)
    }
    if (children.length === wanted.children && (facts.standIns.length < wanted.parents + wanted.children || facts.standIns.some((one) => !same(one)))) add('collection', 'load', 'stand-in-not-seen')
    const starts = children.map((one) => mine(one.started)).filter(Number.isFinite), last = Math.max(...starts), lastStart = last + offset, window = starts.length === wanted.children && !jumped ? [last + rules.seconds.steadyAfter * 1000, last + (rules.seconds.steadyAfter + rules.seconds.steady) * 1000] : undefined
    // The limits of the product: between two times of the same clock, each taken by the one who did it. The marks of the tool play no part.
    const since = (from, utc) => utc - from + slack
    if (!real(facts.asked)) add('collection', 'load', 'no-ask')
    else for (const [name, part] of [['idle-end', 'idle'], ['load-start', 'load']]) if (marks.get(name) && marks.get(name).at + marks.get(name).width > mine(facts.asked)) add('collection', part, 'mark-after-ask')
    if (jumped) add('collection', 'load', 'clock')
    else if (real(facts.asked)) {
      for (let i = 1; i <= wanted.children; i++) {
        const one = children.find(({ number }) => number === i)
        if (!one?.started || !(since(facts.asked, one.started) <= rules.product.startSeconds * 1000)) add('product', 'load', `child-${i}-not-started`)
        else if (!one.ended || (starts.length === wanted.children && one.ended - slack < lastStart + (rules.seconds.steadyAfter + rules.seconds.steady) * 1000)) add('product', 'load', `child-${i}-not-beside`)
        else if (!one.reported) add('product', 'load', `child-${i}-no-report`)
        else if (!one.delivered || !(since(facts.asked, one.delivered) <= rules.seconds.load * 1000)) add('product', 'load', `child-${i}-not-delivered`)
        else if (one.received === 'differs') add('product', 'load', `child-${i}-received-differs-${one.why}`)
      }
      const asking = children.map((one) => one.asking) // The first child began after its parent asked for it, never before.
      if (starts.length && !real(...asking)) add('collection', 'load', 'no-asking')
      else if (starts.length && since(Math.min(...asking), lastStart) > rules.product.spreadSeconds * 1000) add('product', 'load', 'starts-far-apart')
    }
    if (real(asked)) result.load = span('load', [0, rules.seconds.load].map((after) => [asked + after * 1000 - clock[1] - 1, asked + after * 1000 + 1 - clock[0]]), window)
    if (result.load && !window) Object.assign(result.load, { ws: null, commit: null, cores: null, coresP95: null }) // No steady part.
    const worst = (name) => children.length === wanted.children && children.every((one) => real(one[name])) ? Math.max(...children.map((one) => one[name])) : null // One that is missing may be the latest.
    result.late = { clock: worst('lateP95'), pipe: worst('pipeP95') }
    const words = children.map((one) => one.received ?? 'unread')
    result.received = children.length < wanted.children ? 'unread' : words.every((word) => word === 'match') ? 'match' : ['differs', 'unread', 'partly'].find((word) => words.includes(word)) ?? 'unread'
    result.evidence = {
      markBeforeAsk: Math.round(mine(facts.asked) - begin.at), slack, beside: window ? [window[0] - begin.at, window[1] - begin.at].map(Math.round) : null, sent: children.map((one) => [one.number, one.texts, one.tools]), gotten: children.map((one) => [one.number, one.gotTexts ?? null, one.gotTools ?? null, one.received ?? 'unread', one.why ?? '-']),
      started: children.map((one) => [one.number, Math.round(one.started - facts.asked)]), delivered: children.map((one) => [one.number, one.delivered ? Math.round(one.delivered - facts.asked) : null]), wakes: facts.wakes
    }
    const tail = marks.get('tail-end')
    if (tail) {
      const bounds = [tail.at - rules.seconds.left * 1000, tail.at]
      memory.left = samples.filter((one) => within(one, bounds)).map((one) => memoryRow(one, true))
      result.leftEdgeSamples = edgeCount(bounds)
    }
    result.left = memory.left?.length && real(idle?.ws, idle?.commit) ? { ws: median(memory.left.map(ws)) - idle.ws, commit: median(memory.left.map(commit)) - idle.commit } : null
  } else if (facts.load && !facts.stopped) add('collection', 'load', 'no-load-start')
  if (facts.stopped) { // What is missing then, the product ended, and not the tool.
    for (let i = problems.length; i--;) if (problems[i].word.startsWith('no-')) problems.splice(i, 1)
    if (!idle) add('product', 'idle', facts.stopped)
    if (facts.load) add('product', 'load', facts.stopped)
  }
  const during = (at) => ['idle', 'load'].find((part) => marks.get(`${part}-start`)?.at <= at && at <= marks.get(`${part}-end`)?.at) ?? null
  const free = Math.min(...records.filter((one) => one.machine).map((one) => one.machine.free))
  if (free < rules.product.freeBytes) add('product', 'load', 'memory-low')
  result.machine = { looks: (idle?.samples ?? 0) + (result.load?.samples ?? 0), free, room: Math.min(...records.filter((one) => one.machine).map((one) => one.machine.limit - one.machine.commit)) }
  // To start the product: from its start to the end of the first part after it.
  const ready = marks.get('ready'), start = marks.get('base-end')
  result.start = ready && start ? { seconds: (ready.at - start.at) / 1000, cpu: used(start, ready, PRODUCT) / 1000 } : null
  result.standIns = facts.standIns.map((one) => { const found = same(one), last = found && Math.max(ended.get(found.n) ?? 0, ...records.filter((r) => r.p && r.t !== 'check').flatMap((r) => r.p.filter(([n]) => n === found.n).map(([, cpu]) => cpu))); return { declared: one.cpu ?? null, seen: last ?? null } })
  result.checks = ['idle', 'load'].map((part) => ({ part, rows: calmest(records.filter(({ t, at }) => t === 'check' && during(at) === part).flatMap(({ p }) => p)).map(([n, ...values]) => [classes.get(n), ...values]) }))
  result.processes = Object.fromEntries(CLASSES.map((name) => [name, [...classes.values()].filter((one) => one === name).length]))
  return result
}
