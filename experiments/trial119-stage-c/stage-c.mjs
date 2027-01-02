// Issue #119, experiment 2, stage C: how much CPU time and memory do the two products themselves use, at rest and with one, three and nine children? In containers without a network.
// Runs on the disposable runner. --room frees disk space, --measure runs both products one after the other and writes each result to a file as it goes, --finish cleans up and prints.
// The second argument names the job: <pilot|single|three|nine>-<first product>-<slot>-<attempt>-<orcad|electron>-<main|reference>.
import { execFile, execFileSync, spawn } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
import { copyFileSync, existsSync, mkdirSync, readFileSync, realpathSync, renameSync, statfsSync, writeFileSync } from 'node:fs'
import { cpus, freemem, release, totalmem } from 'node:os'
import { dirname, isAbsolute } from 'node:path'
import { createInterface } from 'node:readline'
import { isDetail } from './details.mjs'
import { BUILD, judgePilot, settle, unusable } from './judge.mjs'
import { calmest, classify, flaws, measureRun, read, real } from './measure.mjs'
import { PROBE } from './probe.mjs'
import { RULES } from './rules.mjs'
import { deviations, judge, unlisted } from './stage-a.mjs' // Unchanged: its judgement of the separation.

const DIGEST = 'sha256:09877f8825d817738300d8a1a7636b56faee9521d350eada2c21bdfc77e41609' // ltsc2025, amd64
const IMAGE = ['mcr.microsoft.com/windows/server', DIGEST].join('@')
const SYSTEM = `${process.env.SystemRoot}\\System32`
const PRODUCTS = {
  t3: {
    url: 'https://github.com/pingdotgg/t3code/releases/download/v0.1.18/t3-0.1.18-win32-x64.zip', sha256: 'beb0551cc980ea54c04901d3f4266510efa307d27b03fd7f8048a7a41784d26e', slice: [0],
    unpack: (from, to) => [`${SYSTEM}\\tar.exe`, ['-xf', from, '-C', to]]
  },
  orca: { // The installer is never started. The app is a 7z archive inside it, at a place that the hash makes certain.
    url: 'https://github.com/stablyai/orca/releases/download/v1.4.329/orca-windows-setup.exe', sha256: 'd32783af748fe1896e5c4ca9efdae673eba5355b0dde0354b4c698478a0667ef', slice: [222684, 272259089],
    unpack: (from, to) => [`${process.env.ProgramFiles}\\7-Zip\\7z.exe`, ['x', '-y', `-o${to}`, from]],
    runtime: { url: 'https://nodejs.org/dist/v24.22.3/win-x64/node.exe', sha256: '86fc4785327db5f5c7558dc6156c543b433c313e813a222e088086222ab4afa6' } // orcad runs on it, and so does the reader of Orca's record.
  }
}
const [YES, NO, UNKNOWN, NOT_RUN] = ['成立', '不成立', '判定不能', '未実施']
const PREPARE = ['docker-ready', 'disk-space', 'product-ready', 'tool-ready', 'image-ready']
const SEPARATE = ['container-start', 'configuration', 'container-user', 'input-read-only', 'loopback', 'tcp-443-blocked', 'no-network-interface', 'runner-folders-hidden', 'runner-variables-hidden', 'runner-processes-hidden', 'docker-pipe-closed', 'environment-names']
const PARTS = ['peers-tcp', 'peers-pipe', 'job-object', 'removed']
const STEPS = ['server-start', 'server-kind', 'registered', 'rested', 'worked', 'read', 'same-server', 'reported']
/** Words of the driver that tell of the product. All others tell of the measurement. */
const OF_PRODUCT = new Set(['server-exited', 'server-replaced', 'server-unmatched', 'electron-instead', 'not-kept', 'refused', 'terminal', 'timeout', 'command-failed', 'start-failed', 'unknown-answer', 'tools-missing', 'tools-failed'])
const OF_SCRIPT = new Set(['script-fault'])
const REMOVE = { android: 'C:\\Program Files (x86)\\Android\\android-sdk', haskell: 'C:\\ghcup' } // The only folders that are ever removed.
const SCRIPTS = ['inside.mjs', 'stand-in.mjs', 'details.mjs', 'received.mjs', 'rules.mjs', 'rules.json', 'plan.md', 'known.mjs', 'journal.mjs']
/** Names of programs that may be printed when a process could not be assigned. Every other one is "other". */
const NAMES = new Set('node.exe cmd.exe conhost.exe powershell.exe git.exe orca.exe t3.exe svchost.exe services.exe lsass.exe wininit.exe csrss.exe smss.exe cexecsvc.exe dllhost.exe wmiprvse.exe taskhostw.exe msdtc.exe tasklist.exe wmic.exe whoami.exe icacls.exe reg.exe where.exe netstat.exe'.split(' '))
const GB = 2 ** 30
const LABEL = 'trial119-c'
const TRIAL = randomUUID().slice(0, 8)
const ROOT = `C:\\${LABEL}-${TRIAL}`
const CLIENT = ['--config', `${ROOT}\\docker`] // An empty folder: nothing of the runner's Docker settings, such as a proxy, reaches the container.
const DRIVE = 18 * 60 // Seconds for one product. Its fixed parts take 14 minutes.
const LAST_START = 50 - 18 - 2 // Minutes after the begin of this step, which has 50. What starts later would not be over, its container made and removed, before the step is ended from outside.

