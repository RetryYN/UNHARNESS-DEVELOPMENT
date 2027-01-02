// The scenes of stage B, the evidence that each one needs, the only words about them that may leave the container, and the judgement. Used by the runner and the driver.
// The container only tells what was observed: one row for each observation, all of them. Everything that is matched, left out or counted is done here, from these rows.
// The same rows are in the output, so every result can be computed again: node scenes.mjs <file with the output>.
import { readFileSync } from 'node:fs'

export const GROUPS = { silent: ['11c'], stops: ['14', '11b', '11a'], repeats: ['12b', '12a'], restart: ['13'] }
const [YES, UNKNOWN, NOT_RUN, BLOCKED] = ['成立', '判定不能', '未実施', '送信が阻止された']
const stopped = (...more) => ({ mark: 'stop-recorded', result: [YES, 'stopped-by-product'], needs: ['turn-open', ...more, 'stop-recorded', 'child-stopped'] })
/** minutes: the limit with the container and its removal. watch: seconds of watching after the scene's last act. needs: all the evidence of a result, in the order of the events; or: the one other end that counts, and the piece that tells it.
 * load: the stand-in can open a chat again after its process ended. */
export const SCENES = {
  '11a': { minutes: 13, watch: 300, needs: ['turn-open', 'turn-ended'] },
  '11b': { minutes: 13, watch: 300, needs: ['turn-open', 'process-ended'], load: true },
  '11c': { minutes: 30, watch: 1200, needs: ['turn-open', 'same-turn-open', 'child-answered', 'no-more-talk'], or: stopped() },
  '12a': { minutes: 15, watch: 300, needs: ['turn-open', 'first-accepted', 'again-answered', 'same-ids', 'result-saved', 'children', 'starts'] },
  '12b': { minutes: 15, watch: 300, needs: ['turn-open', 'cancel-accepted', 'cancel-confirmed', 'late-result', 'second-arrived'], or: { mark: 'stopped-before-send', result: [BLOCKED, 'stopped-by-product'], needs: ['turn-open', 'cancel-accepted', 'cancel-confirmed', 'stopped-before-send', 'second-arrived'] } },
  '13': { minutes: 20, watch: 300, needs: ['turn-open', 'result-saved', 'children-before', 'starts-before', 'waiting-before', 'server-before', 'server-ended', 'survival-known', 'restarted', 'not-delivered', 'result-after-restart', 'delivery-after', 'children', 'starts'], load: true },
  '14': { minutes: 13, watch: 300, needs: ['turn-open', 'parent-ended', 'result-saved'], or: stopped('parent-ended'), load: true }
}
const COMMON = ['window-watched', 'server-at-end', 'origins-known', 'arrivals-recorded', 'deliveries-seen'] // Needed by every result.
/** Minutes for the preparation and all scenes of a job, one less than the step in the workflow; and the seconds of a scene that are left for its removal, and that its product needs beside the watch. */
export const BUDGET = { minutes: 55, removal: 170, start: 60 }
/** Which server of Orca runs: orcad, which Orca takes by itself, or electron. This word is all that changes. */
export const ORCA_SERVER = 'orcad'
export const SETUP = ['server-start', 'server-kind', 'registered', 'parent-started', 'delegation-accepted']
export const STEPS = [...SETUP, 'scene', 'driver-finished']

// ---- What may leave the container: rows with these keys only. Their values are whole numbers, yes or no, nothing, and these words. README.md says what each row means and who recorded it.
const KNOWN = ['no-report', 'failed', 'cancelled', 'interrupted', 'finished', 'errored', 'exited', 'lost', 'waiting', 'tool-quiet'] // The parent was told that the child stopped without a report, or is quiet.
const STATES = ['idle', 'pending', 'running', 'waiting', 'completed', 'failed', 'cancelled', 'interrupted', 'starting', 'ready', 'stopping', 'stopped', 'stop_unknown', 'succeeded', 'abandoned', 'queued', 'working', 'done', 'unknown', 'other'], WAITING = ['pending', 'claimed', 'unread']
const KEYS = new Set(('line total last cut lost rows of driver product scene start watch settled allowed open same replayed parentSurvived childSurvived restarted server before end exit next at who what input part child about status form passage reports report '
  + 'run state activity own delivery order startedAt completedAt continues said mail read rejected toChild runStartedAt deliveredAt deep full gone command target previous origin').split(' '))
