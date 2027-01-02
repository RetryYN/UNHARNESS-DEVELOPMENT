// Issue #119, experiment 2, stage A: does parent -> child -> report -> parent work for a stand-in CLI, in a container without a network?
// Runs on the disposable runner. --room frees disk space, --measure writes each result to a file as it goes, --finish cleans up and prints every item.
// No program of a product runs outside the container: it is fetched, compared, unpacked and read here.
import { execFile, execFileSync, spawn } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
import { copyFileSync, existsSync, mkdirSync, readFileSync, realpathSync, renameSync, statfsSync, writeFileSync } from 'node:fs'
import { dirname, isAbsolute } from 'node:path'
import { createInterface } from 'node:readline'
import { isDetail } from './details.mjs'
import { PROBE } from './probe.mjs'

const DIGEST = 'sha256:09877f8825d817738300d8a1a7636b56faee9521d350eada2c21bdfc77e41609' // ltsc2025, amd64
const IMAGE = ['mcr.microsoft.com/windows/server', DIGEST].join('@')
const SYSTEM = `${process.env.SystemRoot}\\System32`
const PRODUCTS = {
  orcad: { // The installer is never started. The app is a 7z archive inside it, at a place that the hash makes certain.
    url: 'https://github.com/stablyai/orca/releases/download/v1.4.329/orca-windows-setup.exe', sha256: 'd32783af748fe1896e5c4ca9efdae673eba5355b0dde0354b4c698478a0667ef', slice: [222684, 272259089],
    unpack: (from, to) => [`${process.env.ProgramFiles}\\7-Zip\\7z.exe`, ['x', '-y', `-o${to}`, from]],
    // orcad runs on this Node, which Orca would download at its first start. Without it, Orca starts Electron instead. The hash is Orca's own pin (node-runtime-pin.ts) and nodejs.org's.
    runtime: { url: 'https://nodejs.org/dist/v24.22.3/win-x64/node.exe', sha256: '86fc4785327db5f5c7558dc6156c543b433c313e813a222e088086222ab4afa6' }
  }
}
const [YES, NO, UNKNOWN, NOT_RUN, CANNOT] = ['成立', '不成立', '判定不能', '未実施', 'この代役では比較不能']
const PREPARE = ['docker-ready', 'disk-space', 'product-ready', 'image-ready', 'container-start']
const SEPARATE = ['configuration', 'container-user', 'input-read-only', 'loopback', 'tcp-443-blocked', 'no-network-interface', 'runner-folders-hidden', 'runner-variables-hidden', 'runner-processes-hidden', 'docker-pipe-closed', 'environment-names']
const PARTS = ['peers-tcp', 'peers-pipe']
const STEPS = ['server-start', 'server-kind', 'registered', 'parent-started', 'delegation-accepted', 'report-accepted', 'parent-woken', 'driver-finished']
const ITEMS = [...PREPARE, ...SEPARATE, ...PARTS, ...STEPS, 'nothing-left']
/** Every reason that the driver in the container may give. CANNOT only where the product itself named a refusal or a terminal. */
const REASONS = { ok: YES, 'server-exited': NO, 'not-kept': NO, 'electron-instead': NO, 'server-replaced': NO, refused: CANNOT, terminal: CANNOT }
for (const reason of ['timeout', 'script-fault', 'command-failed', 'start-failed', 'unknown-answer', 'tools-missing', 'tools-failed', 'not-completed', 'unidentified', 'other-delegation', 'server-unmatched']) REASONS[reason] = UNKNOWN
/** The only names of variables that Windows itself gives to a process in the container. */
const VARIABLES = 'ALLUSERSPROFILE APPDATA CommonProgramFiles CommonProgramFiles(x86) CommonProgramW6432 COMPUTERNAME ComSpec DriverData HOMEDRIVE HOMEPATH LOCALAPPDATA LOGONSERVER NUMBER_OF_PROCESSORS OS Path PATHEXT PROCESSOR_ARCHITECTURE PROCESSOR_ARCHITEW6432 PROCESSOR_IDENTIFIER PROCESSOR_LEVEL PROCESSOR_REVISION ProgramData ProgramFiles ProgramFiles(x86) ProgramW6432 PROMPT PSModulePath PUBLIC SESSIONNAME SystemDrive SystemRoot TEMP TMP USERDOMAIN USERNAME USERPROFILE windir'.toLowerCase().split(' ')
const REMOVE = { android: 'C:\\Program Files (x86)\\Android\\android-sdk', haskell: 'C:\\ghcup' } // The only folders that are ever removed.
const REFERENCES = ['reference-window', 'reference-child-started', ...Object.keys(REMOVE).map((name) => `reference-removed-${name}`)]
const GB = 2 ** 30
const LABEL = 'trial119-a'
const TRIAL = randomUUID().slice(0, 8)
const ROOT = `C:\\${LABEL}-${TRIAL}`
const CLIENT = ['--config', `${ROOT}\\docker`] // An empty folder: nothing of the runner's Docker settings, such as a proxy, reaches the container.