const job = process.argv[3], [, load, lead, slot, attempt, form, use] = /^(pilot|single|three|nine)-(t3|orca)-([1-4])-([12])-(orcad|electron)-(main|reference)$/.exec(job ?? '') ?? []
const pilot = load === 'pilot', loadOfJob = pilot ? 'nine' : load, order = lead === 't3' ? ['t3', 'orca'] : ['orca', 't3']

// ---- State. Written aside and renamed, so that a broken write never replaces a good file.
const stateFile = `${process.env.RUNNER_TEMP}\\trial119-c-${job}.json`
const state = { results: {}, numbers: {}, notes: [], runs: {}, containers: [] } // containers: {id, pid, gone}, each with its own proof of its end.
function save() { // Windows refuses a write or a rename for a moment while another program has the file open: again, at most ten times, 50 ms apart.
  for (let left = 10; ; left--) {
    try { writeFileSync(`${stateFile}.new`, JSON.stringify(state)); return renameSync(`${stateFile}.new`, stateFile) } catch { if (!left) throw new Error('state-not-written') }
    Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 50)
  }
}
const loadState = () => Object.assign(state, JSON.parse(readFileSync(stateFile, 'utf8')))
const set = (item, word, reason) => { state.results[item] = [word, reason]; save() }
const number = (name, value) => { state.numbers[name] = Math.round(value * 10) / 10; save() }
class Stop extends Error {} // The reason is already recorded.
const stop = (item, word, reason) => { set(item, word, reason); throw new Stop() }
const gate = (items) => { if (!items.every((item) => state.results[item]?.[0] === YES)) throw new Stop() }
const pause = (ms) => new Promise((done) => setTimeout(done, ms))

/** Nothing that Docker prints is shown. A failure carries no text. */
const docker = (seconds, ...args) => new Promise((resolve, reject) => {
  execFile('docker', [...CLIENT, ...args], { timeout: seconds * 1000, windowsHide: true }, (error, stdout) => error ? reject(new Error('docker')) : resolve(stdout.trim()))
})
/** Runs one program in the container and hands over its lines. "done" is the program's own last line, because what it started may keep its output open. give ends it early. */
const within = (id, seconds, onLine, args, giveUp = () => {}) => new Promise((resolve, reject) => {
  const child = spawn('docker', [...CLIENT, 'exec', id, ...args], { stdio: ['ignore', 'pipe', 'ignore'], windowsHide: true })
  const end = (word) => { clearTimeout(timer); child.kill(); resolve(word) }
  const timer = setTimeout(() => end('timeout'), seconds * 1000)
  giveUp(end)
  createInterface({ input: child.stdout }).on('line', (line) => { try { if (line === 'done') end('done'); else onLine(line) } catch (error) { reject(error); end() } })
  child.on('error', () => end('docker')).on('close', () => end('ended'))
})
const answers = async (id, ...args) => {
  const all = {}
  await within(id, 240, (line) => { try { Object.assign(all, JSON.parse(line)) } catch {} }, args)
  return all
}
const POWERSHELL = 'WindowsPowerShell\\v1.0\\powershell.exe'
const COMMAND = (folder) => ['-NoProfile', '-NonInteractive', '-Command', `$in='${folder}'; & ([scriptblock]::Create([IO.File]::ReadAllText('${folder}\\probe.ps1')))`]
const quiet = (seconds, file, ...args) => execFileSync(file, args, { encoding: 'utf8', timeout: seconds * 1000, windowsHide: true, stdio: ['ignore', 'pipe', 'ignore'], maxBuffer: GB })
const control = () => { try { return JSON.parse(quiet(90, `${SYSTEM}\\${POWERSHELL}`, ...COMMAND(`${ROOT}\\control`))) } catch { return {} } }