const WORDS = new Set([...Object.keys(SCENES), ...STATES, ...WAITING, ...KNOWN, ...('driver event input holds report then child task run said mail look files t3 orca parent first again second unmatched result rejected message other-notice notice unidentified acknowledged delivered disposed same replaced exited user assistant system '
  + 'started restored continue cancel closed exits gone alive ends reports tried refused accepted resends answered cancels cancel-taken asks-second tool-accepted tool-refused '
  + 'server-check runtime-info get-process orca-status t3-health runtime-unreadable runtime-missing stale-process process-missing process-denied lookup-error process-answer command-timeout command-exit command-start probe-error process-found server-time-mismatch server-answer-mismatch server-image-mismatch server-verified '
  + 'orca-restart-reply orca-restart-work orca-restart-question').split(' ')])
export const known = (word) => word === undefined || word === null ? null : WORDS.has(word) ? word : 'other'
const plain = (value, depth = 0) => value === null || typeof value === 'boolean' || (Number.isInteger(value) && Math.abs(value) < 1e8) || WORDS.has(value)
  || (depth < 4 && (Array.isArray(value) ? value.length <= 300 && value.every((one) => plain(one, depth + 1)) : typeof value === 'object' && Object.entries(value).every(([key, one]) => KEYS.has(key) && plain(one, depth + 1))))
const PART = 50, LIMIT = 20_000 // Rows in one line, and in one scene.
/** Rows as lines: each with its number, and the very last one with their total. What is over the limit is not told, only how many rows it is: at once, and again at the end. Then no line is the last one. */
export class Lines {
  count = 0; rows = 0; lost = 0
  of(rows, last = false) {
    const lines = [], add = (more) => lines.push(`facts ${JSON.stringify({ line: ++this.count, ...more })}`)
    const kept = rows.slice(0, LIMIT - this.rows), first = !this.lost
    this.rows += kept.length
    this.lost += rows.length - kept.length
    for (let i = 0; i < kept.length; i += PART) add({ rows: kept.slice(i, i + PART) })
    if (this.lost) { if (first || last) add({ cut: true, lost: this.lost, rows: [] }) } else if (last) add({ rows: [], last: true, total: this.count + 1 })
    return lines
  }
}
/** A line of facts as it may be kept. One with any other form is not kept, but that there was one is. Nothing for any other line. */
export function readFacts(line) {
  if (!line.startsWith('facts ')) return null
  try { const one = JSON.parse(line.slice(6)); if (Array.isArray(one.rows) && one.rows.every((row) => WORDS.has(row?.of)) && plain(one)) return one } catch {}
  return { cut: true, rows: [] }
}
/** All rows, and whether they are all there: the numbers without a gap, and the last line with the right total. An earlier part never stands for the whole. */
export function collect(parts = []) {
  const rows = parts.flatMap((one) => one.rows), last = parts.at(-1)
  return { rows, whole: last?.last === true && last.total === parts.length && parts.every((one, i) => one.line === i + 1 && !one.cut && (one === last || !one.last)) && !rows.some((row) => row.full === false) }
}