// ---- Judgement. before and after: the runner's own results, around the container's. A control that failed is {}.
const UNREACHABLE = [10049, 10050, 10051, 10065] // No usable address or no route. A timeout is not among them.
export const unlisted = (names) => names.filter((name) => !VARIABLES.includes(`${name}`.toLowerCase()))
export function judge({ before, inside, after }) {
  const both = (check) => check(before) === true && check(after) === true
  const hidden = (found, sure, controls) => found ? [NO, 'visible'] : !controls ? [UNKNOWN, 'control-failed'] : sure ? [YES, 'hidden'] : [UNKNOWN, 'other-error']
  const counts = [inside.adapters, inside.routes]
  return {
    'container-user': inside.user === true && inside.admin === false ? [YES, 'not-administrator'] : [NO, 'other-user'],
    'input-read-only': inside.inputWrite === 0 ? [NO, 'writable'] : [5, 19].includes(inside.inputWrite) ? [YES, 'refused'] : [UNKNOWN, 'other-error'], // Access denied; write protected.
    loopback: inside.loopback === 0 ? [YES, 'works'] : [NO, 'failed'],
    'tcp-443-blocked': inside.tcp443 === 0 ? [NO, 'reached'] : !both((one) => one.tcp443 === 0) ? [UNKNOWN, 'control-failed'] : inside.loopback === 0 && UNREACHABLE.includes(inside.tcp443) ? [YES, 'blocked'] : [UNKNOWN, 'other-error'],
    'no-network-interface': hidden(counts.some((count) => count > 0), counts.every((count) => count === 0), both((one) => one.adapters > 0 && one.routes > 0)),
    'runner-folders-hidden': hidden(inside.folders?.includes(0), inside.folders?.length >= 4 && inside.folders.every((code) => code === 2 || code === 3), both((one) => one.folders?.every((code) => code === 0))),
    'runner-variables-hidden': hidden(inside.names > 0, inside.names === 0, both((one) => one.names > 0)),
    'runner-processes-hidden': hidden(inside.runnerProcesses > 0, inside.runnerProcesses === 0, both((one) => one.runnerProcesses > 0)),
    'docker-pipe-closed': hidden(inside.dockerPipe === 0, inside.dockerPipe === 2, both((one) => one.dockerPipe === 0)), // Only "file not found" counts.
    'environment-names': !inside.variables?.length ? [UNKNOWN, 'no-answer'] : unlisted(inside.variables).length ? [NO, 'not-listed'] : [YES, 'as-listed']
  }
}

/** What Docker says it really made, against what was asked for: the names of the parts that differ. */
export function deviations(made, source) {
  const { HostConfig: host, NetworkSettings: net, Mounts: mounts } = made
  const empty = (value) => Object.keys(value ?? {}).length === 0
  return [
    ['network', host.NetworkMode !== 'none' || Object.keys(net.Networks).join() !== 'none' || !!net.Networks.none.IPAddress || !!net.Networks.none.Gateway],
    ['user', made.Config.User !== 'ContainerUser'], ['isolation', host.Isolation !== 'process'],
    ['ports', host.PublishAllPorts !== false || !empty(host.PortBindings) || !empty(net.Ports)],
    ['mounts', mounts.length !== 1 || mounts[0].RW !== false || mounts[0].Destination.toLowerCase() !== 'c:\\in' || mounts[0].Source.toLowerCase() !== source.toLowerCase()]
  ].filter(([, bad]) => bad).map(([name]) => name)
}

