// Runs in the container only. hold: keeps it open. check: what the products need, without them, and which usual DLLs of a desktop are missing. drive <product> <scene>: starts one product,
// gives the parent its one message, leads the stand-ins through one scene, and gathers the facts: what the stand-ins did and received, what the product recorded, and what Windows says of its process. It judges, leaves out and counts nothing: each observation becomes one row. Prints fixed words; what the products print goes nowhere.
import { execFile, spawn } from 'node:child_process'
import { createHash } from 'node:crypto'
import { randomUUID } from 'node:crypto'
import { copyFileSync, existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from 'node:fs'
import { connect, createServer } from 'node:net'
import { dirname } from 'node:path'
import { fileURLToPath } from 'node:url'
import { compare, table, there } from './details.mjs'
import { gather, known, Lines, nameOf, ORCA_SERVER, SCENES } from './scenes.mjs'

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
let exited = false, launched = 0, serving
async function until(seconds, test, every = 0.5) {
  for (const last = Date.now() + seconds * SECOND; Date.now() < last; await pause(every * SECOND)) {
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
const serve = (file, ...args) => { launched = Date.now(); return spawn(file, args, { env, cwd: WORK, stdio: 'ignore', windowsHide: true }).on('error', () => { exited = true }).on('exit', () => { exited = true }) }
// Process numbers are given again. So a process is known by its number, its program and its start together.
const shell = async (text) => (await run('powershell.exe', '-NoProfile', '-NonInteractive', '-Command', `$p = Get-Process -Id ${text}`)).split('|')
const START = '([DateTimeOffset]$p.StartTime).ToUnixTimeMilliseconds()'
const validPid = (pid) => Number.isInteger(pid) && pid > 0 && pid <= 0x7fffffff
const commandError = (error) => error instanceof Ended ? error.message === 'timeout' ? 'command-timeout' : 'command-exit' : 'command-start'
async function whose(pid) {
  if (!validPid(pid)) return { error: 'process-answer' }
  const query = `try { $p = Get-Process -Id ${pid} -ErrorAction Stop; '{0}|{1}' -f ${START}, $p.Path } catch { switch ([string]$_.CategoryInfo.Category) { 'ObjectNotFound' { 'process-missing' } 'PermissionDenied' { 'process-denied' } default { 'lookup-error' } } }`
  try {
    const [time, path] = (await run('powershell.exe', '-NoProfile', '-NonInteractive', '-Command', query)).split('|')
    if (['process-missing', 'process-denied', 'lookup-error'].includes(time)) return { error: time }
    if (!path || !Number.isSafeInteger(Number(time)) || Number(time) <= 0) return { error: 'process-answer' }
    return { pid, path, time: Number(time) }
  } catch (error) {
    return { error: commandError(error) }
  }
}
/** Ends this process and no other: with its handle held, the number cannot go to another one. Gives the time of its end, as Windows recorded it: what it did after it was told to end was still its own doing. */
async function kill({ pid, path, time }) {
  const [ended] = await shell(`${pid} -ErrorAction SilentlyContinue; if ($p) { $null = $p.Handle; if (${START} -eq ${time} -and $p.Path -eq '${path}') { $p.Kill(); if ($p.WaitForExit(30000)) { ([DateTimeOffset]$p.ExitTime).ToUnixTimeMilliseconds() } } }`)
  return see('server-same', ended ? 'match' : 'differs') === 'match' ? Number(ended) : end('other-process')
}

/** Each place where the form is in the text, with what follows it until the next one. */
const cut = (text, form) => { const all = [...text.matchAll(form)]; return all.map((one, i) => [one, text.slice(one.index + one[0].length, all[i + 1]?.index)]) }

const t3 = {
  exe: `${IN}\\product\\t3-0.1.18-win32-x64\\t3.exe`,
  async start(again) {
    this.token = undefined
    if (again) return serve(this.exe, 'serve', '--host', '127.0.0.1', '--port', '3119') // The same profile, as the product left it.
    Object.assign(env, { T3CODE_HOME: data })
    mkdirSync(`${data}\\userdata`)
    const config = { source: 'local', commandPath: process.execPath, commandArgs: standIn, customModels: ['stand-in'] }
    writeFileSync(`${data}\\userdata\\settings.json`, JSON.stringify({ enableProviderUpdateChecks: false, continueThreadsAfterServerUpdate: true, providerInstances: { 'stand-in': { driver: 'acpRegistry', displayName: 'stand-in', enabled: true, config } } }))
    serve(this.exe, 'serve', '--host', '127.0.0.1', '--port', '3119')
  },
  alive: async () => see('health', compare((await fetch('http://127.0.0.1:3119/.well-known/t3/environment')).ok, true)) === 'match',
  /** One question to the server, as its own client asks. */
  async ask(tag, payload) {
    const token = this.token ??= await run(this.exe, 'auth', 'session', 'issue', '--token-only')
    see('token', there(token))
    const { ticket } = await (await fetch('http://127.0.0.1:3119/api/auth/websocket-ticket', { method: 'POST', headers: { authorization: `Bearer ${token}` } })).json()
    see('ticket', there(ticket))
    const socket = new WebSocket(`ws://127.0.0.1:3119/ws?orchestrationProtocol=2&wsTicket=${encodeURIComponent(ticket)}`)
    return new Promise((resolve, reject) => {
      setTimeout(() => reject(new Ended('timeout')), 20 * SECOND)
      socket.onerror = reject
      socket.onopen = () => socket.send(JSON.stringify({ _tag: 'Request', id: '1', tag, payload, headers: [] }))
      socket.onmessage = ({ data: text }) => { try { for (const one of [JSON.parse(text)].flat()) if (one._tag === 'Exit' && one.requestId === '1') one.exit._tag === 'Success' ? resolve(one.exit.value) : end('command-failed') } catch (error) { reject(error instanceof Ended ? error : new Ended('unknown-answer')) } }
    }).finally(() => socket.close())
  },
  async registered() {
    const value = await this.ask('server.getSettings', {})
    see('instances', table(value?.providerInstances))
    if (!value?.providerInstances) end('unknown-answer')
    const one = value.providerInstances['stand-in']
    see('instance', table(one))
    return [
      see('resume-setting', compare(value.continueThreadsAfterServerUpdate, true)),
      see('driver', compare(one?.driver, 'acpRegistry')), see('enabled', compare(one?.enabled, true)), see('source', compare(one?.config?.source, 'local')),
      see('command-path', compare(one?.config?.commandPath, process.execPath)), see('command-args', compare(one?.config?.commandArgs, standIn)), see('custom-models', compare(one?.config?.customModels, ['stand-in']))
    ].every((word) => word === 'match')
  },
  async parent() {
    await run(this.exe, 'project', 'add', repo)
    see('project-added', 'present')
    const { threadId } = answer(await run(this.exe, 'thread', 'start', repo, 'STAGE-B-PARENT', '--title', 'parent', '--provider', 'stand-in', '--model', 'stand-in', '--json'))
    if (see('thread-id', there(threadId)) !== 'present') end('unknown-answer')
    writeFileSync(`${WORK}\\parent-thread`, threadId)
  },
  file: `${data}\\userdata\\server-runtime.json`,
  self() { const { pid, startedAt } = JSON.parse(readFileSync(this.file, 'utf8')); return { pid, id: startedAt, since: Date.parse(startedAt) } },
  answers: () => t3.alive(), // It tells no number of its own process.
  kind: (path) => path === t3.exe.toLowerCase() ? 'ok' : 'unknown-answer', // It has only one.
  /** Each block of a text that is about one child, in T3 Code's own form. A task that it no longer knows has no thread and no status there. */
  blocks: (text) => cut(text, /^Delegated task (?:(?:"[^"\n]*" )?\[(\w+)\](?: in child thread (\S+))? \(…(.{4})\)|(\S+) reached a terminal state)(?=:$|\. Use task_status with taskId \S+ to read the result\.$)/gm).map(([[head, status, thread, tail, task], body]) => ({
    child: [thread, tail ?? task], form: head, text: head + body, status: body.includes('Child task completed without an assistant result.') ? 'no-report' : ['completed', 'failed', 'cancelled', 'interrupted'].includes(status) ? status : 'other-notice'
  })),
  /** Child messages. The bounded snapshot and older pages cover the visible conversation. */
  async history(threadId) {
    const get = async (path) => { const reply = await fetch(`http://127.0.0.1:3119/api/orchestration/threads/${encodeURIComponent(threadId)}/${path}`, { headers: { authorization: `Bearer ${this.token}`, 'x-t3-orchestration-protocol': '2' } }); return reply.ok ? reply.json() : end('command-failed') }
    const first = await get('bounded'), all = new Map(first.projection.messages.map((one) => [one.id, one]))
    let { hasMoreHistory: more, historyCursor: cursor } = first, sound = first.historyGapCursor === undefined
    for (let i = 0; more === true && cursor && i < 100; i++) {
      const page = await get(`history?cursor=${encodeURIComponent(cursor)}`), older = (page.items ?? []).map(({ item }) => item).filter(({ messageId }) => messageId), newer = [...all]
      all.clear()
      for (const [id, one] of [...older.map(({ messageId: id, type, runId, text }) => [id, { id, role: type === 'assistant_message' ? 'assistant' : 'user', runId, text }]), ...newer]) all.set(id, one)
      sound &&= Array.isArray(page.items) && older.every(({ text, textOmitted }) => typeof text === 'string' && !textOmitted)
      ;({ hasMoreHistory: more, nextCursor: cursor } = page)
    }
    return { messages: [...all.values()], full: sound && more === false && cursor === null }
  },
  /** The full parent snapshot also has the original completion messages of settled runs. */
  async parentRecord(threadId) {
    const url = `http://127.0.0.1:3119/api/orchestration/threads/${encodeURIComponent(threadId)}`
    const reply = await fetch(url, {
      headers: { authorization: `Bearer ${this.token}`, 'x-t3-orchestration-protocol': '2' },
      redirect: 'error', signal: AbortSignal.timeout(20 * SECOND)
    })
    if (!reply.ok || !reply.body) end('command-failed')
    const chunks = []
    let size = 0
    for await (const chunk of reply.body) {
      size += chunk.byteLength
      if (size > 2 * 1024 * 1024) end('unknown-answer')
      chunks.push(chunk)
    }
    const { projection } = answer(Buffer.concat(chunks).toString('utf8'))
    const { messages, runs, subagents } = projection ?? {}
    if (![messages, runs, subagents].every(Array.isArray)) end('unknown-answer')
    if (!messages.every((one) => typeof one?.id === 'string' && typeof one.text === 'string')) end('unknown-answer')
    return { messages, runs, subagents }
  },
  /** All that T3 Code's own record says: the parent's messages and runs, each task, and the runs and messages in each child's thread. */
  async look(mine) {
    const get = (threadId, ...fields) => this.ask('orchestration.getThreadProjection', { threadId, fields }), parent = readFileSync(`${WORK}\\parent-thread`, 'utf8')
    const { messages, runs, subagents } = await this.parentRecord(parent)
    let full = messages.every(({ runId }) => runId === null || runs.some(({ id }) => id === runId))
    const run = (child) => (one) => ({ of: 'run', child, run: number('run', one.id), order: one.ordinal, state: known(one.status), startedAt: ms(one.startedAt), completedAt: ms(one.completedAt), continues: !!one.restartContinuationOfRunId }), rows = runs.map(run(null))
    for (const { taskId, childThreadId } of [...subagents.map(({ id, childThreadId }) => ({ taskId: id, childThreadId })), ...mine.filter((one) => !subagents.some(({ id }) => id === one.taskId))]) {
      const task = subagents.find(({ id }) => id === taskId), child = childOf(childThreadId, taskId)
      rows.push({ of: 'task', child, own: task?.origin === 'app_owned', state: known(task?.status), activity: null, delivery: known(task?.completionDelivery?.state), reports: reportsIn(task?.result) })
      if (!childThreadId) continue
      const said = await this.history(childThreadId), own = await get(childThreadId, 'runs')
      full &&= said.full
      rows.push(...own.runs.map(run(child)), ...said.messages.map(({ role, ...more }, n) => ({ of: 'said', child, said: n + 1, who: known(role), at: null, reports: reportsIn(JSON.stringify(more)) })))
    }
    for (const { id, runId, text, delegatedCompletion } of messages) {
      const parts = this.blocks(text).map((one) => ({ ...one, child: childOf(...one.child) })), at = ms(runs.find((one) => one.id === runId)?.startedAt), about = delegatedCompletion?.taskIds?.length ? delegatedCompletion.taskIds.map((taskId) => childOf(undefined, taskId)) : [null]
      // The start of its run is not its delivery: T3 Code also adds a message to a run that goes on, and keeps no time of the delivery itself.
      for (const child of about) { const one = parts.find((part) => child !== null && part.child === child) ?? { text, form: null, status: null }; rows.push({ of: 'mail', child, mail: number('mail', id), ...marks(one), status: one.status, read: null, rejected: false, toChild: false, runStartedAt: at, deliveredAt: null }) }
    }
    return [...rows, { of: 'look', deep: true, full }]
  }
}
const SUBJECTS = { 'Worker stopped without reporting': 'finished', 'Worker turn interrupted without reporting': 'interrupted', 'Worker stopped on an error without reporting': 'errored', 'Worker exited without reporting': 'exited', 'Worker lost without reporting': 'lost', 'Worker has made no progress': 'waiting', 'Worker tool has gone quiet': 'tool-quiet' }
const json = (text) => { try { return JSON.parse(text) ?? {} } catch { return {} } }
/** Of a chat, Orca gives the newest messages, 50 at most, and says limited also when it only shortened a text, as it does with each worker's long order. So that word alone tells nothing: with fewer than 50 and no other reason than these, no message is missing. */
const CHAT = 50, SHORTENED = ['Dispatch capability tokens were redacted from transcript output.', 'Oversized transcript text was clipped.', 'Oversized transcript metadata was clipped.', 'Oversized tool input was clipped.', 'Deep tool input was clipped.']
const NODE = '86fc4785327db5f5c7558dc6156c543b433c313e813a222e088086222ab4afa6' // The Node of orcad: node-runtime-pin.ts.
const orca = {
  exe: `${IN}\\product\\resources\\bin\\orca.exe`,
  async start(again) {
    if (again) return serve(this.exe, 'serve', '--bind', '127.0.0.1', '--port', '6768', '--no-pairing', '--json')
    Object.assign(env, { ORCA_USER_DATA_PATH: data, ORCA_DISABLE_GPU: '1', ...ORCA_SERVER === 'electron' && { ORCA_SERVE_RUNTIME: 'electron' } })
    if (ORCA_SERVER === 'orcad') { // Where Orca looks before it downloads: pinned-runtime-materializer.ts. Orca compares the hash itself.
      mkdirSync(`${data}\\orcad-artifacts\\node\\${NODE}`, { recursive: true })
      copyFileSync(`${IN}\\orcad-node.exe`, `${data}\\orcad-artifacts\\node\\${NODE}\\node.exe`)
    }
    // Orca asks for the version within about a second, so the wrapper answers it, as in Orca's own test tool.
    writeFileSync(`${WORK}\\aug.cmd`, `@echo off\r\nif "%~1"=="--version" (echo 1.2.0& exit /b 0)\r\n"${process.execPath}" ${standIn.map((one) => `"${one}"`).join(' ')}\r\n`)
    writeFileSync(`${data}\\orca-data.json`, JSON.stringify({
      // As in each profile that Orca makes itself. Without it, Orca takes this for a profile from before its Chat UI and empties nativeChatProviders at the first start.
      chatUiLaunchTipAudience: { version: 1, membership: 'excluded', basis: 'new-profile' },
      settings: {
        automaticUpdateMode: 'off', automaticUpdates: false, nativeChatResumeWorkOnRestart: true, nativeChatProviders: { aug: true }, agentCmdOverrides: { aug: `"${WORK}\\aug.cmd"` },
        telemetry: { optedIn: false, installId: '00000000-0000-4000-8000-000000000000', existedBeforeTelemetryRelease: false }
      },
      onboarding: { flowVersion: 4, closedAt: 1, outcome: 'completed', lastCompletedStep: 5 }
    }))
    serve(this.exe, 'serve', '--bind', '127.0.0.1', '--port', '6768', '--no-pairing', '--json')
  },
  alive: async () => see('reachable', compare((await orca.cli('status')).runtime?.reachable, true)) === 'match',
  cli: async (...args) => { const { ok, result } = answer(await run(orca.exe, ...args, '--json')); see('answer-ok', compare(ok, true)); see('answer-result', there(result)); return ok === true && result ? result : end('unknown-answer') },
  async registered() { // No CLI command shows these, so this asks as the CLI does, over the same local pipe.
    let file; try { file = JSON.parse(readFileSync(`${data}\\orca-runtime.json`, 'utf8')) } catch ({ code }) { see('runtime-file', code === 'ENOENT' ? 'absent' : 'other-type'); end('unknown-answer') }
    see('runtime-file', file?.transports ? 'present' : 'other-type')
    const { authToken, transports } = file ?? {}
    const pipe = Array.isArray(transports) ? transports.find((one) => one?.kind === 'named-pipe') : undefined
    if (see('named-pipe', there(pipe?.endpoint)) !== 'present' || typeof pipe.endpoint !== 'string') end('unknown-answer')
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
    return [see('resume-setting', compare(settings.nativeChatResumeWorkOnRestart, true)), see('chat-aug', compare(chat?.nativeChatProviders?.aug, true)), see('command-aug', compare(commands?.aug, `"${WORK}\\aug.cmd"`))].every((word) => word === 'match')
  },
  async parent() {
    await this.cli('repo', 'add', '--path', repo, '--kind', 'folder')
    see('project-added', 'present')
    const { outcome } = await this.cli('agent', 'launch', '--agent', 'aug', '--surface', 'chat', '--worktree', `path:${repo}`, '--prompt', 'STAGE-B-PARENT')
    if (see('outcome-kind', compare(outcome?.kind, 'structured')) !== 'match') end(outcome?.kind === 'terminal' ? 'terminal' : 'unknown-answer')
  },
  file: `${data}\\orca-runtime.json`,
  self() { const { pid, runtimeId, startedAt } = JSON.parse(readFileSync(this.file, 'utf8')); return { pid, id: runtimeId, since: startedAt } }, // Orca makes a new runtimeId in each server process: runtime-metadata-publication.ts.
  async answers({ pid, id }) { const { app, runtime } = await this.cli('status'); return runtime?.reachable === true && app?.pid === pid && runtime.runtimeId === id },
  /** Which program really serves: Orca goes back to Electron without an error when it cannot have orcad's Node. */
  kind(path) {
    const is = (wanted) => path === wanted.toLowerCase()
    const found = is(`${IN}\\product\\Orca.exe`) ? 'electron' : is(`${data}\\orcad-artifacts\\win32-x64\\runtimes\\node-${NODE}\\node.exe`) ? 'orcad' : undefined
    see('server-image', found === ORCA_SERVER ? 'match' : found ? 'differs' : 'other-type')
    return found === ORCA_SERVER ? 'ok' : found ? 'other-server' : 'unknown-answer'
  },
  /** Each mail in a text, in Orca's own form. */
  blocks: (text) => cut(text, /^──── From: [^\n]* \((\w+)\) ────\nSubject: ([^\n]*)$/gm).map(([[, type, subject], body]) => { const sent = json(/^\[Payload: (\{[^\n]*\})\]$/m.exec(body)?.[1]); return { child: [sent.dispatchId, sent.taskId], ...orca.form(type, subject, sent), text: body } }),
  form: (type, subject, { _orcaLifecycleRejection: refusal }) => ({ form: [type, subject, refusal?.code].join('|'), status: type === 'worker_done' ? refusal ? 'rejected' : 'completed' : SUBJECTS[subject] ?? 'other-notice' }),
  /** All that Orca's own record says: each mail, each worker, and, when deep, each message in the workers' chats. That a mail was read is when the chat took it; Orca keeps no time of that, and its delivery time is already set when the mail only waits. */
  async look(mine, deep) {
    const ask = (...args) => this.cli('orchestration', ...args), { runId } = mine[0], LIMIT = 5000
    const workers = []
    let page, full = true
    for (let i = 0; i < 100 && (!i || (page?.hasMore === true && page.nextCursor)); i++) { const part = await ask('worker-list', '--run', runId, ...i ? ['--cursor', page.nextCursor] : [], '--full'); workers.push(...part.workers); page = part.page }
    const { messages } = await ask('inbox', '--run', runId, '--limit', String(LIMIT), '--full'), rows = []
    for (const { dispatchId, taskId } of [...workers, ...mine.filter((one) => !workers.some(({ dispatchId }) => dispatchId === one.dispatchId))]) {
      const child = childOf(dispatchId, taskId), { worker, projection } = await ask('worker-show', '--dispatch', dispatchId, '--full')
      rows.push({ of: 'task', child, own: workers.some((one) => one.dispatchId === dispatchId), state: known(worker?.state), activity: known(projection?.stage?.activity), delivery: null, reports: [] })
      if (!deep) continue
      const { transcript: { messages: said, limited }, warnings } = await ask('worker-read', '--dispatch', dispatchId, '--source', 'transcript', '--limit', String(CHAT), '--full')
      full &&= limited === false || (limited === true && said.length < CHAT && Array.isArray(warnings) && warnings.every((one) => SHORTENED.includes(one)))
      rows.push(...said.map(({ role, timestamp }, n) => ({ of: 'said', child, said: n + 1, who: known(role), at: ms(timestamp), reports: [] })))
    }
    for (const { id, type, subject, body, payload, read, to_handle: to } of messages) {
      const sent = json(payload), one = this.form(type, subject, sent)
      rows.push({ of: 'mail', child: childOf(sent.dispatchId, sent.taskId), mail: number('mail', id), ...marks({ ...one, text: body }), status: one.status, read: read === 1, rejected: one.status === 'rejected' || !!sent._orcaLifecycleRejection, toChild: `${to}`.startsWith('dispatch:'), runStartedAt: null, deliveredAt: null })
    }
    return [...rows, { of: 'look', deep, full: full && page?.hasMore === false && messages.length < LIMIT }]
  }
}
const subject = { t3, orca }[rest[0]], name = rest[1], scene = SCENES[name]
/** Which server answers now: what the product's own file says, its process, and that this process began after our start and before it wrote the file. kind is unknown-answer when any of it cannot be read or does not agree. */
async function server(previous) {
  const unknown = { kind: 'unknown-answer' }
  const checked = (command, pid, status) => {
    if (previous) put({ of: 'server-check', command, target: validPid(pid) ? number('server-process', pid) : null, previous: number('server-process', previous.pid), status })
  }
  let one
  try { one = subject.self() } catch {
    const present = existsSync(subject.file)
    see('runtime-file', present ? 'other-type' : 'absent')
    checked('runtime-info', null, present ? 'runtime-unreadable' : 'runtime-missing')
    return unknown
  }
  if ([see('server-pid', validPid(one.pid) ? 'present' : 'other-type'), see('server-id', there(one.id))].some((word) => word !== 'present')) {
    checked('runtime-info', one.pid, 'process-answer')
    return unknown
  }
  if (previous && one.pid === previous.pid && one.id === previous.id) {
    checked('runtime-info', one.pid, 'stale-process')
    return unknown
  }
  const found = await whose(one.pid)
  if (see('server-process', there(found.path)) !== 'present') {
    checked('get-process', one.pid, found.error)
    return unknown
  }
  checked('get-process', one.pid, 'process-found')
  const kind = subject.kind(found.path.toLowerCase())
  const time = see('server-time', compare(found.time >= launched - 1000 && found.time <= one.since, true))
  let answer
  try { answer = see('server-answer', compare(await subject.answers(one), true)) } catch (error) {
    if (!previous) throw error
    checked(subject === orca ? 'orca-status' : 't3-health', one.pid, subject === orca ? commandError(error) : 'probe-error')
    return unknown
  }
  if (time !== 'match' || answer !== 'match') {
    checked('runtime-info', one.pid, time !== 'match' ? 'server-time-mismatch' : 'server-answer-mismatch')
    return unknown
  }
  checked('runtime-info', one.pid, kind === 'ok' ? 'server-verified' : 'server-image-mismatch')
  return { ...found, id: one.id, kind }
}
/** The server of this start. The product writes its file about when it begins to answer, so a missing one may still come. */
async function served(previous) {
  for (let i = 0; i < 10 && (serving = await server(previous)).kind === 'unknown-answer'; i++) await pause(SECOND)
  if (serving.kind !== 'ok') end(serving.kind)
}
/** Is it still the server of this start? If not: another one answers, the first one is gone, or this cannot be told. */
async function same() {
  try {
    const now = await server()
    if (now.kind !== 'unknown-answer') return ['pid', 'path', 'time', 'id'].every((part) => see(`same-${part}`, compare(now[part], serving[part])) === 'match') ? 'same' : 'replaced'
    const first = await whose(serving.pid)
    if (first.error) return first.error === 'process-missing' ? 'exited' : 'unmatched'
    return first.time === serving.time && first.path === serving.path ? 'unmatched' : 'exited'
  } catch { return 'unmatched' }
}

const FILES = ['log', 'delegations', 'reports', 'processes'], files = new Map(), sizes = new Map()
let unread = false, unseen = false, sealed = false
/** What a stand-in wrote could not be read: then the rows are not all there. */
const lacking = () => { if (!unread) { unread = true; put({ of: 'files', full: false }) } }
/** The lines of a file of the stand-ins. Only one that none of them has made yet is empty. What cannot be read is tried again for half a second. last: an end without a new line counts as not read, too. */
function lines(file, last) {
  if (sealed) return files.get(file) ?? []
  for (let left = 10; ; left--) {
    try {
      const bytes = readFileSync(`${WORK}\\${file}`)
      const all = bytes.toString('utf8').split('\n'), rest = all.pop()
      files.set(file, all)
      if (last) sizes.set(file, bytes.length)
      if (!last || !rest) return all
    } catch ({ code }) {
      if (code === 'ENOENT' && file !== 'log' && !files.has(file)) {
        if (last) sizes.set(file, null)
        return []
      }
    }
    if (!left) { lacking(); return files.get(file) ?? [] }
    Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 50)
  }
}
/** Give the stand-ins time to finish their writes, then check the saved contents against the later file sizes. */
async function seal() {
  if (sealed) return
  await pause(3 * SECOND)
  for (const file of FILES) lines(file, true)
  sealed = true
  await pause(SECOND)
  for (const file of FILES) {
    try {
      const size = statSync(`${WORK}\\${file}`, { throwIfNoEntry: false })?.size ?? null
      if (size !== sizes.get(file)) lacking()
    } catch { lacking() }
  }
}
const parsed = (file) => lines(file).flatMap((line) => { try { return [JSON.parse(line)] } catch { lacking(); return [] } })
const running = (pid) => { try { return process.kill(pid, 0) } catch ({ code }) { return code !== 'ESRCH' } } // Signal 0 only asks.
const gone = new Set(), doings = [], origin = Date.now()
/** What this script itself did, chose or asked Windows. Who recorded each value, and when, is in README.md. */
const facts = { product: rest[0], scene: name, start: null, watch: null, settled: null, allowed: null, open: false, same: null, replayed: null, parentSurvived: null, childSurvived: null, restarted: false, server: { before: null, end: null, exit: null, next: null } }
const ms = (time) => { const at = typeof time === 'string' ? Date.parse(time) : time; return Number.isFinite(at) ? Math.round((at - origin) * 1000 / SECOND) : null } // No time is null, and no other time takes its place.

// ---- Rows. What is private gets a number, the same one for the same thing, and only that is told.
const rows = [], named = new Map(), output = new Lines(), numbers = {}
let taken = 0, told = 0, inputs = 0, latest = null
const number = (kind, value) => { const all = numbers[kind] ??= new Map(); if (!all.has(value)) all.set(value, all.size + 1); return all.get(value) }
/** One new observation, or a later one of something that the record keeps. That one is told when it is new or differs. */
const put = (row, kept) => { const key = kept && nameOf(row), text = kept && JSON.stringify(row); if (kept && named.get(key) === text) return; if (kept) named.set(key, text); rows.push(row) }
const children = []
/** The number of a child by its thread or dispatch, and its task, of which a notice may have the end only. One that we never heard of gets a new number too. */
function childOf(place, task, about) {
  place ??= undefined; task ??= undefined // Nothing is not a name.
  if (place === undefined && task === undefined) return null
  const ends = (a, b) => a.endsWith(b) || b.endsWith(a), agree = (one) => (place === undefined || one.place === undefined || one.place === place) && (task === undefined || one.task === undefined || ends(one.task, task)) && ((place !== undefined && one.place !== undefined) || (task !== undefined && one.task !== undefined))
  let one = children.find(agree)
  if (!one) children.push(one = { child: children.length + 1, about: 'unmatched' })
  one.place ??= place
  if (task?.length > (one.task?.length ?? 0)) one.task = task
  if (about) one.about = about
  put({ of: 'child', child: one.child, about: one.about }, true)
  return one.child
}
let made = []
/** What was delegated and what the children made, from the stand-ins' files. */
function learn() {
  for (const { which, taskId, childThreadId, dispatchId } of parsed('delegations')) childOf(childThreadId ?? dispatchId, taskId, which)
  const before = made.length
  made = parsed('reports')
  for (const [n, { which, message }] of made.entries()) if (n >= before) put({ of: 'report', report: n + 1, about: which, what: message ? 'message' : 'result' })
}
/** Which of the children's random texts are in it. */
const reportsIn = (text) => made.flatMap((one, n) => [one.nonce, one.message].some((own) => own && `${text}`.includes(own)) ? [n + 1] : [])
const pieces = new Map(), passages = new Map()
/** The form and the text of a row of the record as numbers. Which inputs hold that text, word for word, are rows of their own, for every pair of the same form. */
function marks({ form, text }) {
  const key = form === null ? null : number('form', form), passage = number('passage', `${key} ${text.trim()}`), all = passages.get(key) ?? passages.set(key, new Map()).get(key)
  if (!all.has(passage)) { all.set(passage, text.trim()); for (const one of pieces.get(key) ?? []) holds(one, passage, text.trim()) }
  return { form: key, passage, reports: reportsIn(text) }
}
const holds = ({ input, part, text }, passage, own) => { if (text.includes(own)) put({ of: 'holds', input, part, passage }) }
const CONTINUE = ['Continue where you left off.', 'Orca restarted, so your previous reply was cut off']
// Exact bodies from Orca 5295be1d's restartContinuationMessage, including the question variant.
const ORCA_RESTART_PROMPTS = new Map([
  ['cde8532346c35f9b47954e79e720550ed8b769fd4a4ee8419576616fc1014462', 'orca-restart-reply'],
  ['902a8e722dd5796ac55b05f1ebc064f7bd560efac6cc51e8d55710d131f638b1', 'orca-restart-work'],
  ['a931adcc44b55ae32b707778459428663a55f64eb3ee40c6fbe0a39a42ee438a', 'orca-restart-question']
])
function orcaRestartOrigin(who, at, text) {
  if (subject !== orca || name !== '13' || who !== 'parent') return undefined
  const restored = ms(when('parent', 'restored'))
  if (facts.server.exit === null || restored === null || at === null || restored < facts.server.exit || at < restored) return undefined
  const digest = createHash('sha256').update(text.replaceAll('\r\n', '\n').trim()).digest('hex')
  return ORCA_RESTART_PROMPTS.get(digest)
}
/** One input as rows with the same number: one for each thing that it says, or a single one when it says nothing that is known. */
function received({ time, who, text }) {
  const at = ms(time), input = ++inputs, blocks = subject.blocks(text), inBlocks = blocks.flatMap((one) => reportsIn(one.text))
  const found = blocks.map((one) => ({ what: 'notice', ...one, child: childOf(...one.child) }))
  made.forEach(({ message }, n) => { if (message && text.includes(message) && !inBlocks.includes(n + 1)) found.push({ what: 'notice', child: null, status: 'message', form: null, text }) })
  const origin = orcaRestartOrigin(who, at, text)
  const continues = subject === orca && name === '13' ? origin !== undefined : CONTINUE.some((one) => text.includes(one))
  if (continues) found.push({ what: 'continue', origin })
  if (!found.length) found.push({ what: who === 'parent' ? 'unidentified' : 'input' })
  found.forEach(({ what, child = null, status = null, form = null, text: own = '', origin }, n) => {
    const one = { input, part: n + 1, text: own }, key = form === null ? null : number('form', form)
    put({ of: 'input', input, part: n + 1, at, who, what, child, status, form: key, reports: reportsIn(own), ...(origin ? { origin } : {}) })
    if (what !== 'notice') return
    pieces.set(key, [...pieces.get(key) ?? [], one])
    for (const [passage, text] of passages.get(key) ?? []) holds(one, passage, text)
  })
}
/** Tells every new row at once, so that they are not lost when this program is ended. */
function tell(last) {
  put({ of: 'driver', ...facts }, true)
  const fresh = rows.slice(told)
  told = rows.length
  for (const line of output.of(fresh, last)) console.log(line)
}
const go = (file) => writeFileSync(`${WORK}\\${file}`, '')
/** When a stand-in did this, by its own word. */
const when = (who, ...whats) => doings.find((one) => one.who === who && whats.includes(one.what))?.time
const heard = (who, ...whats) => doings.some((one) => one.who === who && whats.includes(one.what))
const waits = (seconds, ...all) => until(seconds, () => { read(); return heard(...all) })
const did = (who, what, time) => { doings.push({ who, what, time }); put({ of: 'event', at: ms(time), who, what }) }

/** Takes what the stand-ins wrote since the last time. The first bad step ends the scene. */
function read() {
  const fresh = lines('log').slice(taken) // First, because what it speaks of is in the other files by then.
  learn()
  taken += fresh.length
  let bad
  for (const line of fresh) {
    const [what, a, b, c] = line.split(' ')
    if (what === 'input') { try { received(JSON.parse(line.slice(6))) } catch { lacking() } }
    else if (what === 'seen') see(b, c, a)
    else if (what === 'fact') facts[a] = b === 'true'
    else if (what === 'event') did(b, c, Number(a))
    else if (a === 'ok') { if (!passed.has(what)) { passed.add(what); console.log(`${what} ok`) } } else bad ??= [what, a]
  }
  // That a process is no longer there is seen here, some time after its end. When it ended is not known.
  for (const { role, pid } of parsed('processes')) if (!gone.has(pid) && !running(pid)) { gone.add(pid); did(role, 'gone') }
  tell()
  if (bad) { step = bad[0]; end(bad[1]) }
}
/** The product's record: every row of it that is new or differs, and those that are no longer there. What of it is missing is told only when the scene stops. An answer that does not come now may come later. */
async function look(deep = false) {
  learn()
  const found = await subject.look(parsed('delegations'), deep).catch((error) => { unseen = true; see('record-answer', 'absent'); throw new Error('look', { cause: error }) }), now = new Set(found.map(nameOf))
  for (const [key, text] of named) { const { of, child, run, said, mail } = JSON.parse(text); if ((['task', 'run', 'mail'].includes(of) || (of === 'said' && found.at(-1).deep)) && !now.has(key)) { named.delete(key); rows.push({ of, child, run, said, mail, gone: true }) } }
  for (const row of found) put(row, true)
  unseen = false
  latest = gather(rows).first
  see('record-answer', 'present'); see('record-first', there(latest))
  for (const field of ['open', 'ended', 'cancelled', 'saved', 'given']) see(`record-${field}`, latest?.[field] ? 'present' : 'absent')
  tell()
  return latest ?? {}
}
/** Marks the record as it is now: the scene is judged by it too. */
const keep = () => { put({ of: 'then' }); tell() }
/** Waits until the record shows it, or, for a scene that the product may cut short, until the child was stopped or is gone. */
const shows = (seconds, test, { deep, cut, every = 2 } = {}) => until(seconds, async () => { read(); const first = await look(deep); return (cut && (first.cancelled || heard('first', 'gone'))) || test(first) }, every)

/** From when the scene counts. Kept at once, because the scene may stop before its own end. */
const begin = (time) => { facts.start = ms(time); return time }
/** What the scene does. Gives the time from which it only watches. That one and the start are those of the stand-in's own act, of the product's record, or of Windows. */
const acts = {
  async '11a'() { go('go'); await waits(30, 'first', 'ends'); await shows(60, ({ ended }) => ended); return begin(when('first', 'ends')) },
  async '11b'() { go('go'); await waits(30, 'first', 'gone'); return begin(when('first', 'exits')) },
  async '11c'() { await shows(30, ({ startedAt, said }) => startedAt !== null && said > 0, { deep: true }); keep(); facts.start = latest.startedAt; return origin + latest.startedAt * SECOND / 1000 },
  async '12a'() {
    await waits(30, 'parent', 'resends')
    begin(when('parent', 'resends'))
    await waits(60, 'parent', 'answered')
    go('go')
    await waits(60, 'first', 'reports') // Its line may come after the product's.
    await shows(60, ({ saved }) => saved)
    return when('first', 'reports')
  },
  async '12b'() {
    go('cancel')
    await waits(30, 'parent', 'cancels')
    begin(when('parent', 'cancels'))
    await shows(60, ({ cancelled }) => cancelled && heard('parent', 'cancel-taken'), { every: 1 })
    keep()
    facts.allowed = ms(Date.now()) // This script's own act, after it read the stop in the record. Orca keeps no time of it.
    await pause(50) // The clocks of two processes may differ by some milliseconds.
    go('confirmed')
    await until(90, () => { read(); return existsSync(`${WORK}\\late-done`) || heard('first', 'gone') })
    go('second-go')
    await until(150, () => { read(); return gather(rows).notices.some(({ about, kind }) => about === 'second' && kind === 'result') })
    return when('parent', 'asks-second')
  },
  async '13'() {
    go('go')
    await waits(60, 'first', 'reports')
    await shows(60, ({ saved }) => saved, { every: 1, deep: true })
    const first = await look(true)
    keep()
    read()
    if (!first.saved || first.given || gather(rows).notices.length) end('wrong-order')
    facts.server.before = await same()
    if (facts.server.before !== 'same') end('other-process') // It changed without us.
    const previous = serving
    facts.server.exit = ms(begin(await kill(previous))) // Only the server itself. Its children are left to themselves.
    await pause(5 * SECOND)
    exited = false // From here on, this is about the next server.
    go('roll')
    for (const [who, role] of [['parent', 'parent'], ['child', 'first']]) { // An answer, or the end of the process. Neither says nothing.
      await waits(10, role, 'alive', 'gone').catch(() => {})
      if (heard(role, 'alive', 'gone')) facts[`${who}Survived`] = heard(role, 'alive')
    }
    await subject.start(true)
    await until(300, () => subject.alive())
    await served(previous)
    facts.server.next = ms(serving.time)
    if (!await subject.registered()) end('not-kept')
    facts.restarted = true
    go('release')
    return Date.now() // This script's own act: until now it kept the parent busy.
  },
  async '14'() {
    go('parent-go')
    await waits(30, 'parent', 'gone')
    begin(when('parent', 'exits'))
    go('go')
    await shows(60, ({ saved }) => saved, { cut: true })
    return when('parent', 'exits')
  }
}

async function drive() {
  const say = (reason) => {
    if (reason === 'ok') passed.add(step)
    else for (const [key, word] of seen) { const [at] = key.split(' '); if (at === step || !passed.has(at)) console.log(`detail ${key} ${word}`) }
    console.log(`${step} ${reason}`)
  }
  process.on('uncaughtException', () => { tell(true); say('script-fault'); console.log('done'); process.exit() })
  try {
    mkdirSync(WORK)
    for (const folder of [data, repo, home, env.APPDATA, env.LOCALAPPDATA, env.TEMP]) mkdirSync(folder)
    writeFileSync(`${WORK}\\log`, ''); writeFileSync(`${WORK}\\scene`, name)
    await subject.start()
    await until(300, () => subject.alive()) // The first start of orcad copies and checks its files.
    say('ok')
    step = 'server-kind'
    await served()
    say('ok')
    step = 'registered'
    if (!await subject.registered()) end('not-kept')
    say('ok')
    step = 'parent-started'
    for (const field of ['project-added', 'cli-started', 'chat-opened', 'first-input']) see(field, 'absent')
    await subject.parent()
    for (const field of ['cli-started', 'chat-opened', 'first-input']) see(field, 'absent', 'scene') // The child's, until it says otherwise.
    for (step of ['parent-started', 'delegation-accepted']) { const wanted = step; await until(150, () => { read(); return passed.has(wanted) }) }
    step = 'scene'
    await shows(60, ({ open }) => open && heard('first', 'started'), { every: 1 })
    facts.open = true
    const watch = await acts[name](), last = watch + scene.watch * SECOND
    facts.watch = ms(watch)
    while (Date.now() <= last) { await pause(SECOND); read() } // That the server ended meanwhile, the last reading tells.
    if (name === '11c') { go('roll'); await waits(10, 'first', 'alive', 'gone').catch((error) => { if (error.message !== 'timeout') throw error }) }
    await shows(60, () => true, { deep: ['11c', '12a', '13'].includes(name) })
    facts.server.end = await same()
    facts.settled = ms(Date.now())
    await seal()
    read() // After the record: what changed while it was read counts too.
    tell(true)
    say('ok')
    step = 'driver-finished'; say('ok')
  } catch (error) {
    await seal()
    try { read() } catch (again) { if (!(again instanceof Ended)) lacking() } // What the stand-ins saw may explain why a command of the product failed.
    if (unseen) put({ of: 'look', full: false }) // The product's record could not be read to the end.
    tell(true)
    say(error instanceof Ended ? error.message : error.message === 'look' ? 'no-record' : 'script-fault')
  }
}

if (mode === 'hold') setTimeout(() => {}, 3_600_000)
else if (mode === 'peer') { await peer(...rest); process.exit() }
else if (mode === 'load') console.log(JSON.stringify({ missing: missing() }))
else if (mode === 'check' || mode === 'drive') { await { check, drive }[mode](); console.log('done'); process.exit() }