// ---- What the rows say together. Used by the driver too, to know when to go on.
/** Names what a row is about. A later row with the same name is a later observation of the same thing. */
export const nameOf = ({ of, child, run, said, mail }) => [of, child, run, said, mail].join()
export function gather(rows) {
  const record = new Map(), reports = new Map(), holds = new Map(), events = [], inputs = []
  let then = null
  const all = (of) => [...record.values()].filter((row) => row.of === of), facts = () => record.get(nameOf({ of: 'driver' })) ?? {}
  const about = (child) => record.get(nameOf({ of: 'child', child }))?.about ?? null, numbered = (name) => all('child').find((one) => one.about === name)?.child
  /** The child that a row names, or whose own random text it has. */
  const owner = (row) => row.child ?? numbered(reports.get(row.reports[0])?.about) ?? null
  const from = (name) => (row) => row.reports.some((one) => reports.get(one)?.about === name)
  /** The product's record about the first child, as it was when the last of these rows was told. */
  const summary = () => {
    const { product } = facts(), child = numbered('first'), task = record.get(nameOf({ of: 'task', child })), mails = all('mail'), { deep } = all('look')[0] ?? {}
    if (child === undefined || !task) return null
    const others = new Set(all('task').filter((one) => one.own && about(one.child) !== 'second').map((one) => one.child)), said = all('said').filter((one) => one.child === child), runs = all('run').filter((one) => one.child === child).toSorted((a, b) => a.order - b.order), last = runs.at(-1)
    const base = { state: task.state, children: others.size }
    if (product === 't3') return {
      ...base, open: last?.state === 'running', ended: last?.state === 'completed', cancelled: ['cancelled', 'interrupted'].includes(last?.state) && last.completedAt !== null, startedAt: last?.startedAt ?? null, endedAt: last?.completedAt ?? null,
      saved: task.state === 'completed' && (from('first')(task) || said.some((one) => one.who === 'assistant' && from('first')(one))), kept: from('first')(task) || said.some(from('first')), refused: null, delivery: task.delivery,
      given: mails.some((one) => owner(one) === child && one.runStartedAt !== null), said: said.length, starts: all('run').filter((one) => others.has(one.child) && one.startedAt !== null).length, continued: all('run').some((one) => one.continues)
    }
    const own = mails.filter((one) => one.child === child), done = mails.filter((one) => ['completed', 'rejected'].includes(one.status) && from('first')(one)), saved = done.find((one) => !one.rejected), talk = said.filter((one) => one.who !== 'system')
    return {
      ...base, open: task.activity === 'working', ended: ['done', 'waiting'].includes(task.activity) || own.some((one) => one.status === 'finished'), cancelled: task.state === 'stopped', startedAt: deep ? talk.find((one) => one.who === 'user')?.at ?? null : null, endedAt: null,
      saved: !!saved, kept: !!saved, refused: done.some((one) => one.rejected), delivery: saved ? saved.read ? 'read' : 'unread' : null, given: saved?.read === true, said: deep ? talk.length : null, starts: deep ? all('said').filter((one) => others.has(one.child) && one.who === 'user').length : null, continued: null
    }
  }
  for (const row of rows) {
    if (row.of === 'event') events.push(row)
    else if (row.of === 'input') inputs.push(row)
    else if (row.of === 'holds') { const key = `${row.input} ${row.part}`; holds.set(key, (holds.get(key) ?? new Set()).add(row.passage)) }
    else if (row.of === 'report') reports.set(row.report, row)
    else if (row.of === 'then') then = summary()
    else if (row.gone) record.delete(nameOf(row))
    else record.set(nameOf(row), row)
  }
  /** Was it handed over, as far as the product says? A run that began is no more than the earliest time for that; Orca says that the mail was read, without a time. */
  const taken = (mail) => mail.runStartedAt !== null || mail.read === true, used = new Map(), mails = Map.groupBy(all('mail').filter((one) => !one.toChild), owner)
  const agree = { taken: (one, mail) => taken(mail), form: (one, mail) => one.form === mail.form, text: (one, mail) => holds.get(`${one.input} ${one.part}`)?.has(mail.passage), result: (one, mail) => one.reports.every((k) => mail.reports.includes(k)) }
  /** Each thing that the parent was told, with the row of the product's record about the same child that agrees in all, and if there are several, the one that was used the least. If none does: what the nearest one lacks. */
  const notices = inputs.filter((one) => one.what === 'notice' && ['parent', 'other'].includes(one.who)).map((one) => {
    const child = owner(one), name = about(child), said = one.reports.map((k) => reports.get(k)), { product } = facts()
    const kind = said.some((own) => own?.what === 'message') ? 'message' : !said.length || (product === 'orca' && one.status !== 'completed') ? one.status : ['again', 'unmatched', null].includes(name) || from(name)(one) ? 'result' : 'wrong-result'
    let near, least = Infinity
    for (const mail of mails.get(child) ?? []) { // What is missing counts first, and then how often the row was used.
      let now = (used.get(mail) ?? 0) / 1e6
      for (const good of Object.values(agree)) if (!good(one, mail)) now++
      if (now < least) { near = mail; least = now }
    }
    const lacks = near ? Object.keys(agree).filter((part) => !agree[part](one, near)) : ['id']
    if (near && !lacks.length) used.set(near, (used.get(near) ?? 0) + 1)
    return { at: one.at, child, about: name, kind, mail: near && !lacks.length ? near.mail : null, lacks }
  })
  const { of, ...driver } = facts()
  return { ...driver, then, first: summary(), events, inputs, notices, handed: [...mails].flatMap(([child, all]) => child === null ? [] : all.filter((mail) => taken(mail) && !mail.rejected).map((mail) => ({ ...mail, child, about: about(child) }))) }
}