/** The one result of the product. A fault of our own script outranks everything, because nothing that follows it can be trusted. */
export function verdict(results, needsWindow) {
  const seen = STEPS.map((step) => results[step]).filter(Boolean)
  const bad = seen.filter(([word]) => word !== YES)
  if (!seen.length) return [NOT_RUN, 'earlier-stage']
  if (bad.some(([, reason]) => reason === 'script-fault')) return [UNKNOWN, 'script-fault']
  const cannot = bad.find(([word]) => word === CANNOT)
  if (cannot) return cannot
  if (!bad.length) return seen.length === STEPS.length ? [YES, 'complete'] : [UNKNOWN, 'interrupted']
  const both = needsWindow && results['server-start']?.[1] === 'server-exited' && results['reference-window']?.[1] === 'failed'
  return [UNKNOWN, both ? 'server-exited-and-window-failed' : bad[0][1]] // Two facts side by side, not a cause.
}

// ---- State. Written aside and renamed, so that a broken write never replaces a good file.
const product = process.argv[3]
const stateFile = `${process.env.RUNNER_TEMP}\\trial119-a-${product}.json`
const state = { results: {}, numbers: {}, notes: [] }
function save() {
  for (let left = 10; ; left--) { // Windows refuses the rename for a moment while another program reads the file.
    try { writeFileSync(`${stateFile}.new`, JSON.stringify(state)); return renameSync(`${stateFile}.new`, stateFile) } catch { if (!left) throw new Error('state-not-written') }
    Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 50)
  }
}
const load = () => Object.assign(state, JSON.parse(readFileSync(stateFile, 'utf8')))
const set = (item, word, reason) => { state.results[item] = [word, reason]; save() }
const number = (name, value) => { state.numbers[name] = Math.round(value * 10) / 10; save() }
class Stop extends Error {} // The reason is already recorded.
const stop = (item, word, reason) => { set(item, word, reason); throw new Stop() }
const gate = (items) => { if (!items.every((item) => state.results[item]?.[0] === YES)) throw new Stop() }