/** Free space in GB where the folder really is, or at its nearest existing parent. */
function room(folder) {
  for (let path = folder; isAbsolute(path); path = dirname(path)) {
    try { const { bavail, bsize } = statfsSync(path); return bavail * bsize / GB } catch ({ code }) { if (code !== 'ENOENT' || path === dirname(path)) break }
  }
  throw new Error('not-measured')
}
/** No part of the path leads elsewhere: no reparse point (1024) in it or above it, and it resolves to itself. */
function plain(path) {
  const marks = quiet(25, `${SYSTEM}\\${POWERSHELL}`, '-NoProfile', '-NonInteractive', '-Command', `$ErrorActionPreference='Stop'; for ($p='${path}'; $p; $p=[IO.Path]::GetDirectoryName($p)) { [int][IO.File]::GetAttributes($p) -band 1024 }`)
  return /^(0\s+)+$/.test(marks) && realpathSync.native(path).toLowerCase() === path.toLowerCase()
}
/** Removes the fixed folders, within 200 seconds together. A failure is recorded; the free space decides later. */
async function makeRoom() {
  const end = Date.now() + 200_000
  state.begun = Date.now()
  try {
    for (const [name, path] of Object.entries(REMOVE)) {
      const found = existsSync(path)
      let safe = !found; try { safe ||= plain(path) } catch {} // Not checked is not safe.
      // rd removes a link itself and does not follow it. The prefix allows long paths.
      const late = found && safe && await new Promise((resolve) => execFile(`${SYSTEM}\\cmd.exe`, ['/d', '/c', `rd /s /q "\\\\?\\${path}"`],
        { timeout: Math.max(1, end - Date.now()), windowsHide: true, windowsVerbatimArguments: true }, (error) => resolve(error?.killed === true)))
      set(`reference-removed-${name}`, '参考', !found ? 'not-found' : !safe ? 'not-plain' : !existsSync(path) ? 'removed' : late ? 'timeout' : 'not-removed')
    }
  } catch { console.log(`STAGE-C ${job} room failed`) }
}

/** Fetches, compares and unpacks. Starts nothing of the product. */
async function fetched({ url, sha256 }, name) {
  let body
  for (let i = 0; i < 3 && !body; i++) try { body = Buffer.from(await (await fetch(url, { signal: AbortSignal.timeout(90_000) })).arrayBuffer()) } catch {}
  if (!body) stop('product-ready', UNKNOWN, `${name}-not-fetched`)
  if (createHash('sha256').update(body).digest('hex') !== sha256) stop('product-ready', NO, `${name}-hash`)
  return body
}
async function prepare(name) {
  const { slice, unpack, runtime, ...archive } = PRODUCTS[name], folder = `${ROOT}\\in-${name}`
  writeFileSync(`${ROOT}\\archive-${name}`, (await fetched(archive, name)).subarray(...slice))
  const [file, args] = unpack(`${ROOT}\\archive-${name}`, `${folder}\\product`)
  try { quiet(240, file, ...args) } catch { stop('product-ready', UNKNOWN, `${name}-not-unpacked`) }
  if (runtime) writeFileSync(`${folder}\\orcad-node.exe`, await fetched(runtime, 'runtime'))
}
/** Pulls the image, and gives up when the disk runs low or the time is over. */
async function pull(free) {
  const begun = Date.now()
  let given = null // Kept whatever the exit code is: the pull may end well just before it is stopped.
  const child = spawn('docker', [...CLIENT, 'pull', IMAGE], { stdio: 'ignore', windowsHide: true })
  const give = (why) => { given ??= why; child.kill() }
  const low = () => { try { return free() < 4 ? 'disk-low' : null } catch { return 'not-measured' } }
  const watch = setInterval(() => { const why = low(); if (why) give(why); else if (Date.now() - begun > 15 * 60_000) give('timeout') }, 5000)
  const code = await new Promise((resolve) => child.on('error', () => resolve(-1)).on('close', resolve))
  clearInterval(watch)
  if (code === 0) given ??= low()
  if (given || code !== 0) stop('image-ready', given === 'disk-low' ? NO : UNKNOWN, given ?? 'pull-failed')
}

