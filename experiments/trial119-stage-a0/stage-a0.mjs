// Issue #119, experiment 2, stage A0: can a Windows container without a network hold the later test? No product is involved.
// --make-room removes two unused tools of the runner's image. --measure writes each result to a file as it goes; --finish always cleans up and prints one line per item.
import { execFile, execFileSync, spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { existsSync, mkdirSync, readdirSync, readFileSync, renameSync, statfsSync, writeFileSync } from 'node:fs'
import { dirname, isAbsolute } from 'node:path'
import { createInterface } from 'node:readline'
import { PROBE } from './probe.mjs'

const DIGEST = 'sha256:09877f8825d817738300d8a1a7636b56faee9521d350eada2c21bdfc77e41609' // ltsc2025, amd64
const IMAGE = ['mcr.microsoft.com/windows/server', DIGEST].join('@')
const [YES, NO, UNKNOWN, NOT_RUN, UNMEASURED] = ['成立', '不成立', '判定不能', '未実施', '未実測']
const ITEMS = ['docker-ready', 'disk-space', 'image-ready', 'container-start', 'configuration', 'container-user', 'loopback', 'named-pipe', 'file-access', 'input-read-only',
  'tcp-443-blocked', 'no-network-interface', 'udp-53', 'tcp-445', 'icmp', 'runner-folders-hidden', 'runner-variables-hidden', 'runner-processes-hidden', 'docker-pipe-closed',
  'result-copied', 'forced-stop', 'nothing-left', 'runner-connected']
const OPTIONAL = ['udp-53', 'tcp-445', 'icmp'] // No answer proves nothing, so these may stay unmeasured. An answer still fails.
const REMOVE = { android: 'C:\\Program Files (x86)\\Android\\android-sdk', haskell: 'C:\\ghcup' } // The only folders that are ever removed.
const REFERENCES = ['reference-dns-name', ...Object.keys(REMOVE).map((name) => `reference-removed-${name}`)]
const GB = 2 ** 30
const LABEL = 'trial119-a0'
const TRIAL = randomUUID().slice(0, 8)
const ROOT = `C:\\${LABEL}-${TRIAL}`

// ---- Judgement. before and after: the runner's own results, around the container's results.
const UNREACHABLE = [10049, 10050, 10051, 10065] // No usable address or no route. A timeout is not among them.
export function judge({ before, inside, after }) {
  const both = (check) => check(before) === true && check(after) === true // A control that failed is {}.
  const hidden = (found, sure) => found ? [NO, 'visible'] : sure ? [YES, 'hidden'] : [UNKNOWN, 'control-failed']
  const works = (code) => code === 0 ? [YES, 'works'] : [NO, 'failed']
  const counts = [inside.adapters, inside.routes]
  const bare = counts.some((count) => count > 0) ? [NO, 'found'] : counts.every((count) => count === 0) && both((one) => one.adapters > 0 && one.routes > 0) ? [YES, 'none-listed'] : [UNKNOWN, 'control-failed']
  const answer = (key) => inside[key] === 0 ? [NO, 'reached'] : [UNMEASURED, 'no-answer']
  return {
    'container-user': inside.user === true && inside.admin === false ? [YES, 'not-administrator'] : [NO, 'other-user'],
    loopback: works(inside.loopback),
    'named-pipe': works(inside.pipe),
    'file-access': works(inside.file),
    'input-read-only': inside.inputWrite === 0 ? [NO, 'writable'] : [5, 19].includes(inside.inputWrite) ? [YES, 'refused'] : [UNKNOWN, 'other-error'], // Access denied; write protected.
    // Blocked only when the runner could use it just before and just after, and the container's own connection test works.
    'tcp-443-blocked': inside.tcp443 === 0 ? [NO, 'reached'] : !both((one) => one.tcp443 === 0) ? [UNKNOWN, 'control-failed'] : inside.loopback === 0 && UNREACHABLE.includes(inside.tcp443) ? [YES, 'blocked'] : [UNKNOWN, 'other-error'],
    'no-network-interface': bare,
    'udp-53': answer('udp53'),
    'tcp-445': answer('tcp445'),
    icmp: answer('icmp'),
    'runner-folders-hidden': hidden(inside.folders?.includes(0), inside.folders?.length >= 4 && inside.folders.every((code) => code === 2 || code === 3) && both((one) => one.folders?.every((code) => code === 0))),
    'runner-variables-hidden': hidden(inside.names > 0, inside.names === 0 && both((one) => one.names > 0)),
    'runner-processes-hidden': hidden(inside.runnerProcesses > 0, inside.runnerProcesses === 0 && both((one) => one.runnerProcesses > 0)),
    // The runner opened the same name, and in the container there is no such file. A timeout proves nothing.
    'docker-pipe-closed': inside.dockerPipe === 0 ? [NO, 'opened'] : !both((one) => one.dockerPipe === 0) ? [UNKNOWN, 'control-failed'] : inside.dockerPipe === 2 ? [YES, 'not-found'] : [UNKNOWN, 'other-error']
  }
}

/** What Docker says it really made, against what was asked for. */
export function configured(made, source) {
  const { HostConfig: host, NetworkSettings: net, Mounts: mounts } = made
  const empty = (value) => Object.keys(value ?? {}).length === 0
  const wrong = [
    ['network', host.NetworkMode !== 'none' || Object.keys(net.Networks).join() !== 'none' || !!net.Networks.none.IPAddress || !!net.Networks.none.Gateway],
    ['user', made.Config.User !== 'ContainerUser'], ['isolation', host.Isolation !== 'process'],
    ['ports', host.PublishAllPorts !== false || !empty(host.PortBindings) || !empty(net.Ports)],
    ['mounts', mounts.length !== 1 || mounts[0].RW !== false || mounts[0].Destination.toLowerCase() !== 'c:\\in' || mounts[0].Source.toLowerCase() !== source.toLowerCase()]
  ].find(([, bad]) => bad)
  return wrong ? [NO, wrong[0]] : [YES, 'as-asked']
}

const stateFile = `${process.env.RUNNER_TEMP}\\trial119-a0.json`
const state = { results: {}, numbers: {} }
/** Written aside and renamed, so that a broken write never replaces a good file. */
function save() {
  try { writeFileSync(`${stateFile}.new`, JSON.stringify(state)); renameSync(`${stateFile}.new`, stateFile) } catch { throw new Error('state-not-written') }
}
const load = () => Object.assign(state, JSON.parse(readFileSync(stateFile, 'utf8')))
const set = (item, word, reason) => { state.results[item] = [word, reason]; save() }
const number = (name, value) => { state.numbers[name] = Math.round(value * 10) / 10; save() }
/** Nothing that Docker prints is shown. A failure carries no text. */
const docker = (seconds, ...args) => new Promise((resolve, reject) => {
  execFile('docker', args, { timeout: seconds * 1000, windowsHide: true }, (error, stdout) => error ? reject(new Error('docker')) : resolve(stdout.trim()))
})
class Stop extends Error {} // The reason is already recorded.
const stop = (item, word, reason) => { set(item, word, reason); throw new Stop() }

const COMMAND = (folder) => ['-NoProfile', '-NonInteractive', '-Command', `$in='${folder}'; & ([scriptblock]::Create([IO.File]::ReadAllText('${folder}\\probe.ps1')))`]
/** The runner's own results, or {} so that only the items that need them stay undetermined. */
const control = () => { try { return runControl() } catch { return {} } }
const runControl = () => JSON.parse(execFileSync(`${process.env.SystemRoot}\\System32\\WindowsPowerShell\\v1.0\\powershell.exe`, COMMAND(`${ROOT}\\control`), { timeout: 90_000, windowsHide: true, stdio: ['ignore', 'pipe', 'ignore'] }))

/** Free space in GB where the folder really is, or at its nearest existing parent. */
function room(folder) {
  for (let path = folder; isAbsolute(path); path = dirname(path)) {
    try { const { bavail, bsize } = statfsSync(path); return bavail * bsize / GB } catch ({ code }) { if (code !== 'ENOENT' || path === dirname(path)) break }
  }
  throw new Error('not-measured')
}

/** Removes the fixed folders, within four and a half minutes together. A failure is recorded; the free space decides later. */
async function makeRoom() {
  const end = Date.now() + 270_000
  try {
    number('free-before-removal-gb', room('C:\\'))
    for (const [name, path] of Object.entries(REMOVE)) {
      const found = existsSync(path)
      // rd removes a link itself and does not follow it. The prefix allows long paths.
      const late = found && await new Promise((resolve) => execFile(`${process.env.SystemRoot}\\System32\\cmd.exe`, ['/d', '/c', `rd /s /q "\\\\?\\${path}"`],
        { timeout: Math.max(1, end - Date.now()), windowsHide: true, windowsVerbatimArguments: true }, (error) => resolve(error?.killed === true)))
      set(`reference-removed-${name}`, '参考', !found ? 'not-found' : !existsSync(path) ? 'removed' : late ? 'timeout' : 'not-removed')
    }
    number('free-after-removal-gb', room('C:\\'))
  } catch { console.log('STAGE-A0 make-room failed') }
}

/** Pulls the image, and gives up when the disk runs low or the time is over. */
async function pull(free) {
  const begun = Date.now()
  let downloaded = null
  let given = null // Kept whatever the exit code is: the pull may end well just before it is stopped.
  const child = spawn('docker', ['pull', IMAGE], { stdio: ['ignore', 'pipe', 'ignore'], windowsHide: true })
  const give = (why) => { given ??= why; child.kill() }
  const low = () => { try { return free() < 4 ? 'disk-low' : null } catch { return 'not-measured' } }
  const watch = setInterval(() => { const why = low(); if (why) give(why); else if (Date.now() - begun > 18 * 60_000) give('timeout') }, 5000)
  const exit = new Promise((resolve) => child.on('error', () => resolve(-1)).on('close', resolve))
  createInterface({ input: child.stdout }).on('line', (line) => { if (line.includes('Download complete')) downloaded = Date.now() })
  const code = await exit
  clearInterval(watch)
  if (code === 0) given ??= low()
  if (given || code !== 0) stop('image-ready', given === 'disk-low' ? NO : UNKNOWN, given ?? 'pull-failed')
  number('pull-total-seconds', (Date.now() - begun) / 1000)
  if (downloaded) number('last-download-seconds', (downloaded - begun) / 1000)
}

async function measure() {
  let item = 'docker-ready'
  try {
    try { load() } catch {} // Nothing is there when no room was made.
    save()
    const data = await docker(60, 'info', '--format', '{{.DockerRootDir}}|{{.OSType}}')
    const [folder, type] = data.split('|')
    if (type !== 'windows') stop(item, NO, 'not-windows')
    set(item, YES, 'windows')

    item = 'disk-space'
    const free = () => room(folder)
    number('free-before-gb', free())
    if (free() < 30) stop(item, NO, 'docker-below-30-gb') // 6.7 GB compressed, about three times that unpacked (an estimate), and a reserve.
    if (room(dirname(stateFile)) < 1) stop(item, NO, 'results-below-1-gb')
    set(item, YES, 'enough')

    item = 'image-ready'
    await pull(free)
    number('image-gb', Number(await docker(60, 'image', 'inspect', IMAGE, '--format', '{{.Size}}')) / GB)
    number('free-after-gb', free())
    set(item, YES, 'pulled-by-digest')

    item = 'container-start'
    const mark = randomUUID()
    const worker = execFileSync(`${process.env.SystemRoot}\\System32\\WindowsPowerShell\\v1.0\\powershell.exe`, ['-NoProfile', '-Command', '(Get-Process Runner.Worker -ErrorAction SilentlyContinue | Select-Object -First 1).Path'], { encoding: 'utf8', timeout: 60_000, windowsHide: true, stdio: ['ignore', 'pipe', 'ignore'] }).trim()
    const [, pipe] = /^npipe:\/{4}\.\/pipe\/([\w.-]+)$/.exec(await docker(60, 'context', 'inspect', '--format', '{{.Endpoints.docker.Host}}')) ?? []
    if (!pipe) stop(item, UNKNOWN, 'docker-pipe-name')
    const folders = [worker && dirname(dirname(worker)), process.env.RUNNER_TEMP, process.env.RUNNER_WORKSPACE, process.env.GITHUB_WORKSPACE].filter(Boolean) // Fewer than four: undetermined.
    for (const [place, out, stay] of [['control', `${ROOT}\\control-out`, false], ['in', 'C:\\out', true]]) {
      mkdirSync(`${ROOT}\\${place}`, { recursive: true })
      writeFileSync(`${ROOT}\\${place}\\probe.ps1`, PROBE)
      writeFileSync(`${ROOT}\\${place}\\config.json`, JSON.stringify({ folders, pipe, out, mark, stay }))
    }
    const input = () => readdirSync(`${ROOT}\\in`).sort().map((name) => `${name}\n${readFileSync(`${ROOT}\\in\\${name}`, 'utf8')}`).join('\n')
    const given = input()
    const before = control()
    state.trial = TRIAL
    save() // Before anything is made, so that the last step knows what to remove.
    // No variables, no Docker pipe and no writable folder of the runner are passed on.
    const id = state.id = await docker(120, 'create', '--name', `${LABEL}-${TRIAL}`, '--label', `${LABEL}=${TRIAL}`, '--pull', 'never', '--network', 'none', '--isolation', 'process', '--user', 'ContainerUser', '--log-driver', 'none',
      '-v', `${ROOT}\\in:C:\\in:ro`, IMAGE, 'powershell.exe', ...COMMAND('C:\\in'))
    save()
    const child = spawn('docker', ['start', '--attach', id], { stdio: ['ignore', 'pipe', 'ignore'], windowsHide: true })
    const inside = await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error('timeout')), 4 * 60_000)
      child.on('error', reject).on('close', () => reject(new Error('ended')))
      createInterface({ input: child.stdout }).on('line', (line) => { try { resolve(JSON.parse(line)); clearTimeout(timer) } catch {} })
    })
    set(item, YES, 'answered')
    set('reference-dns-name', '参考', inside.dnsName === 0 ? 'answered' : 'no-answer')
    const unchanged = () => { try { return input() === given } catch { return false } }
    const report = (after, ready) => {
      const results = judge({ before, inside, after })
      if (!unchanged()) results['input-read-only'] = [NO, 'changed-outside']
      for (const [name, [word, reason]] of Object.entries(results)) if (ready(reason)) set(name, word, reason)
    }
    report({}, (reason) => reason !== 'control-failed') // What the container alone decides is kept before the second control runs.
    report(control(), () => true)

    // Each on its own: a failure leaves the others, and what was found inside, as they are.
    for (const [name, work] of [
      ['configuration', async () => configured(JSON.parse(await docker(60, 'inspect', id))[0], `${ROOT}\\in`)],
      ['forced-stop', async () => {
        state.pid = Number(await docker(60, 'inspect', id, '--format', '{{.State.Pid}}'))
        await docker(60, 'kill', id)
        return await docker(60, 'inspect', id, '--format', '{{.State.Running}}') === 'false' ? [YES, 'stopped'] : [NO, 'running']
      }],
      ['result-copied', async () => {
        await docker(60, 'cp', `${id}:C:\\out\\mark`, `${ROOT}\\mark`)
        return readFileSync(`${ROOT}\\mark`, 'utf8') === mark ? [YES, 'same-text'] : [NO, 'other-text']
      }]
    ]) set(name, ...await work().catch(() => [UNKNOWN, 'failed']))
  } catch (error) {
    if (error.message === 'state-not-written') { console.log('STAGE-A0 state not-written'); process.exitCode = 1 }
    else if (!(error instanceof Stop)) try { set(item, UNKNOWN, ['docker', 'timeout', 'ended', 'not-measured'].includes(error.message) ? error.message : 'unexpected') } catch { console.log('STAGE-A0 state not-written'); process.exitCode = 1 }
  }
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
  if (!(state.pid > 0)) return [UNKNOWN, 'no-process-id']
  for (let i = 0; i < 10; i++) { if (!exists()) return [YES, 'none']; await new Promise((done) => setTimeout(done, 1000)) }
  return [NO, 'process']
}
async function finish() {
  try { load() } catch { console.log('STAGE-A0 state unreadable') }
  state.results['nothing-left'] = await clean().catch(() => [UNKNOWN, 'failed'])
  const online = await fetch('https://github.com/', { method: 'HEAD', signal: AbortSignal.timeout(20_000) }).then(({ ok }) => ok, () => false)
  state.results['runner-connected'] = online ? [YES, 'later-step-ran'] : [NO, 'no-answer']
  for (const [name, value] of Object.entries(state.numbers)) console.log(`STAGE-A0 number ${name} ${value}`)
  for (const item of [...ITEMS, ...REFERENCES]) console.log(`STAGE-A0 ${item} ${(state.results[item] ?? [NOT_RUN, 'not-reached']).join(' ')}`)
  const pass = ITEMS.every((item) => state.results[item]?.[0] === YES || (OPTIONAL.includes(item) && state.results[item]?.[0] === UNMEASURED))
  console.log(`STAGE-A0 all ${pass ? '合格' : '不合格'}`)
  process.exitCode = pass ? 0 : 1
}

const allowed = process.env.RUNNER_ENVIRONMENT === 'github-hosted'
if (process.argv[2] === '--make-room' && allowed) await makeRoom()
else if (process.argv[2] === '--measure' && allowed) { await measure(); process.exit() }
else if (process.argv[2] === '--finish' && allowed) await finish()
else if (process.argv[1]?.endsWith('stage-a0.mjs')) { console.log('STAGE-A0 all 未実施 not-allowed'); process.exitCode = 2 }