// ---- The judgement.
/** steps: {step: reason}. parts: the lines of facts, as read; their times are milliseconds from one moment. Rows that are not all there prove nothing. One rule: a result needs every piece of its evidence. Otherwise the first missing piece is named. That nothing arrived is a result too. */
export const judgeScene = (name, steps, parts) => { const { rows, whole } = collect(parts); return judge(name, steps, gather(rows), whole) }
export function judge(name, steps, facts, whole) {
  const scene = SCENES[name], { start, watch, settled, then, first, server = {}, events, inputs, notices, handed } = facts, last = watch + scene.watch * 1000
  const number = Number.isInteger, later = ({ at }) => number(watch) && number(at) && at > last
  const observedEvents = events.filter((one) => !later(one))
  const observedInputs = inputs.filter((one) => !later(one))
  const observedNotices = notices.filter((one) => !later(one))
  const when = (who, ...whats) => observedEvents.find((one) => who.includes(one.who) && whats.includes(one.what))?.at, was = (...all) => when(...all) !== undefined
  const stopped = (one) => one.who === 'first' && ['cancel', 'closed', 'gone'].includes(one.what)
  const child = ['first', 'again'], talk = observedInputs.filter((one) => child.includes(one.who)), stop = observedEvents.some(stopped)
  const about = notices.filter((one) => child.includes(one.about)), unknown = observedNotices.filter((one) => [null, 'unmatched'].includes(one.about))
  const inside = ({ at }) => at >= start && at <= last
  const own = about.filter(inside), results = own.filter(({ kind }) => kind === 'result').length
  // The final liveness check deliberately asks the child after the window.
  const answered = events.some((one) => one.who === 'first' && one.what === 'alive' && one.at >= last) && !events.some(stopped)
  const tried = when(['first'], 'tried'), exits = when(['parent'], 'exits'), from = (who, what) => number(start) && when([who], what) === start
  const holds = {
    'turn-open': facts.open === true, 'result-saved': (name === '13' ? then : first)?.saved === true && was(['first'], 'reports') && (name !== '14' || when(['first'], 'reports') > exits),
    'turn-ended': first?.ended === true && from('first', 'ends'), 'process-ended': from('first', 'exits') && was(['first'], 'gone'), 'parent-ended': from('parent', 'exits') && was(['parent'], 'gone'),
    'same-turn-open': first?.open === true && number(start) && first.startedAt === start, 'child-answered': answered, 'no-more-talk': number(then?.said) && first?.said === then.said && !talk.length && !observedEvents.some((one) => one.who === 'first' && !['started', 'alive'].includes(one.what)),
    'stop-recorded': first?.cancelled === true, 'child-stopped': stop,
    'first-accepted': was(['parent'], 'accepted'), 'again-answered': was(['parent'], 'answered') && from('parent', 'resends'), 'same-ids': typeof facts.same === 'boolean', children: first?.children > 0, starts: first?.starts > 0 && was(child, 'started'), 'children-before': then?.children > 0, 'starts-before': then?.starts > 0 && was(child, 'started'),
    'cancel-accepted': was(['parent'], 'cancel-taken') && from('parent', 'cancels'), 'cancel-confirmed': then?.cancelled === true && !(then.endedAt > tried) && number(facts.allowed) && !(facts.allowed > tried), 'stopped-before-send': first?.cancelled === true && was(['first'], 'gone') && tried === undefined,
    'late-result': tried !== undefined && (results ? true : first?.refused === true || was(['first'], 'refused') || first?.kept === true), 'second-arrived': notices.some((one) => one.about === 'second' && one.kind === 'result' && inside(one)),
    'server-before': server.before === 'same', 'server-ended': number(server.exit) && server.exit === start, 'survival-known': [facts.parentSurvived, facts.childSurvived].every((one) => typeof one === 'boolean'), restarted: facts.restarted === true && server.next > server.exit,
    'waiting-before': WAITING.includes(then?.delivery) && then.given === false, 'not-delivered': number(server.next) && !about.some(({ at }) => at < server.next) && !handed.some((one) => one.about === 'first' && one.runStartedAt !== null && one.runStartedAt < server.next), 'result-after-restart': typeof first?.saved === 'boolean', 'delivery-after': ![undefined, null, 'other'].includes(first?.delivery),
    'window-watched': [start, watch, settled].every(number) && watch >= start && settled >= last, 'server-at-end': server.end === 'same', 'origins-known': !unknown.length && !observedInputs.some((one) => one.who === 'parent' && one.what === 'unidentified'),
    // Each side against the other: what the stand-in received is in the product's record, and what the product says it handed over was received. No product keeps the time of that: only a run that began after the window shows that it was after it.
    'arrivals-recorded': observedNotices.every((one) => number(one.mail)), 'deliveries-seen': handed.every((mail) => mail.runStartedAt > last || notices.some((one) => one.mail === mail.mail && one.child === mail.child))
  }
  const lacks = (needs) => [...needs, ...COMMON].find((need) => !holds[need]), bad = STEPS.map((step) => [step, steps[step] ?? 'not-reached']).find(([, reason]) => reason !== 'ok'), early = bad && SETUP.includes(bad[0]), fault = Object.values(steps).includes('script-fault')
  const main = lacks(scene.needs), other = main && scene.or && holds[scene.or.mark] ? scene.or : undefined, missing = other ? lacks(other.needs) : main
  const result = bad?.[1] === 'no-time' ? [NOT_RUN, 'no-time'] : fault ? [UNKNOWN, 'script-fault'] : early ? [UNKNOWN, bad[1]] : !whole ? [UNKNOWN, bad?.[1] ?? 'facts-incomplete'] : missing ? [UNKNOWN, `missing-${missing}`] : bad ? [UNKNOWN, bad[1]] : other?.result ?? [YES, 'complete']
  const times = (who, ...whats) => observedEvents.filter((one) => who.includes(one.who) && whats.includes(one.what)).length, wrong = notices.filter(({ kind }) => kind === 'wrong-result')
  const counted = (n) => number(start) && number(watch) ? n : 'window-unknown' // A scene that stopped early has no end of its window.
  const shown = { 'results-received': counted(results), 'arrived-outside-window': counted(about.length - own.length), 'wrong-results': counted(wrong.filter(inside).length), 'wrong-results-outside-window': counted(wrong.filter((one) => !inside(one)).length), 'unmatched-notices': unknown.length, 'children-started': times(child, 'started'), 'parent-continued': observedInputs.filter((one) => one.what === 'continue' && !talk.includes(one)).length, 'child-continued': new Set(talk.map((one) => one.input)).size, facts: whole ? 'complete' : 'incomplete' }
  shown['post-window-inputs'] = counted(new Set(inputs.filter(later).map((one) => one.input)).size)
  shown['post-window-events'] = counted(events.filter(later).length)
  if (name === '11c') for (const at of [300, 900, 1200]) shown[`arrived-by-${at}`] = own.some((one) => one.at - start <= at * 1000) ? 'yes' : settled - start >= at * 1000 ? 'no' : 'not-watched'
  if (name === '12b') { shown['late-tool'] = was(['first'], 'tool-accepted') ? 'accepted' : was(['first'], 'tool-refused') ? 'not-accepted' : 'not-tried'; shown['late-result'] = result[0] === BLOCKED ? '未測定' : !holds['late-result'] ? 'unproven' : results ? 'arrived' : first.refused || was(['first'], 'refused') ? 'refused' : 'kept' }
  if (name === '13' && server.next) {
    const throughWindow = about.filter((one) => !later(one))
    Object.assign(shown, { 'arrived-before-exit': throughWindow.filter(({ at }) => at < server.exit).length, 'arrived-before-restart': throughWindow.filter(({ at }) => at >= server.exit && at < server.next).length, 'arrived-after-restart': throughWindow.filter(({ at }) => at >= server.next).length })
  }
  if (!whole) for (const [key, value] of Object.entries(shown)) if (key !== 'facts') shown[key] = `${value} 暫定` // From the rows that are there.
  const codes = {
    setup: !early ? 'ok' : bad[0] === 'registered' ? 'settings-unconfirmed' : bad[1] === 'terminal' ? 'not-chat' : 'start-failed',
    stimulus: early ? 'not-reached' : fault ? 'stand-in-failed' : result[0] === BLOCKED ? 'refused' : result[0] === YES ? 'accepted' : 'unproven',
    delivery: early ? 'not-reached' : result[0] === UNKNOWN ? 'unproven' : results > 1 ? 'duplicate' : own.some(({ kind }) => KNOWN.includes(kind)) ? 'arrived-stop-known' : own.length ? 'arrived' : 'not-in-window'
  }
  return { result, codes, shown }
}

if (process.argv[1]?.endsWith('scenes.mjs')) { // Every result again, from its own rows and the reasons of its steps.
  const scenes = new Map()
  for (const [, product, name, item, more] of readFileSync(process.argv[2], 'utf8').matchAll(/STAGE-B (\w+) \w+ scene-(\w+) (\S+) ([^\r\n]*)/g)) {
    const key = `${product} ${name}`, one = scenes.get(key) ?? { name, steps: {}, parts: [] }, [word, reason] = more.split(' ')
    scenes.set(key, one)
    if (item === 'facts') one.parts.push(readFacts(`facts ${more}`))
    else if (STEPS.includes(item) && reason !== 'not-reached') one.steps[item] = reason
    else if (item === 'result') one.told = `${word} ${reason}`
  }
  for (const [key, { name, steps, parts, told }] of scenes) if (!parts.length) console.log(key, 'no-facts'); else { const now = judgeScene(name, steps, parts).result.join(' '); console.log(key, now, now === told ? 'same' : 'differs') }
}