// ---- The measuring tool.
const PLACES = ['parts=\\orcad-artifacts\\', 'parts=\\cli\\bin\\', 'product=\\product\\', 'node=\\node.exe', 'windows=\\windows\\'] // The first that fits. Only the word is kept.
class Meter {
  constructor(file, id) {
    Object.assign(this, { answers: [], waiting: [], line: Promise.resolve() })
    this.child = spawn(`${ROOT}\\meter.exe`, [file, `\\Container_${id}`, ...PLACES], { stdio: ['pipe', 'pipe', 'ignore'], windowsHide: true })
    this.ended = new Promise((done) => this.child.on('error', done).on('exit', done)).then(() => { this.dead = true; for (const give of this.waiting.splice(0)) give(null) })
    this.child.stdin.on('error', () => {})
    createInterface({ input: this.child.stdout }).on('line', (line) => this.waiting.length ? this.waiting.shift()(line) : this.answers.push(line))
  }
  next(seconds = 10) { return new Promise((done) => { if (this.answers.length) return done(this.answers.shift()); if (this.dead) return done(null); const give = (line) => { clearTimeout(timer); done(line) }, timer = setTimeout(() => { this.waiting = this.waiting.filter((one) => one !== give); this.child.kill(); done(null) }, seconds * 1000); this.waiting.push(give) }) }
  /** One order after the other. A tool that does not answer is ended: what follows shows as missing. */
  tell(order) { return this.line = this.line.then(async () => { if (this.dead) return null; this.child.stdin.write(`${order}\n`); return this.next() }) }
  async stop() { await this.tell('stop'); await Promise.race([this.ended, pause(5000)]); if (!this.dead) this.child.kill() }
}
/** A new container with one folder only, and the checks of its separation. */
async function container(name, { folders, pipe }) {
  state.results = Object.fromEntries(Object.entries(state.results).filter(([item]) => ![...SEPARATE, ...PARTS].includes(item))) // Of this container only. What the last one gave is in its run.
  const source = `${ROOT}\\in-${name}`, before = control()
  // No variables, no Docker pipe and no writable folder of the runner are passed on.
  const id = await docker(120, 'create', '--name', `${LABEL}-${TRIAL}-${name}`, '--label', `${LABEL}=${TRIAL}`, '--pull', 'never', '--network', 'none', '--isolation', 'process', '--user', 'ContainerUser', '--log-driver', 'none',
    '-v', `${source}:C:\\in:ro`, IMAGE, 'C:\\in\\node.exe', 'C:\\in\\inside.mjs', 'hold', '30')
  const mine = { id, pid: null, gone: false }
  state.containers.push(mine); save()
  await docker(120, 'start', id)
  const [made] = JSON.parse(await docker(60, 'inspect', id))
  if (made.State?.Running !== true) stop('container-start', NO, 'ended')
  mine.pid = made.State.Pid; save()
  set('container-start', YES, 'running')
  const wrong = deviations(made, source)
  state.notes.push(...wrong.map((one) => `detail configuration ${one} differs`))
  set('configuration', ...wrong.length ? [NO, wrong[0]] : [YES, 'as-asked'])
  const inside = await answers(id, 'powershell.exe', ...COMMAND('C:\\in'))
  if (!('runnerProcesses' in inside)) stop('container-user', UNKNOWN, 'no-answer')
  state.notes.push(`unlisted-variables ${unlisted(inside.variables ?? []).length}`)
  const separate = judge({ before, inside, after: control() })
  if (existsSync(`${source}\\written`)) separate['input-read-only'] = [NO, 'changed-outside']
  for (const [item, [word, reason]] of Object.entries(separate)) set(item, word, reason)
  gate(SEPARATE)
  const seen = await answers(id, 'C:\\in\\node.exe', 'C:\\in\\inside.mjs', 'check')
  for (const way of ['tcp', 'pipe']) set(`peers-${way}`, ...seen[way] === true ? [YES, 'works'] : seen[way] === false ? [NO, 'failed'] : [UNKNOWN, 'no-answer'])
  gate(['peers-tcp', 'peers-pipe'])
  return { id, hold: made.State.Pid }
}
/** Starts the tool. Only the container's job object tells for certain which processes are its own: without it nothing is started and nothing is measured. */
async function meterFor(id, name) {
  const meter = new Meter(`${ROOT}\\meter-${name}`, id), ready = await meter.next(30)
  set('job-object', ...ready === 'ready' ? [YES, 'opened'] : [UNKNOWN, /^no-job [0-9a-f]{1,8}$/.test(ready) ? ready.replace(' ', '-') : 'no-answer'])
  gate(['job-object'])
  return meter
}

