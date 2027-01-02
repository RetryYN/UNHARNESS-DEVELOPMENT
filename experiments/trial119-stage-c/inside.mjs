// Runs in the container only. hold <minutes>: keeps it open. check: what the products need, without them. known: our own processes of known consumption.
// drive <product> <load> <orcad|electron>: starts one product, lets it rest, gives the parents their messages, and then only watches files. Prints fixed words and numbers; what the products print goes nowhere.
// Derived from stage A for orcad. README.md gives the reason for each change.
import { execFile, spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { appendFileSync, copyFileSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { connect, createServer } from 'node:net'
import { dirname } from 'node:path'
import { createInterface } from 'node:readline'
import { fileURLToPath } from 'node:url'
import { compare, table, there } from './details.mjs'
import { received } from './received.mjs'
import { RULES } from './rules.mjs'

const SELF = fileURLToPath(import.meta.url)
const IN = dirname(SELF)
const [mode, ...rest] = process.argv.slice(2)
const pause = (ms) => new Promise((done) => setTimeout(done, ms))
const SECOND = Number(process.env.TRIAL_SECOND_MS ?? 1000) // Shorter only in the tests without a product.

// ---- check: one process listens, another one connects, over 127.0.0.1 and over a named pipe.
const TEXT = 'trial119'
async function check() {
  const pipe = `\\\\.\\pipe\\${randomUUID()}`
  const servers = [['127.0.0.1', 0], [pipe]].map((where) => createServer((socket) => socket.on('error', () => {}).pipe(socket)).listen(...where.reverse()))
  await Promise.all(servers.map((server) => new Promise((done) => server.on('listening', done).on('error', done))))
  const other = (...args) => new Promise((done) => execFile(process.execPath, [SELF, ...args], { timeout: 60_000, windowsHide: true }, (error, out) => { try { done(error ? {} : JSON.parse(out)) } catch { done({}) } }))
  console.log(JSON.stringify(await other('peer', String(servers[0].address()?.port), pipe)))
  console.log(JSON.stringify(await other('load'))) // Apart, because a part may end its process.
}
async function peer(port, pipe) {
  const answered = (where) => new Promise((done) => {
    let text = ''
    const socket = connect(where).setEncoding('utf8').on('error', () => done(false)).on('data', (part) => { text += part; if (text === TEXT) done(true) })
    socket.setTimeout(10_000, () => done(false)).write(TEXT)
  })
  console.log(JSON.stringify({ tcp: await answered({ host: '127.0.0.1', port: Number(port) }), pipe: await answered(pipe) }))
}
/** Loading a DLL that is no addon fails in any case, but with this message only after Windows has loaded it. */
function missing() {
  return ['user32.dll', 'gdi32.dll', 'dwmapi.dll', 'uxtheme.dll', 'd3d11.dll', 'dxgi.dll', 'dwrite.dll', 'mf.dll', 'mfplat.dll', 'opengl32.dll', 'dbghelp.dll', 'winmm.dll', 'winspool.drv'].filter((name) => { try { process.dlopen({ exports: {} }, name); return false } catch ({ message }) { return !message.includes('did not self-register') } })
}

// ---- drive
const WORK = process.env.TRIAL_WORK ?? 'C:\\work' // Everything is written in this new folder; if it exists, mkdirSync fails.
const [data, repo, home] = ['data', 'repo', 'home'].map((name) => `${WORK}\\${name}`)
const [product, load, form] = rest
const standIn = [`${IN}\\stand-in.mjs`, product, WORK]
const env = { ...process.env, DO_NOT_TRACK: '1', USERPROFILE: home, APPDATA: `${home}\\roaming`, LOCALAPPDATA: `${home}\\local`, TEMP: `${home}\\temp`, TMP: `${home}\\temp` }
// What was expected and how it was, by step. Shown only for a step that did not succeed.
const seen = new Map(), passed = new Set()
let step = 'server-start'
const see = (field, word, at = step) => { seen.set(`${at} ${field}`, word); return word }
class Ended extends Error {}
const end = (reason) => { throw new Ended(reason) }
let exited = false, served
async function until(seconds, test) {
  for (const last = Date.now() + seconds * SECOND; Date.now() < last; await pause(SECOND / 2)) {
    try { if (await test()) return } catch (error) { if (error instanceof Ended) throw error }
    if (exited) { await pause(3 * SECOND); if (!await subject.alive().catch(() => false)) end('server-exited') } // A launcher may end while its server lives.
  }
  end('timeout')
}
const REFUSAL = /^(capability_unsupported|structured_agent_session_unsupported|forbidden|unauthorized|permission_denied)$/
/** One command of the product. Tells our own wrong call, a refusal that the product names, and a failure of unknown cause apart. */
const run = (file, ...args) => new Promise((resolve, reject) => {
  execFile(file, args, { env, cwd: repo, timeout: 120 * SECOND, windowsHide: true, maxBuffer: 2 ** 26 }, (error, out, err) => {
    if (!error) return resolve(out.trim())
    let code; try { code = JSON.parse(out).error.code } catch {}
    see('error-code', there(code))
    reject(error.killed ? new Ended('timeout') : typeof error.code !== 'number' || code === 'invalid_argument' || /\bUSAGE\b/.test(out + err) ? error : new Ended(REFUSAL.test(code) ? 'refused' : 'command-failed'))
  })
})
const answer = (text) => { try { return JSON.parse(text) ?? {} } catch { return end('unknown-answer') } }
const serve = (file, ...args) => {
  const child = served = spawn(file, args, { env, cwd: WORK, stdio: ['ignore', 'ignore', 'pipe'], windowsHide: true }).on('error', () => { exited = true })
  child.on('exit', (code) => { exited = true; see('server-exit', code === null ? 'absent' : `count-${Math.min(code >>> 0, 999)}`, 'server-kind') })
  // Orca tells only here why it took Electron, or why orcad did not start. Which of these known sentences came is told, never the text.
  createInterface({ input: child.stderr }).on('line', (line) => { for (const [field, form] of SAID) if (form.test(line)) see(field, 'present', 'server-kind') })
}
const SAID = Object.entries({
  'said-orcad': /^\[serve\] running on orcad /, 'said-electron': /^\[serve\] using Electron serve: /,
  'why-template': /carries no orcad template/, 'why-slot': /the orcad slot /, 'why-download': /download|fetch failed/, 'why-preflight': /did not answer its native preflight/,
  'why-terminals': /orcad cannot run terminals here/, 'why-selection': /orcad selection failed|did not answer which serve host|could not check orcad/, 'why-profile': /has SSH targets/,
  'stop-startup': /^orcad: failed to start:/, 'stop-data-root': /the orcad data root /, 'stop-readiness': /runtime failed readiness/, 'stop-process-table': /Windows process table/, 'stop-runtime': /bundled Orca runtime/
})

const t3 = {
  exe: `${IN}\\product\\t3-0.1.18-win32-x64\\t3.exe`,
  async start() {
    Object.assign(env, { T3CODE_HOME: data })
    mkdirSync(`${data}\\userdata`)
    const config = { source: 'local', commandPath: process.execPath, commandArgs: standIn, customModels: ['stand-in'] }
    writeFileSync(`${data}\\userdata\\settings.json`, JSON.stringify({ enableProviderUpdateChecks: false, providerInstances: { 'stand-in': { driver: 'acpRegistry', displayName: 'stand-in', enabled: true, config } } }))
    serve(this.exe, 'serve', '--host', '127.0.0.1', '--port', '3119')
  },
  alive: async () => see('health', compare((await fetch('http://127.0.0.1:3119/.well-known/t3/environment')).ok, true)) === 'match',
  async registered() {
    const token = await run(this.exe, 'auth', 'session', 'issue', '--token-only')
    see('token', there(token))
    const { ticket } = await (await fetch('http://127.0.0.1:3119/api/auth/websocket-ticket', { method: 'POST', headers: { authorization: `Bearer ${token}` } })).json()
    see('ticket', there(ticket))
    const socket = new WebSocket(`ws://127.0.0.1:3119/ws?orchestrationProtocol=2&wsTicket=${encodeURIComponent(ticket)}`)
    const value = await new Promise((resolve, reject) => {
      setTimeout(() => reject(new Ended('timeout')), 20 * SECOND)
      socket.onerror = reject
      socket.onopen = () => socket.send(JSON.stringify({ _tag: 'Request', id: '1', tag: 'server.getSettings', payload: {}, headers: [] }))
      socket.onmessage = ({ data: text }) => { try { for (const one of [JSON.parse(text)].flat()) if (one._tag === 'Exit' && one.requestId === '1') one.exit._tag === 'Success' ? resolve(one.exit.value) : end('command-failed') } catch (error) { reject(error instanceof Ended ? error : new Ended('unknown-answer')) } }
    }).finally(() => socket.close())
    see('instances', table(value?.providerInstances))
    if (!value?.providerInstances) end('unknown-answer')
    const one = value.providerInstances['stand-in']
    see('instance', table(one))
    return [
      see('driver', compare(one?.driver, 'acpRegistry')), see('enabled', compare(one?.enabled, true)), see('source', compare(one?.config?.source, 'local')),
      see('command-path', compare(one?.config?.commandPath, process.execPath)), see('command-args', compare(one?.config?.commandArgs, standIn)), see('custom-models', compare(one?.config?.customModels, ['stand-in']))
    ].every((word) => word === 'match')
  },
  async folder() { await run(this.exe, 'project', 'add', repo); see('project-added', 'present') },
  async parent(number) {
    const { threadId } = answer(await run(this.exe, 'thread', 'start', repo, `STAGE-C-PARENT-${number}`, '--title', `parent ${number}`, '--provider', 'stand-in', '--model', 'stand-in', '--json'))
    if (see('thread-id', there(threadId)) !== 'present') end('unknown-answer')
  },
  kind: async () => 't3',
  /** The process that was started is still there, and the server answers. */
  async same() { if (exited) return 'server-exited'; try { return await this.alive() ? 'ok' : 'server-unmatched' } catch { return 'server-unmatched' } },
  pid: () => served.pid,
  read: async () => null // The parents read, with the tool that T3 Code gives to them.
}
const NODE = '86fc4785327db5f5c7558dc6156c543b433c313e813a222e088086222ab4afa6'
const RUNTIME = `${data}\\orcad-artifacts\\node\\${NODE}\\node.exe`
const orca = {
  exe: `${IN}\\product\\resources\\bin\\orca.exe`,
  async start() {
    Object.assign(env, { ORCA_USER_DATA_PATH: data, ORCA_DISABLE_GPU: '1' }, form === 'electron' && { ORCA_SERVE_RUNTIME: 'electron' }) // No ORCA_SERVE_RUNTIME: orcad is what Orca takes by itself.
    mkdirSync(dirname(RUNTIME), { recursive: true })
    copyFileSync(`${IN}\\orcad-node.exe`, RUNTIME) // Where Orca looks before it downloads (pinned-runtime-materializer.ts). Orca compares the hash itself.
    // Orca asks for the version within about a second, so the wrapper answers it, as in Orca's own test tool.
    writeFileSync(`${WORK}\\aug.cmd`, `@echo off\r\nif "%~1"=="--version" (echo 1.2.0& exit /b 0)\r\n"${process.execPath}" ${standIn.map((one) => `"${one}"`).join(' ')}\r\n`)
    writeFileSync(`${data}\\orca-data.json`, JSON.stringify({
      // As in each profile that Orca makes itself. Without it, Orca takes this for a profile from before its Chat UI and empties nativeChatProviders at the first start.
      chatUiLaunchTipAudience: { version: 1, membership: 'excluded', basis: 'new-profile' },
      settings: {
        automaticUpdateMode: 'off', automaticUpdates: false, nativeChatProviders: { aug: true }, agentCmdOverrides: { aug: `"${WORK}\\aug.cmd"` },
        telemetry: { optedIn: false, installId: '00000000-0000-4000-8000-000000000000', existedBeforeTelemetryRelease: false }
      },
      onboarding: { flowVersion: 4, closedAt: 1, outcome: 'completed', lastCompletedStep: 5 }
    }))
    serve(this.exe, 'serve', '--bind', '127.0.0.1', '--port', '6768', '--no-pairing', '--json')
  },
  alive: async () => see('reachable', compare((await orca.cli('status')).runtime?.reachable, true)) === 'match',
  cli: async (...args) => { const { ok, result } = answer(await run(orca.exe, ...args, '--json')); see('answer-ok', compare(ok, true)); see('answer-result', there(result)); return ok === true && result ? result : end('unknown-answer') },
  /** The image and the time of creation of a process, or nothing when no process has this number. */
  async process(pid) {
    const [made, image = ''] = (await run('powershell.exe', '-NoProfile', '-NonInteractive', '-Command', `$p = Get-Process -Id ${pid} -ErrorAction SilentlyContinue; if ($p) { $p.StartTime.ToFileTimeUtc(); $p.Path } else { 'none' }`)).split(/\r?\n/)
    return /^\d+$/.test(made) ? { made, image: image.toLowerCase() } : made === 'none' ? undefined : end('server-unmatched')
  },
  /** The process that serves. Orca makes a random runtimeId in each server process and writes it with its process number (runtime-metadata-publication.ts). The server's own answer comes last. */
  async server() {
    const { runtimeId, pid, startedAt } = JSON.parse(readFileSync(`${data}\\orca-runtime.json`, 'utf8'))
    if (see('server-id', compare(Number.isInteger(pid) && pid > 0, true)) !== 'match') end('unknown-answer')
    const found = await this.process(pid)
    if (see('server-process', there(found)) !== 'present') end('server-exited')
    if ([see('server-image', there(found.image)), see('server-runtime', there(runtimeId))].some((word) => word !== 'present')) end('server-unmatched') // What cannot be read proves no change.
    if (see('server-made', compare(Number(found.made) / 10_000 - 11_644_473_600_000 <= startedAt, true)) !== 'match') end('server-unmatched') // A later process got the number.
    const { app, runtime } = await this.cli('status')
    if ([see('reachable', compare(runtime?.reachable, true)), see('answer-process', compare(app?.pid, pid)), see('answer-runtime', compare(runtime?.runtimeId, runtimeId))].some((word) => word !== 'match')) end('server-unmatched')
    return { runtimeId, pid, ...found }
  },
  /** Is it still the server of the start? Otherwise another one answers, or the first one is gone, or this cannot be told. */
  async same() {
    let now; try { now = await this.server() } catch {}
    if (now) return ['runtimeId', 'pid', 'made', 'image'].map((name) => see(`same-${name.toLowerCase()}`, compare(now[name], this.first[name]))).every((word) => word === 'match') ? 'ok' : 'server-replaced'
    try { return see('first-server', there((await this.process(this.first.pid))?.made === this.first.made)) === 'present' ? 'server-unmatched' : 'server-exited' } catch { return 'server-unmatched' }
  },
  /** Which program really serves. */
  async kind() {
    const { image } = this.first = await this.server()
    const is = (field, path) => see(field, compare(image, path.toLowerCase())) === 'match'
    return is('image-orcad', `${data}\\orcad-artifacts\\win32-x64\\runtimes\\node-${NODE}\\node.exe`) ? 'orcad' : is('image-electron', `${IN}\\product\\Orca.exe`) ? 'electron' : 'other'
  },
  async registered() { // No CLI command shows these, so this asks as the CLI does, over the same local pipe.
    const { authToken, transports } = JSON.parse(readFileSync(`${data}\\orca-runtime.json`, 'utf8'))
    see('runtime-file', 'present')
    const pipe = transports?.find(({ kind }) => kind === 'named-pipe')
    see('named-pipe', there(pipe?.endpoint))
    const socket = connect(pipe.endpoint)
    const reply = await new Promise((resolve, reject) => {
      let text = ''
      socket.setTimeout(20 * SECOND, () => reject(new Ended('timeout'))).on('error', reject).setEncoding('utf8').on('data', (part) => {
        text += part
        for (const line of text.split('\n').slice(0, -1)) try { const one = JSON.parse(line); if (one.id === '1') resolve(one) } catch { reject(new Ended('unknown-answer')) }
      })
      socket.write(`${JSON.stringify({ id: '1', authToken, method: 'settings.get' })}\n`)
    }).finally(() => socket.destroy())
    if (see('reply-ok', compare(reply.ok, true)) !== 'match') end('command-failed')
    const { settings } = reply.result ?? {}
    see('settings', there(settings))
    if (!settings) end('unknown-answer')
    const { nativeChatDefaults: chat, agentCmdOverrides: commands } = settings
    see('chat-defaults', table(chat)); see('chat-providers', table(chat?.nativeChatProviders)); see('command-overrides', table(commands))
    return [see('chat-aug', compare(chat?.nativeChatProviders?.aug, true)), see('command-aug', compare(commands?.aug, `"${WORK}\\aug.cmd"`))].every((word) => word === 'match')
  },
  async folder() { await this.cli('repo', 'add', '--path', repo, '--kind', 'folder'); see('project-added', 'present') },
  pid() { return this.first.pid },
  /** What Orca shows of the chat of each child. Which chat it is, the child was told by Orca itself. */
  async read(wanted) {
    const { agents } = await this.cli('agent', 'list'), found = new Map()
    for (const { child, chat } of wanted) {
      if (!chat || agents.filter((one) => one.orcaSessionId === chat && one.kind === 'chat').length !== 1) continue
      const { entries, limited } = await this.cli('agent', 'read', chat, '--limit', '100')
      const shown = entries.flatMap((one) => one.kind === 'tool' ? [['tool', one.name]] : one.kind !== 'message' ? [] : one.role === 'assistant' ? [['text', one.text]] : one.role === 'user' ? [['asked', one.text]] : [])
      found.set(child, received({ entries: shown, limited: limited || entries.some((one) => one.shortened) }, child, RULES.child))
    }
    return found
  },
  async parent(number) {
    const { outcome } = await this.cli('agent', 'launch', '--agent', 'aug', '--surface', 'chat', '--worktree', `path:${repo}`, '--prompt', `STAGE-C-PARENT-${number}`)
    if (see('outcome-kind', compare(outcome?.kind, 'structured')) !== 'match') end(outcome?.kind === 'terminal' ? 'terminal' : 'unknown-answer')
  }
}
const subject = { t3, orca }[product]

/** All that the stand-ins wrote, one JSON object for each line. A line that is still being written is left for the next time. */
const events = () => readFileSync(`${WORK}\\events`, 'utf8').split('\n').slice(0, -1).map((line) => JSON.parse(line))
const WORDS = new Set(['timeout', 'script-fault', 'command-failed', 'start-failed', 'unknown-answer', 'tools-missing', 'tools-failed', 'not-completed', 'unidentified', 'other-delegation', 'wrong-result', 'refused', 'terminal'])
async function drive() {
  const { parents, children } = RULES.loads[load], T = RULES.seconds
  const say = (reason) => {
    if (reason === 'ok') passed.add(step)
    else for (const [key, word] of seen) { const [at] = key.split(' '); if (at === step || !passed.has(at)) console.log(`detail ${key} ${word}`) }
    console.log(`${step} ${reason}`)
  }
  /** A mark for the meter outside. It has a moment to take it before anything else happens. */
  const phase = async (name, ms = 300) => { const at = Date.now(); console.log(`phase ${name} ${at}`); await pause(ms); return at }
  /** Waits without asking the product anything: only whether its process is still there. */
  const rest = async (from, seconds) => {
    for (const last = from + seconds * SECOND; Date.now() < last;) {
      await pause(Math.min(5 * SECOND, Math.max(1, last - Date.now())))
      try { process.kill(subject.pid(), 0) } catch ({ code }) { if (code === 'ESRCH') end('server-exited') }
    }
  }
  process.on('uncaughtException', () => { say('script-fault'); console.log('done'); process.exit() })
  const report = () => { // Numbers and fixed words only. The program outside lets nothing else through.
    if (!/(^|\n)$/.test(readFileSync(`${WORK}\\events`, 'utf8'))) end('script-fault') // Half a line: something is missing.
    const all = events(), one = (e, child) => all.find((each) => each.e === e && each.child === child), n = (value) => Number.isFinite(value) ? value : '-'
    for (let i = 1; i <= children; i++) {
      const done = one('done', i), got = all.filter((each) => each.e === 'got' && each.child === i).at(-1)
      console.log(['child', i, n(one('asking', i)?.at), n(one('child', i)?.at), n(done?.last), one('reported', i) ? 1 : 0, n(one('told', i)?.when), n(done?.texts), n(done?.tools), n(got?.gotTexts), n(got?.gotTools), n(done?.late), n(done?.pipe), got?.word ?? 'unread', got?.why ?? '-'].join(' '))
    }
    for (const { pid, made } of all.filter((each) => each.e === 'process')) console.log(['stand-in', pid, made, n(all.filter((each) => each.e === 'cpu' && each.pid === pid && each.made === made).at(-1)?.cpu)].join(' '))
    console.log(`wakes ${all.filter((each) => each.e === 'wake').length}`)
    for (const { who, word } of all.filter((each) => each.e === 'fault')) if (/^(parent-\d|child-\d|reader|other)$/.test(who)) console.log(`fault ${who} ${WORDS.has(word) ? word : 'script-fault'}`)
  }
  console.log(`driver ${process.pid}`)
  try {
    mkdirSync(WORK)
    for (const folder of [data, repo, home, env.APPDATA, env.LOCALAPPDATA, env.TEMP]) mkdirSync(folder)
    writeFileSync(`${WORK}\\events`, ''); writeFileSync(`${WORK}\\load`, JSON.stringify({ load: { parents, children }, child: RULES.child }))
    await phase('base-start')
    await pause(T.base * SECOND)
    await phase('base-end')
    await subject.start()
    await until(300, () => subject.alive())
    say('ok')
    step = 'server-kind'
    const kind = await subject.kind()
    if (product === 'orca') console.log(`form ${kind}`)
    if (product === 'orca' && kind !== form) end(kind === 'electron' ? 'electron-instead' : 'unknown-answer')
    console.log(`server ${subject.pid()} ${Date.now()}`)
    say('ok')
    step = 'registered'
    if (!await subject.registered()) end('not-kept')
    await subject.folder() // Before the rest, so that only the work itself falls into the load.
    say('ok')
    step = 'rested'
    await rest(await phase('ready'), T.warm)
    await rest(await phase('idle-start'), T.idle)
    await phase('idle-end')
    say('ok')
    step = 'worked'
    await phase('load-start', 1000)
    const begun = Date.now() // Before the first request goes out. All limits of the product count from here, not from the mark.
    console.log(`asked ${begun}`)
    for (let i = 1; i <= parents; i++) await subject.parent(i)
    await rest(begun, T.load)
    await phase('load-end')
    await rest(begun, T.load + T.tail)
    await phase('tail-end')
    say('ok')
    step = 'read'
    const wanted = events().filter((one) => one.e === 'child') // One that never started has nothing to read.
    for (const round of [1, 2]) {
      const have = () => events().filter((one) => one.e === 'got' && one.round === round)
      if (product === 't3') { writeFileSync(`${WORK}\\read-${round}`, ''); try { await until(90, () => have().length === wanted.length) } catch (error) { if (error.message !== 'timeout') throw error } }
      else try { for (const [child, got] of await subject.read(wanted)) note({ e: 'got', round, child, ...got }) } catch (error) { note({ e: 'fault', who: 'reader', word: error instanceof Ended ? error.message : 'script-fault' }) }
      if (have().length === wanted.length && have().every(({ word }) => word === 'match')) break
      if (round === 1) await pause(30 * SECOND)
    }
    say('ok')
    step = 'same-server'
    const word = await subject.same()
    say(word)
  } catch (error) { say(error instanceof Ended ? error.message : 'script-fault') }
  let stopped = false
  try { // The server alone is ended, and then counted from outside what stays.
    const pids = [...new Set([subject.first || product === 't3' ? subject.pid() : undefined, served?.pid])].filter(Boolean)
    for (const pid of pids) try { process.kill(pid) } catch {}
    await pause(20 * SECOND)
    stopped = pids.length > 0 && pids.every((pid) => { try { process.kill(pid, 0); return false } catch ({ code }) { return code === 'ESRCH' } }) // Signal 0 only asks.
    await phase('stopped')
  } catch {}
  // Orca's own record, when what it shows does not hold everything. Opened only now: nothing of Orca writes to it any more.
  const last = (child) => events().filter((one) => one.e === 'got' && one.child === child).at(-1)
  if (product === 'orca') try {
    const open = events().filter((one) => one.e === 'child' && one.chat && ['partly', 'unread', undefined].includes(last(one.child)?.word)).map(({ child, chat }) => ({ child, chat }))
    if (open.length && !stopped) console.log('record writer-there')
    else if (open.length) {
      for (const [child, got] of Object.entries(JSON.parse(await run(`${IN}\\orcad-node.exe`, '--no-warnings', `${IN}\\journal.mjs`, data, JSON.stringify(open), JSON.stringify(RULES.child))))) note({ e: 'got', round: 3, child: Number(child), ...got })
      console.log('record read')
    }
  } catch { console.log('record unreadable') }
  // The last reading, after everything has ended. Only a report that is whole says so.
  step = 'reported'
  try { report(); say('ok') } catch { say('script-fault') }
}
const note = (one) => appendFileSync(`${WORK}\\events`, `${JSON.stringify({ at: Date.now(), ...one })}\n`)

if (mode === 'hold') setTimeout(() => {}, Number(rest[0]) * 60_000)
else if (mode === 'known' || mode === 'known-part') await import('./known.mjs')
else if (mode === 'peer') { await peer(...rest); process.exit() }
else if (mode === 'load') console.log(JSON.stringify({ missing: missing() }))
else if (mode === 'check' || mode === 'drive') { await { check, drive }[mode](); console.log('done'); process.exit() }
