// Runs in the container only. hold: keeps it open. check: what the products need, without them, and which usual DLLs of a desktop are missing. drive <product>: starts one product,
// gives the parent its one message, and then only watches. Prints fixed words; what the products print goes nowhere.
import { execFile, spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { connect, createServer } from 'node:net'
import { dirname } from 'node:path'
import { fileURLToPath } from 'node:url'
import { compare, table, there } from './details.mjs'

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
const standIn = [`${IN}\\stand-in.mjs`, rest[0], WORK]
const env = { ...process.env, DO_NOT_TRACK: '1', USERPROFILE: home, APPDATA: `${home}\\roaming`, LOCALAPPDATA: `${home}\\local`, TEMP: `${home}\\temp`, TMP: `${home}\\temp` }
// What was expected and how it was, by step. Shown only for a step that did not succeed.
const seen = new Map(), passed = new Set()
let step = 'server-start'
const see = (field, word, at = step) => { seen.set(`${at} ${field}`, word); return word }
class Ended extends Error {}
const end = (reason) => { throw new Ended(reason) }
let exited = false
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
const serve = (file, ...args) => spawn(file, args, { env, cwd: WORK, stdio: 'ignore', windowsHide: true }).on('error', () => { exited = true }).on('exit', () => { exited = true })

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
  async parent() {
    await run(this.exe, 'project', 'add', repo)
    see('project-added', 'present')
    const { threadId } = answer(await run(this.exe, 'thread', 'start', repo, 'STAGE-A-PARENT', '--title', 'parent', '--provider', 'stand-in', '--model', 'stand-in', '--json'))
    if (see('thread-id', there(threadId)) !== 'present') end('unknown-answer')
  }
}
const orca = {
  exe: `${IN}\\product\\resources\\bin\\orca.exe`,
  async start() {
    Object.assign(env, { ORCA_USER_DATA_PATH: data, ORCA_SERVE_RUNTIME: 'electron', ORCA_DISABLE_GPU: '1' })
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
  async parent() {
    await this.cli('repo', 'add', '--path', repo, '--kind', 'folder')
    see('project-added', 'present')
    const { outcome } = await this.cli('agent', 'launch', '--agent', 'aug', '--surface', 'chat', '--worktree', `path:${repo}`, '--prompt', 'STAGE-A-PARENT')
    if (see('outcome-kind', compare(outcome?.kind, 'structured')) !== 'match') end(outcome?.kind === 'terminal' ? 'terminal' : 'unknown-answer')
  }
}
const subject = { t3, orca }[rest[0]]

async function drive() {
  let told = 0
  // The stand-ins write "<step> <reason>", and "seen <step> <field> <word>" for what they saw.
  const results = () => {
    const lines = readFileSync(`${WORK}\\log`, 'utf8').split('\n').slice(told, -1).map((line) => line.split(' '))
    told += lines.length
    return lines.filter(([name, at, field, word]) => name !== 'seen' || (see(field, word, at), false))
  }
  const say = (reason) => {
    if (reason === 'ok') passed.add(step)
    else for (const [key, word] of seen) { const [at] = key.split(' '); if (at === step || !passed.has(at)) console.log(`detail ${key} ${word}`) }
    console.log(`${step} ${reason}`)
  }
  process.on('uncaughtException', () => { say('script-fault'); console.log('done'); process.exit() })
  try {
    mkdirSync(WORK)
    for (const folder of [data, repo, home, env.APPDATA, env.LOCALAPPDATA, env.TEMP]) mkdirSync(folder)
    writeFileSync(`${WORK}\\log`, '')
    await subject.start()
    await until(180, () => subject.alive())
    say('ok')
    step = 'registered'
    if (!await subject.registered()) end('not-kept')
    say('ok')
    step = 'parent-started'
    for (const field of ['project-added', 'cli-started', 'chat-opened', 'first-input']) see(field, 'absent')
    await subject.parent()
    for (const field of ['cli-started', 'chat-opened', 'first-input']) see(field, 'absent', 'report-accepted') // The child's, until it says otherwise.
    // From here on each new result of the stand-ins is passed on; the first bad one ends the watch.
    const read = () => { for (const [name, reason] of results()) if (reason !== 'ok') { step = name; end(reason) } else { passed.add(name); console.log(`${name} ok`) } }
    for (step of ['parent-started', 'delegation-accepted', 'report-accepted', 'parent-woken']) { const wanted = step; await until(150, () => { read(); return passed.has(wanted) }) }
    await pause(10 * SECOND) // A further input of unknown origin would still spoil the result.
    read()
    step = 'driver-finished'; say('ok')
  } catch (error) {
    try { results() } catch {} // What the stand-ins saw may explain why a command of the product failed.
    say(error instanceof Ended ? error.message : 'script-fault')
  }
}

if (mode === 'hold') setTimeout(() => {}, 3_600_000)
else if (mode === 'peer') { await peer(...rest); process.exit() }
else if (mode === 'load') console.log(JSON.stringify({ missing: missing() }))
else if (mode === 'check' || mode === 'drive') { await { check, drive }[mode](); console.log('done'); process.exit() }