// ---- One run of one product. Every line of the driver has one of these forms; anything else is dropped.
const MARKS = new Set(['base-start', 'base-end', 'ready', 'idle-start', 'idle-end', 'load-start', 'load-end', 'tail-end', 'stopped', 'known-start', 'known-end', 'memory-before', 'memory-after'])
const N = '(-|\\d+(?:\\.\\d+)?)', CHILD = new RegExp(`^child ([1-9]) ${N} ${N} ${N} ([01]) ${N} ${N} ${N} ${N} ${N} ${N} ${N} (match|partly|differs|unread) ((?:unasked|foreign|twice|mixed|impossible|order|unlabelled|missing|\\+)+|-)$`), STAND_IN = new RegExp(`^stand-in (\\d+) (\\d+) ${N}$`)
const FAULT = /^fault (parent-\d|child-\d|reader|other) (timeout|script-fault|command-failed|start-failed|unknown-answer|tools-missing|tools-failed|not-completed|unidentified|other-delegation|wrong-result|refused|terminal)$/
const value = (text) => text === '-' ? undefined : Number(text)
function listen(line, { facts, meter, notes, checks }) {
  let found
  if ((found = FAULT.exec(line))) facts.faults.push({ who: found[1], word: found[2] })
  if ((found = /^phase ([\w-]+) (\d+)$/.exec(line)) && MARKS.has(found[1])) {
    facts.phases.push(found[1])
    if (found[1] === 'base-end') facts.begun = Number(found[2]) // As the driver saw it, before the product was started.
    facts.marks.push(meter.tell(`mark ${found[1]}`))
    const later = { 'idle-start': 60, 'load-start': 150 }[found[1]] // In the middle of each part, against the official values.
    if (later) checks.push(setTimeout(() => meter.tell('check'), later * 1000))
    if (found[1] === 'memory-after') facts.marks.push(meter.tell('check'))
  } else if ((found = /^(driver|holder|declared|wakes|asked) (\d+)$/.exec(line))) { if (found[1] === 'driver') facts.drivers.push(Number(found[2])); else facts[found[1]] = Number(found[2]) }
  else if ((found = /^server (\d+) (\d+)$/.exec(line))) facts.server = { pid: Number(found[1]), seen: Number(found[2]) }
  else if ((found = /^form (orcad|electron|other)$/.exec(line))) facts.form = found[1]
  else if ((found = CHILD.exec(line))) { const [, child, asking, started, ended, reported, delivered, texts, tools, gotTexts, gotTools, lateP95, pipeP95, word, why] = found; facts.children.push({ number: Number(child), asking: value(asking), started: value(started), ended: value(ended), reported: reported === '1', delivered: value(delivered), texts: value(texts), tools: value(tools), gotTexts: value(gotTexts), gotTools: value(gotTools), lateP95: value(lateP95), pipeP95: value(pipeP95), received: word, why }) }
  else if ((found = /^part (\d+) (\d+) (\d+)$/.exec(line))) facts.parts.push({ pid: Number(found[1]), made: Number(found[2]), cpu: Number(found[3]) })
  else if ((found = STAND_IN.exec(line))) facts.standIns.push({ pid: Number(found[1]), made: Number(found[2]), cpu: value(found[3]) })
  else if (FAULT.test(line) || /^record (read|unreadable|writer-there)$/.test(line) || isDetail(line, STEPS)) { if (notes.length < 120) notes.push(line) }
  else if ((found = /^([\w-]+) ([\w-]+)$/.exec(line)) && STEPS.includes(found[1]) && (found[2] === 'ok' || OF_PRODUCT.has(found[2]) || OF_SCRIPT.has(found[2]))) facts.steps[found[1]] ??= found[2]
}
const factsOf = (hold) => ({ phases: [], marks: [], drivers: [hold], standIns: [], children: [], faults: [], parts: [], steps: {}, begun: Infinity, wakes: 0 })
/** What ended the run, in the order of the steps: the product, the measurement, or nothing. */
export function ending({ steps }, end, given) {
  const step = STEPS.find((one) => steps[one] !== 'ok'), word = steps[step]
  if (given) return { product: given }
  if (!step) return {}
  if (word && OF_PRODUCT.has(word)) return step !== 'read' ? { product: word, step } : steps.reported === 'ok' ? {} : { collection: 'driver-ended', step: 'reported' }
  return { collection: word ?? ({ timeout: 'driver-timeout', docker: 'docker' }[end] ?? 'driver-ended'), step }
}
/** Ten seconds in one entry: seconds from the first sample, cores, MB. Of the product alone. */
function series(records, classes) {
  const samples = records.filter(({ t }) => t === 's').filter((_, i) => i % 10 === 0), mine = (n) => ['main', 'attached'].includes(classes.get(n)), ended = records.filter(({ t }) => t === 'exit')
  const cpu = (one) => one.p.filter(([n]) => mine(n)).reduce((sum, [, used]) => sum + used, 0) + ended.filter((other) => other.at <= one.at && mine(other.n)).reduce((sum, other) => sum + other.cpu, 0)
  return samples.slice(1).map((one, i) => [Math.round((one.at - samples[0].at) / 1000), Math.round((cpu(one) - cpu(samples[i])) / (one.at - samples[i].at) * 1000) / 1000, Math.round(one.p.filter(([n]) => mine(n)).reduce((sum, row) => sum + row[2], 0) / 1e6)])
}
/** The result of one run, as it is printed: numbers, and words of these scripts. */
export function resultOf({ text, facts, end, given, product, notes }, loadName = loadOfJob) {
  const { product: stopped, collection, step } = ending(facts, end, given), { records, broken } = read(text)
  const out = measureRun({ records, broken, facts: { ...facts, stopped, load: loadName } }), news = records.filter(({ t }) => t === 'new'), classes = classify(news, facts)
  if (collection && step !== 'read') for (const part of facts.phases.includes('idle-end') ? ['load'] : ['idle', 'load']) out.problems.push({ kind: 'collection', part, word: collection })
  const after = records.findLast((one) => one.t === 'mark' && one.name === 'stopped')
  return {
    ...out, product, kind: product === 'orca' ? facts.form ?? null : null, steps: facts.steps, notes, series: series(records, classes), remaining: after ? after.p.filter(([n]) => ['main', 'attached'].includes(classes.get(n))).length : null,
    strangers: news.filter((one) => classes.get(one.n) === 'unknown').slice(0, 20).map((one) => `${NAMES.has(one.name.toLowerCase()) ? one.name.toLowerCase() : 'other'} ${one.place} ${classes.get(one.parent) ?? 'none'}`)
  }
}
/** Our own processes: what the tool and Windows say of them, beside what they declare. Without the tool's own number for one of them, or its end, nothing is said. */
export function knownOf({ text, facts, end }) {
  const { records, broken } = read(text), mark = (name) => records.find((one) => one.t === 'mark' && one.name === name), [from, to, before, after] = ['known-start', 'known-end', 'memory-before', 'memory-after'].map(mark)
  if (end !== 'done' || broken || flaws(records) || !facts.parts.every((one) => real(one.pid, one.made, one.cpu)) || !real(facts.declared, facts.holder) || !from || !to || !before || !after || records.some((one) => one.t === 'lost' || (one.t === 'exit' && !one.final))) return null
  const used = (one) => one.p.reduce((sum, row) => sum + row[1], 0) + records.filter((other) => other.t === 'exit' && other.at <= one.at).reduce((sum, other) => sum + other.cpu, 0), held = (one) => one.p.reduce((sum, row) => sum + row[2], 0)
  const holder = records.find((one) => one.t === 'new' && one.pid === facts.holder), [row] = calmest(records.filter((one) => one.t === 'check').flatMap(({ p }) => p).filter(([n]) => n === holder?.n))
  const parts = facts.parts.map((one) => { const same = records.find((other) => other.t === 'new' && other.pid === one.pid && Math.abs(other.made - one.made) < 2000); return { declared: one.cpu / 1000, seen: (records.find((other) => other.t === 'exit' && other.n === same?.n)?.cpu ?? NaN) / 1000 } })
  return { vm: TRIAL, parts, holder: row ?? null, seenCpu: (used(to) - used(from)) / 1000, declaredCpu: facts.declared / 1000, seenGrown: held(after) - held(before), officialGrown: row?.[3] ?? NaN }
}