/** Nothing that Docker prints is shown. A failure carries no text. */
const docker = (seconds, ...args) => new Promise((resolve, reject) => {
  execFile('docker', [...CLIENT, ...args], { timeout: seconds * 1000, windowsHide: true }, (error, stdout) => error ? reject(new Error('docker')) : resolve(stdout.trim()))
})
/** Runs one program in the container and hands over its lines. Says how it ended: "done" is the program's own last line, because what it started may keep its output open. */
const within = (seconds, onLine, ...args) => new Promise((resolve, reject) => {
  const child = spawn('docker', [...CLIENT, 'exec', state.id, ...args], { stdio: ['ignore', 'pipe', 'ignore'], windowsHide: true })
  const end = (word) => { clearTimeout(timer); child.kill(); resolve(word) }
  const timer = setTimeout(() => end('timeout'), seconds * 1000)
  createInterface({ input: child.stdout }).on('line', (line) => { try { if (line === 'done') end('done'); else onLine(line) } catch (error) { reject(error); end() } })
  child.on('error', () => end('docker')).on('close', () => end('ended'))
})
const answers = async (...args) => {
  const all = {}
  await within(240, (line) => { try { Object.assign(all, JSON.parse(line)) } catch {} }, ...args)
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
/** Removes the fixed folders, within four and a half minutes together. A failure is recorded; the free space decides later. */
async function makeRoom() {
  const end = Date.now() + 270_000
  try {
    for (const [name, path] of Object.entries(REMOVE)) {
      const found = existsSync(path)
      let safe = !found; try { safe ||= plain(path) } catch {} // Not checked is not safe.
      // rd removes a link itself and does not follow it. The prefix allows long paths.
      const late = found && safe && await new Promise((resolve) => execFile(`${SYSTEM}\\cmd.exe`, ['/d', '/c', `rd /s /q "\\\\?\\${path}"`],
        { timeout: Math.max(1, end - Date.now()), windowsHide: true, windowsVerbatimArguments: true }, (error) => resolve(error?.killed === true)))
      set(`reference-removed-${name}`, '参考', !found ? 'not-found' : !safe ? 'not-plain' : !existsSync(path) ? 'removed' : late ? 'timeout' : 'not-removed')
    }
  } catch { console.log(`STAGE-A ${product} room failed`) }
}

/** Fetches, compares and unpacks. Starts nothing of the product. */
async function fetched({ url, sha256 }, name) {
  let body
  for (let i = 0; i < 3 && !body; i++) try { body = Buffer.from(await (await fetch(url, { signal: AbortSignal.timeout(90_000) })).arrayBuffer()) } catch {}
  if (!body) stop('product-ready', UNKNOWN, `${name}not-fetched`)
  if (createHash('sha256').update(body).digest('hex') !== sha256) stop('product-ready', NO, `${name}hash`)
  return body
}
async function prepare({ slice, unpack, runtime, ...archive }) {
  const body = await fetched(archive, '')
  writeFileSync(`${ROOT}\\archive`, body.subarray(...slice))
  const [file, args] = unpack(`${ROOT}\\archive`, `${ROOT}\\in\\product`)
  try { quiet(240, file, ...args) } catch { stop('product-ready', UNKNOWN, 'not-unpacked') }
  writeFileSync(`${ROOT}\\in\\orcad-node.exe`, await fetched(runtime, 'runtime-'))
}

/** Pulls the image, and gives up when the disk runs low or the time is over. */
async function pull(free) {
  const begun = Date.now()
  let given = null // Kept whatever the exit code is: the pull may end well just before it is stopped.
  const child = spawn('docker', [...CLIENT, 'pull', IMAGE], { stdio: 'ignore', windowsHide: true })
  const give = (why) => { given ??= why; child.kill() }
  const low = () => { try { return free() < 4 ? 'disk-low' : null } catch { return 'not-measured' } }
  const watch = setInterval(() => { const why = low(); if (why) give(why); else if (Date.now() - begun > 20 * 60_000) give('timeout') }, 5000)
  const code = await new Promise((resolve) => child.on('error', () => resolve(-1)).on('close', resolve))
  clearInterval(watch)
  if (code === 0) given ??= low()
  if (given || code !== 0) stop('image-ready', given === 'disk-low' ? NO : UNKNOWN, given ?? 'pull-failed')
}

async function measure() {
  let item = 'docker-ready'
  try {
    try { load() } catch {} // Nothing is there when no room was made.
    save()
    for (const part of ['', '\\docker', '\\control', '\\in', '\\in\\product']) mkdirSync(ROOT + part) // Each must be new.
    const [folder, type] = (await docker(60, 'info', '--format', '{{.DockerRootDir}}|{{.OSType}}')).split('|')
    if (type !== 'windows') stop(item, NO, 'not-windows')
    const [, pipe] = /^npipe:\/{4}\.\/pipe\/([\w.-]+)$/.exec(await docker(60, 'context', 'inspect', '--format', '{{.Endpoints.docker.Host}}')) ?? []
    if (!pipe) stop(item, UNKNOWN, 'docker-pipe-name')
    set(item, YES, 'windows')

    item = 'disk-space'
    const free = () => room(folder)
    number('free-before-gb', free())
    if (free() < 30) stop(item, NO, 'docker-below-30-gb')
    if (room(ROOT) < 3) stop(item, NO, 'unpack-below-3-gb') // Archive, unpacked files and Node together stay below 2 GB.
    if (room(dirname(stateFile)) < 1) stop(item, NO, 'results-below-1-gb')
    set(item, YES, 'enough')

    item = 'product-ready'
    await prepare(PRODUCTS[product])
    set(item, YES, 'hash-and-files')

    item = 'image-ready'
    await pull(free)
    number('free-after-gb', free())
    set(item, YES, 'pulled-by-digest')

    item = 'container-start'
    const worker = quiet(60, `${SYSTEM}\\${POWERSHELL}`, '-NoProfile', '-Command', '(Get-Process Runner.Worker -ErrorAction SilentlyContinue | Select-Object -First 1).Path').trim()
    const folders = [worker && dirname(dirname(worker)), process.env.RUNNER_TEMP, process.env.RUNNER_WORKSPACE, process.env.GITHUB_WORKSPACE].filter(Boolean) // Fewer than four: undetermined.
    for (const place of ['control', 'in']) {
      writeFileSync(`${ROOT}\\${place}\\probe.ps1`, PROBE)
      writeFileSync(`${ROOT}\\${place}\\config.json`, JSON.stringify({ folders, pipe }))
    }
    for (const name of ['inside.mjs', 'stand-in.mjs', 'details.mjs']) copyFileSync(new URL(name, import.meta.url), `${ROOT}\\in\\${name}`)
    copyFileSync(process.execPath, `${ROOT}\\in\\node.exe`)
    const before = control()
    state.trial = TRIAL
    save() // Before anything is made, so that the last step knows what to remove.
    // One container for all stages. No variables, no Docker pipe and no writable folder of the runner are passed on.
    state.id = await docker(120, 'create', '--name', `${LABEL}-${TRIAL}`, '--label', `${LABEL}=${TRIAL}`, '--pull', 'never', '--network', 'none', '--isolation', 'process', '--user', 'ContainerUser', '--log-driver', 'none',
      '-v', `${ROOT}\\in:C:\\in:ro`, IMAGE, 'C:\\in\\node.exe', 'C:\\in\\inside.mjs', 'hold')
    save()
    await docker(120, 'start', state.id)
    const [made] = JSON.parse(await docker(60, 'inspect', state.id))
    if (made.State?.Running !== true) stop(item, NO, 'ended')
    state.pid = made.State.Pid
    set(item, YES, 'running')

    item = 'configuration' // Stage 0: the separation, in the container that the product will use.
    const wrong = deviations(made, `${ROOT}\\in`)
    state.notes = wrong.map((name) => `detail configuration ${name} differs`)
    set(item, ...wrong.length ? [NO, wrong[0]] : [YES, 'as-asked'])
    const inside = await answers('powershell.exe', ...COMMAND('C:\\in'))
    if (!('runnerProcesses' in inside)) stop('container-user', UNKNOWN, 'no-answer')
    set('reference-window', '参考', inside.window === 0 ? 'works' : 'failed') // Not a condition: T3 Code makes no window.
    state.notes.push(`unlisted-variables ${unlisted(inside.variables ?? []).length}`) // The number only: a name could tell something too.
    for (const [name, [word, reason]] of Object.entries(judge({ before: {}, inside, after: {} }))) if (word !== UNKNOWN) set(name, word, reason) // What needs no control is kept first.
    const separate = judge({ before, inside, after: control() })
    if (existsSync(`${ROOT}\\in\\written`)) separate['input-read-only'] = [NO, 'changed-outside']
    for (const [name, [word, reason]] of Object.entries(separate)) set(name, word, reason)
    gate(SEPARATE)

    item = 'peers-tcp' // Stage 1: what the products need, without them.
    const seen = await answers('C:\\in\\node.exe', 'C:\\in\\inside.mjs', 'check')
    state.notes.push(...Array.isArray(seen.missing) ? seen.missing.filter((name) => /^[\w.]{1,40}$/.test(name)).map((name) => `missing-part ${name}`) : ['missing-part not-checked']) // Never a condition.
    for (const way of ['tcp', 'pipe']) set(`peers-${way}`, ...seen[way] === true ? [YES, 'works'] : seen[way] === false ? [NO, 'failed'] : [UNKNOWN, 'no-answer'])
    gate(PARTS)

    item = 'server-start' // Stage 2: the path. The driver prints "<step> <reason>", and before a stop its details; anything else is dropped.
    const end = await within(18 * 60, (line) => {
      const [step, reason, more] = line.split(' ')
      if (isDetail(line, STEPS)) { if (state.notes.length < 200) state.notes.push(line); save() }
      else if (line === 'child-started ok') set('reference-child-started', '参考', 'seen')
      else if (more === undefined && STEPS.includes(step) && Object.hasOwn(REASONS, reason) && (state.results[step]?.[0] ?? YES) === YES) set(step, REASONS[reason], reason)
    }, 'C:\\in\\node.exe', 'C:\\in\\inside.mjs', 'drive', product)
    const open = STEPS.find((step) => !state.results[step]) ?? (end === 'done' ? undefined : 'driver-finished')
    if (open && STEPS.every((step) => (state.results[step]?.[0] ?? YES) === YES)) set(open, UNKNOWN, { done: 'script-fault', timeout: 'timeout', docker: 'docker' }[end] ?? 'driver-ended') // The driver itself always names how its last step ended.
  } catch (error) {
    if (error.message === 'state-not-written') { console.log(`STAGE-A ${product} state not-written`); process.exitCode = 1 }
    else if (!(error instanceof Stop)) try { set(item, UNKNOWN, ['docker', 'not-measured'].includes(error.message) ? error.message : 'unexpected') } catch { console.log(`STAGE-A ${product} state not-written`); process.exitCode = 1 }
  }
  await clean().catch(() => {}) // Already here, in case the last step never comes. That step looks again.
}

/** Removes only what carries this trial's label, and then looks again. */
async function clean() {
  if (!state.trial) return [UNKNOWN, 'not-recorded']
  const list = async () => (await docker(30, 'ps', '-aq', '--no-trunc', '--filter', `label=${LABEL}=${state.trial}`)).split(/\s+/).filter(Boolean)
  const ids = await list()
  if (state.id && ids.some((id) => id !== state.id)) return [NO, 'other-id']
  for (const id of ids) await docker(90, 'rm', '-f', id)
  if ((await list()).length) return [NO, 'container']
  const exists = () => { try { return process.kill(state.pid, 0) } catch ({ code }) { return code !== 'ESRCH' } } // Signal 0 only asks.
  if (state.gone) return [YES, 'none'] // Seen once; by now Windows may have given the number to another process.
  if (!(state.pid > 0)) return [UNKNOWN, 'no-process-id']
  for (let i = 0; i < 10; i++) { if (!exists()) { state.gone = true; save(); return [YES, 'none'] } await new Promise((done) => setTimeout(done, 1000)) }
  return [NO, 'process']
}
async function finish() {
  const say = (...words) => console.log(['STAGE-A', product, ...words].join(' '))
  try { load() } catch { say('state unreadable') }
  state.results['nothing-left'] = await clean().catch(() => [UNKNOWN, 'failed'])
  for (const [name, value] of Object.entries(state.numbers)) say('number', name, value)
  for (const line of state.notes) say(line)
  for (const item of [...ITEMS, ...REFERENCES]) say(item, ...state.results[item] ?? [NOT_RUN, 'not-reached'])
  const path = verdict(state.results, PRODUCTS[product].window)
  say('path', ...path)
  const pass = path[0] === YES && ITEMS.every((item) => state.results[item]?.[0] === YES)
  say('all', pass ? '合格' : '不合格')
  process.exitCode = pass ? 0 : 1
}

// Only inside this trial's own workflow run: started by mistake elsewhere, nothing happens and nothing is removed.
const { RUNNER_ENVIRONMENT, GITHUB_ACTIONS, GITHUB_REPOSITORY, GITHUB_WORKFLOW_REF = '' } = process.env, [workflow, ref] = GITHUB_WORKFLOW_REF.split('@')
const allowed = RUNNER_ENVIRONMENT === 'github-hosted' && GITHUB_ACTIONS === 'true' && GITHUB_REPOSITORY === 'RetryYN/UNHARNESS-DEVELOPMENT' && workflow === `${GITHUB_REPOSITORY}/.github/workflows/trial-119-stage-a-orcad.yml` && /^refs\/pull\/\d+\/merge$/.test(ref) && Object.hasOwn(PRODUCTS, product ?? '')
const mode = { '--room': makeRoom, '--measure': measure, '--finish': finish }[process.argv[2]]
const fail = () => { console.log(`STAGE-A ${product} unexpected`); process.exit(1) } // Never the text of an error.
if (mode && allowed) { process.on('uncaughtException', fail); await mode().catch(fail); process.exit() }
else if (process.argv[1]?.endsWith('stage-a.mjs')) { console.log('STAGE-A all 未実施 not-allowed'); process.exitCode = 2 }