/** One container from its making to its proven removal. Whatever happens in between, nothing else starts before it is gone. keep takes the result. */
async function runOne(name, where, mode, keep) {
  const space = () => room(where.folder) * GB, before = space()
  let meter, watch, given, free = before
  try {
    const { id, hold } = await container(name, where), facts = factsOf(hold), notes = [], checks = []
    meter = await meterFor(id, name)
    const low = (end) => setInterval(() => { // Before the machine itself is in danger.
      try { free = Math.min(free, space()) } catch {}
      given ??= free < RULES.product.diskBytes ? 'disk-low' : freemem() < RULES.product.freeBytes ? 'memory-low' : undefined
      if (given) end('given')
    }, 5000)
    const end = await within(id, mode[0] === 'known' ? 90 : DRIVE, (line) => listen(line, { facts, meter, notes, checks }), ['C:\\in\\node.exe', 'C:\\in\\inside.mjs', ...mode], (give) => { watch = low(give) })
    checks.forEach(clearTimeout)
    await Promise.all(facts.marks)
    await meter.stop()
    let after = NaN; try { after = space() } catch {} // While the container and all that was written in it are still there.
    keep({ text: readFileSync(`${ROOT}\\meter-${name}`, 'utf8'), facts, end, given, notes, diskFree: Math.min(free, after), written: before - after }) // What was measured stays, also when the removal fails.
  } finally {
    clearInterval(watch); meter?.child.kill()
    set('removed', ...await clean().catch(() => [UNKNOWN, 'failed'])); gate(['removed'])
  }
}

async function measure() {
  let item = 'docker-ready'
  try {
    try { loadState() } catch {} // Nothing is there when no room was made.
    const begun = Date.now()
    state.begun ??= begun
    save()
    const names = [...order, ...pilot ? ['known'] : []]
    for (const part of ['', '\\docker', '\\control', ...names.map((name) => `\\in-${name}`), ...order.map((name) => `\\in-${name}\\product`)]) mkdirSync(ROOT + part) // Each must be new.
    const [folder, type] = (await docker(60, 'info', '--format', '{{.DockerRootDir}}|{{.OSType}}')).split('|')
    if (type !== 'windows') stop(item, NO, 'not-windows')
    const [, pipe] = /^npipe:\/{4}\.\/pipe\/([\w.-]+)$/.exec(await docker(60, 'context', 'inspect', '--format', '{{.Endpoints.docker.Host}}')) ?? []
    if (!pipe) stop(item, UNKNOWN, 'docker-pipe-name')
    set(item, YES, 'windows')

    item = 'disk-space'
    const free = () => room(folder)
    number('free-before-gb', free())
    if (free() < 30) stop(item, NO, 'docker-below-30-gb')
    if (room(ROOT) < 5) stop(item, NO, 'unpack-below-5-gb')
    if (room(dirname(stateFile)) < 1) stop(item, NO, 'results-below-1-gb')
    set(item, YES, 'enough')

    item = 'product-ready'
    for (const name of order) await prepare(name)
    set(item, YES, 'hash-and-files')

    item = 'tool-ready' // Made here from the text that was compared. Windows brings the compiler.
    quiet(60, `${process.env.SystemRoot}\\Microsoft.NET\\Framework64\\v4.0.30319\\csc.exe`, '-nologo', '-platform:x64', '-optimize', `-out:${ROOT}\\meter.exe`, new URL('meter.cs', import.meta.url).pathname.slice(1).replaceAll('/', '\\'))
    set(item, YES, 'built')

    item = 'image-ready'
    await pull(free)
    number('free-after-gb', free())
    set(item, YES, 'pulled-by-digest')

    item = 'container-start'
    const worker = quiet(60, `${SYSTEM}\\${POWERSHELL}`, '-NoProfile', '-Command', '(Get-Process Runner.Worker -ErrorAction SilentlyContinue | Select-Object -First 1).Path').trim()
    const folders = [worker && dirname(dirname(worker)), process.env.RUNNER_TEMP, process.env.RUNNER_WORKSPACE, process.env.GITHUB_WORKSPACE].filter(Boolean) // Fewer than four: undetermined.
    for (const place of ['control', ...names.map((name) => `in-${name}`)]) {
      writeFileSync(`${ROOT}\\${place}\\probe.ps1`, PROBE)
      writeFileSync(`${ROOT}\\${place}\\config.json`, JSON.stringify({ folders, pipe }))
      if (place !== 'control') { for (const name of SCRIPTS) copyFileSync(new URL(name, import.meta.url), `${ROOT}\\${place}\\${name}`); copyFileSync(process.execPath, `${ROOT}\\${place}\\node.exe`) }
    }
    state.trial = TRIAL
    state.machine = { cpu: cpus()[0]?.model.replace(/[^\w .()@-]/g, '').slice(0, 60), cpus: cpus().length, memory: totalmem(), windows: release(), image: /^[\w.-]{1,40}$/.test(process.env.ImageVersion ?? '') ? process.env.ImageVersion : null }
    save() // Before anything is made, so that the last step knows what to remove.
    const where = { folders, pipe, folder }, about = { plan: RULES.planSha256, build: BUILD, runId: /^\d+$/.test(process.env.GITHUB_RUN_ID) ? Number(process.env.GITHUB_RUN_ID) : null, vm: TRIAL, job, loadName: loadOfJob, slot: Number(slot), order: `${lead}-first`, attempt: Number(attempt), ...pilot && { pilot: true }, ...use === 'reference' && { reference: true } }
    for (const name of order) state.runs[name] = { ...about, product: name, kind: null, begun: null, problems: ['idle', 'load'].map((part) => ({ kind: 'collection', part, word: 'not-started' })), idle: null, load: null, unknown: null, late: null, received: null }
    save()
    for (const name of order) {
      const mine = { ...state.runs[name], begun: Date.now() }, lost = (word) => { if (state.runs[name].steps) return; state.runs[name] = { ...mine, problems: mine.problems.map((one) => ({ ...one, word })) }; save() }
      if (Date.now() - begun > LAST_START * 60_000) { lost('no-time'); continue }
      lost('interrupted') // Replaced when the run is over.
      try {
        await runOne(name, where, ['drive', name, loadOfJob, name === 'orca' ? form : '-'], (run) => { state.runs[name] = { ...about, begun: mine.begun, ...resultOf({ ...run, product: name }), diskFree: run.diskFree, written: run.written }; save() })
      } catch (error) {
        if (error.message === 'state-not-written') throw error
        lost(error instanceof Stop ? 'stopped' : ['docker', 'tool', 'not-measured'].includes(error.message) ? error.message : 'unexpected')
        if (error instanceof Stop) throw error // What failed here, such as the separation or the removal, is not tried with the other product.
      }
    }
    if (pilot && Date.now() - begun < (50 - 4) * 60_000) try { await runOne('known', where, ['known'], (run) => { state.known = knownOf(run); save() }) } catch (error) { if (error.message === 'state-not-written' || error instanceof Stop) throw error; state.notes.push('known-run failed') }
    number('free-at-end-gb', free())
  } catch (error) {
    if (error.message === 'state-not-written') { console.log(`STAGE-C ${job} state not-written`); process.exitCode = 1 }
    else if (!(error instanceof Stop)) try { set(item, UNKNOWN, ['docker', 'not-measured'].includes(error.message) ? error.message : 'unexpected') } catch { console.log(`STAGE-C ${job} state not-written`); process.exitCode = 1 }
  }
  await clean().catch(() => {}) // Already here, in case the last step never comes. That step looks again.
}

/** Removes only what carries this trial's label, and then looks again. */
async function clean() {
  if (!state.trial) return [UNKNOWN, 'not-recorded']
  const list = async () => (await docker(30, 'ps', '-aq', '--no-trunc', '--filter', `label=${LABEL}=${state.trial}`)).split(/\s+/).filter(Boolean)
  const ids = await list()
  if (ids.some((id) => !state.containers.some((one) => one.id === id))) return [NO, 'other-id']
  for (const id of ids) await docker(90, 'rm', '-f', id)
  if ((await list()).length) return [NO, 'container']
  const exists = (pid) => { try { return process.kill(pid, 0) } catch ({ code }) { return code !== 'ESRCH' } } // Signal 0 only asks.
  if (!state.containers.length || state.containers.some(({ pid, gone }) => !gone && !(pid > 0))) return [UNKNOWN, 'no-process-id']
  for (let i = 0; i < 10; i++) {
    for (const one of state.containers) one.gone ||= !exists(one.pid) // Seen once for each; later Windows may give the number to another process.
    save()
    if (state.containers.every(({ gone }) => gone)) return [YES, 'none']
    await pause(1000)
  }
  return [NO, 'process']
}
const ROUND = (_, one) => typeof one === 'number' && !Number.isInteger(one) ? Math.round(one * 1e4) / 1e4 : one
async function finish() {
  const say = (...words) => console.log(['STAGE-C', job, ...words].join(' '))
  try { loadState() } catch { say('state unreadable') }
  state.results['nothing-left'] = await clean().catch(() => [UNKNOWN, 'failed'])
  for (const [name, one] of Object.entries(state.numbers)) say('number', name, one)
  for (const line of state.notes) say(line)
  for (const item of [...PREPARE, ...SEPARATE, ...PARTS, 'nothing-left', ...Object.keys(REMOVE).map((name) => `reference-removed-${name}`)]) say(item, ...state.results[item] ?? [NOT_RUN, 'not-reached'])
  const runs = order.map((name) => state.runs[name]).filter(Boolean)
  for (const run of runs) {
    for (const line of run.notes ?? []) say(run.product, line)
    for (const line of run.strangers ?? []) say(run.product, 'unclassified', line)
    for (const { kind, part, word } of run.problems) say(run.product, part, kind === 'product' ? NO : word === 'not-started' ? NOT_RUN : UNKNOWN, word) // Which product, which part, and what was missing.
    if (!run.problems.length) say(run.product, 'all-parts', YES)
    const { notes, strangers, series: lines, checks, standIns, memory, ...rest } = run
    for (let i = 0; i < (lines?.length ?? 0); i += 10) say(run.product, 'series', JSON.stringify(lines.slice(i, i + 10)))
    for (const [part, rows] of Object.entries(memory ?? {})) {
      for (let i = 0; i < rows.length; i += 20) say(run.product, 'memory', part, JSON.stringify(rows.slice(i, i + 20)))
    }
    console.log(`STAGE-C result ${JSON.stringify({ ...rest, machineType: state.machine }, ROUND)}`)
  }
  const left = state.results['nothing-left'][0] === YES
  let good = settle([['nothing-left', left || null], ...order.flatMap((name) => ['idle', 'load'].map((part) => [`${name}-${part}`, unusable(state.runs[name], part) !== 'collection' || null]))]) // Here only: was everything collected?
  if (pilot) {
    const minutes = (Date.now() - state.begun) / 60_000 + 3 // The step before the first time has at most 2; the rest is for the start of the machine and for the end of this step.
    good = judgePilot({ runs, kind: form, known: state.known, job: { minutes: Math.round(minutes * 10) / 10, left } })
    for (const { name, word, what } of good.conditions) say('condition', name, word, what || '-')
    console.log(`STAGE-C pilot ${JSON.stringify({ plan: RULES.planSha256, build: BUILD, kind: form, runId: runs[0]?.runId ?? null, pass: good.word === YES })}`)
    say('pilot', { [YES]: '合格', [NO]: '不合格', [UNKNOWN]: UNKNOWN }[good.word], good.what || '-')
  }
  const pass = good.word === YES
  process.exitCode = pass ? 0 : 1
}

// Only inside this trial's own workflow run: started by mistake elsewhere, nothing happens and nothing is removed.
const { RUNNER_ENVIRONMENT, GITHUB_ACTIONS, GITHUB_REPOSITORY, GITHUB_WORKFLOW_REF = '' } = process.env, [workflow, ref] = GITHUB_WORKFLOW_REF.split('@')
const allowed = RUNNER_ENVIRONMENT === 'github-hosted' && GITHUB_ACTIONS === 'true' && GITHUB_REPOSITORY === 'RetryYN/UNHARNESS-DEVELOPMENT' && workflow === `${GITHUB_REPOSITORY}/.github/workflows/trial-119-stage-c${pilot ? '-pilot' : ''}.yml` && /^refs\/pull\/\d+\/merge$/.test(ref) && load !== undefined
const mode = { '--room': makeRoom, '--measure': measure, '--finish': finish }[process.argv[2]]
const fail = () => { console.log(`STAGE-C ${job} unexpected`); process.exit(1) } // Never the text of an error.
if (mode && allowed) { process.on('uncaughtException', fail); await mode().catch(fail); process.exit() }
else if (process.argv[1]?.endsWith('stage-c.mjs')) { console.log('STAGE-C all 未実施 not-allowed'); process.exitCode = 2 }
