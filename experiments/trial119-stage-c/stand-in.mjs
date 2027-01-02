// The stand-in for an AI CLI: speaks ACP on stdin/stdout, as one of several parents or children. Uses no AI and no network. Arguments: product, work folder.
// Derived from the stand-ins of stages A and B. Each event is one JSON line in the file "events", with numbers and fixed words only; the random texts of the reports are in "reports".
import { execFile, spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { appendFileSync, existsSync, readFileSync, writeFileSync } from 'node:fs'
import { createInterface } from 'node:readline'
import { FILLER, label, received } from './received.mjs'

const [product, work] = process.argv.slice(2)
const { load, child: PLAN } = JSON.parse(readFileSync(`${work}\\load`, 'utf8'))
const SECOND = Number(process.env.TRIAL_SECOND_MS ?? 1000)
const event = (e, more) => appendFileSync(`${work}\\events`, `${JSON.stringify({ e, at: Date.now(), ...more })}\n`)
const used = () => { const { user, system } = process.cpuUsage(); return (user + system) / 1000 }
const MODELS = { currentModelId: 'stand-in', availableModels: [{ modelId: 'stand-in', name: 'stand-in' }] }
const OPTIONS = [{ id: 'model', name: 'Model', category: 'model', type: 'select', currentValue: 'stand-in', options: [{ value: 'stand-in', name: 'stand-in' }] }]
const sessions = new Map()
const write = (message, done) => process.stdout.write(`${JSON.stringify({ jsonrpc: '2.0', ...message })}\n`, done)
const pause = (ms) => new Promise((done) => setTimeout(done, ms))
/** An end that the product caused. Any other error is a fault of this script. */
class Ended extends Error {}
/** Each role is taken once, so that a copy of the prompt, such as in a request for a title, starts nothing. */
const first = (role) => { try { writeFileSync(`${work}\\role-${role}`, '', { flag: 'wx' }); return true } catch { return false } }
/** What the children made: one line for each report. */
const reports = () => { try { return readFileSync(`${work}\\reports`, 'utf8').split('\n').slice(0, -1).map((line) => JSON.parse(line)) } catch { return [] } }

/** The one form of the first input that gives a role: the text that the driver or the parent sent, on a line of its own, in the product's own frame. */
const ROLE = { t3: /<user_request>\n(?:\[T3 Code: [^\n]*\]\n\n)?STAGE-C-(PARENT|CHILD)-(\d)\n<\/user_request>/, orca: /(?:^|\n=== TASK ===\n|\n)STAGE-C-(PARENT|CHILD)-(\d)$/ }
const REFUSAL = /^(capability_unsupported|structured_agent_session_unsupported|forbidden|unauthorized|permission_denied|sender_not_assignee)$/

/** T3 Code's MCP bridge, started with the chat and ended with it, as a real CLI does. */
class Bridge {
  constructor({ command, args, env }) {
    this.waiting = new Map(); this.count = 1
    this.child = spawn(command, args ?? [], { env: { ...process.env, ...Object.fromEntries((env ?? []).map((one) => [one.name, one.value])) }, stdio: ['pipe', 'pipe', 'ignore'], windowsHide: true })
    const lost = () => { this.lost = true; for (const { reject } of this.waiting.values()) reject(new Ended('tools-failed')) }
    this.child.on('error', lost).on('exit', lost); this.child.stdin.on('error', () => {})
    createInterface({ input: this.child.stdout }).on('line', (line) => { try { const answer = JSON.parse(line); this.waiting.get(answer.id)?.resolve(answer) } catch {} })
    this.open = this.ask('initialize', { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'stand-in', version: '1.2.0' } }).then(() => this.send({ method: 'notifications/initialized' }))
    this.open.catch(() => {}) // Told to whoever asks for a tool.
  }
  send(message) { this.child.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', ...message })}\n`) }
  ask(method, params) {
    const id = this.count++
    return new Promise((resolve, reject) => {
      if (this.lost) return reject(new Ended('tools-failed'))
      const timer = setTimeout(() => reject(new Ended('timeout')), 60_000)
      this.waiting.set(id, { resolve: (one) => { clearTimeout(timer); resolve(one) }, reject: (error) => { clearTimeout(timer); reject(error) } })
      this.send({ id, method, params })
    }).finally(() => this.waiting.delete(id))
  }
  async tool(name, args) {
    await this.open
    const { result, error } = await this.ask('tools/call', { name, arguments: args })
    if (error) throw error.code !== -32602 ? new Ended('command-failed') : / not found$/.test(error.message) ? new Ended('tools-missing') : new Error('call') // Invalid parameters: our own fault.
    if (result?.isError) throw new Ended('command-failed') // T3 Code gives only a sentence here, no code.
    if (!result?.structuredContent) throw new Ended('unknown-answer')
    return result.structuredContent
  }
}
const t3Tool = (session, ...args) => session.bridge ? session.bridge.tool(...args) : Promise.reject(new Ended('tools-missing'))
/** Runs Orca's public CLI, which Orca put in this process's environment together with the chat's identity: {ok, result} or {ok, error}. */
const orcaCli = (...args) => new Promise((resolve, reject) => {
  if (!process.env.ORCA_CLI_COMMAND) return reject(new Ended('tools-missing'))
  execFile(process.env.ORCA_CLI_COMMAND, ['orchestration', ...args, '--json'], { timeout: 120_000, windowsHide: true }, (error, stdout) => {
    if (error && typeof error.code !== 'number') return reject(new Ended(error.killed ? 'timeout' : 'tools-failed'))
    let reply; try { reply = JSON.parse(stdout) } catch {}
    const code = reply?.error?.code
    if (!error && reply?.ok === true && reply.result) resolve(reply.result)
    else if (code === 'invalid_argument') reject(new Error('call'))
    else reject(new Ended(code ? REFUSAL.test(code) ? 'refused' : 'command-failed' : reply?.ok === false && reply.result ? 'start-failed' : 'unknown-answer'))
  })
})

/** One delegation. What it returns names the delegation that everything later must belong to. */
async function delegate(session, number) {
  const text = `STAGE-C-CHILD-${number}`
  event('asking', { child: number }) // Before the product can know of it.
  const { taskId, childThreadId, dispatchId, mode } = product === 't3' ? await t3Tool(session, 'delegate_task', { task: text, title: `child ${number}` }) : await orcaCli('worker-start', '--spec', text, '--agent', 'aug', '--worktree', 'current')
  if (product === 'orca' && mode !== 'structured') throw new Ended(mode === 'terminal' ? 'terminal' : 'unknown-answer')
  if (!taskId || !(product === 't3' ? childThreadId : dispatchId)) throw new Ended('unknown-answer')
  session.children.push({ number, taskId, childThreadId, dispatchId })
  event('delegated', { parent: session.number, child: number })
}
async function parentWork(session) {
  const each = load.children / load.parents
  for (let i = 1; i <= each; i++) await delegate(session, (session.number - 1) * each + i)
}
/** A later input of a parent. The product may put the results of several children into one: each of them is looked for, in the product's own form only. */
async function wake(session, text) {
  event('wake', { parent: session.number })
  const made = reports(), told = [], tell = (child) => told.push({ number: child.number, when: Date.now() }) // Only now is the result itself here; the notice alone may have come before.
  const parts = (form) => { const all = [...text.matchAll(form)]; return all.map((one, i) => [one, text.slice(one.index + one[0].length, all[i + 1]?.index)]) }
  const own = (child, body) => made.some((one) => one.child === child.number && body.includes(one.nonce))
  if (product === 't3') {
    for (const [[, status, thread, end, later], body] of parts(/^Delegated task (?:"[^"\n]*" )?\[(\w+)\] in child thread (\S+) \(…(.{4})\)(?::$|\. Use task_status with taskId (\S+) to read the result\.$)/gm)) {
      const child = session.children.find((one) => one.childThreadId === thread && one.taskId.endsWith(end) && (!later || later === one.taskId))
      if (!child) throw new Ended('other-delegation')
      if (status !== 'completed') throw new Ended('not-completed')
      if (!own(child, later ? `${(await t3Tool(session, 'task_status', { taskId: child.taskId })).summary}` : body)) throw new Ended('wrong-result')
      tell(child)
    }
  } else {
    for (const [, body] of parts(/^──── From: [^\n]* \(worker_done\) ────\nSubject: done$/gm)) {
      let sent = {}; try { sent = JSON.parse(/^\[Payload: (\{[^\n]*\})\]$/m.exec(body)[1]) } catch {}
      const child = session.children.find((one) => one.dispatchId === sent.dispatchId && one.taskId === sent.taskId)
      if (!child) throw new Ended('other-delegation')
      if (!own(child, body)) throw new Ended('wrong-result')
      tell(child)
    }
  }
  for (const { number, when } of told) event('told', { parent: session.number, child: number, when })
  if (!told.length) throw new Ended('unidentified')
}

const percentile = (list) => { const all = [...list].sort((a, b) => a - b); return Math.ceil(all[Math.ceil(0.95 * all.length) - 1] * 10) / 10 } // Never rounded down to a limit.
/** The child's fixed work. Every step has its time from the start; a late one does not move the next ones closer together. */
async function childWork(session) {
  const begun = performance.now(), { number } = session, late = [], pipe = [], waiting = new Set()
  let last // Just before the last words went out: the child was at work at least until then.
  const until = async (ms) => { const wait = begun + ms * SECOND / 1000 - performance.now(); if (wait > 0) await pause(wait) }
  const update = (one) => { const at = performance.now(), own = { at }; waiting.add(own); write({ method: 'session/update', params: { sessionId: session.id, update: one } }, () => { waiting.delete(own); pipe.push(performance.now() - at) }) }
  event('child', { child: number, chat: process.env.ORCA_AGENT_SESSION_ID }) // By this number Orca itself names the chat (structured-session-child-env.ts).
  const sent = { texts: 0, tools: 0 }
  const texts = async () => {
    for (let i = 1; i <= PLAN.texts; i++) {
      const due = i * PLAN.textEveryMs
      await until(due)
      last = Date.now()
      update({ sessionUpdate: 'agent_message_chunk', content: { type: 'text', text: `${label(number, 'x', i)} ${FILLER}`.padEnd(PLAN.textLength, '.').slice(0, PLAN.textLength - 1) + (i % PLAN.blankEvery ? ' ' : '\n\n') } })
      late.push(performance.now() - begun - due * SECOND / 1000) // After it was handed over.
      sent.texts++
    }
  }
  const tools = async () => {
    for (let i = 1; i <= PLAN.tools; i++) {
      const name = label(number, 't', i), toolCallId = `c${number}-t${i}`, start = (i - 1) * PLAN.toolEverySeconds * 1000 + 5000
      await until(start)
      update({ sessionUpdate: 'tool_call', toolCallId, title: `trial ${name}`, kind: 'execute', status: 'in_progress', rawInput: { command: `trial ${name}` } })
      for (let part = 1; part <= PLAN.toolOutputs; part++) {
        await until(start + part * PLAN.toolSeconds * 1000 / (PLAN.toolOutputs + 1))
        update({ sessionUpdate: 'tool_call_update', toolCallId, content: [{ type: 'content', content: { type: 'text', text: `${name} ${part} `.padEnd(PLAN.toolOutputLength, '0123456789abcde\n') } }] })
      }
      await until(start + PLAN.toolSeconds * 1000)
      update({ sessionUpdate: 'tool_call_update', toolCallId, status: 'completed' })
      sent.tools++
    }
  }
  await Promise.all([texts(), tools()])
  await until(PLAN.seconds * 1000)
  for (const { at } of waiting) pipe.push(performance.now() - at) // Not taken yet: it waits at least this long.
  event('done', { child: number, ...sent, last, late: percentile(late), pipe: percentile(pipe) })
  const nonce = randomUUID()
  appendFileSync(`${work}\\reports`, `${JSON.stringify({ child: number, nonce })}\n`)
  if (product === 't3') say(session, nonce) // Its last words are its report.
  else {
    const ids = /--task-id (\S+) --dispatch-id (\S+)/.exec(session.text)
    if (!ids) throw new Ended('unidentified')
    const { lifecycle } = await orcaCli('send', '--type', 'worker_done', '--subject', 'done', '--body', nonce, '--task-id', ids[1], '--dispatch-id', ids[2], '--outcome', 'succeeded')
    if (lifecycle !== 'completed') throw new Ended(typeof lifecycle === 'string' ? 'not-completed' : 'unknown-answer')
    say(session, 'reported') // Without the random text: it must reach the parent by mail alone.
  }
  event('reported', { child: number })
}
const say = (session, text) => write({ method: 'session/update', params: { sessionId: session.id, update: { sessionUpdate: 'agent_message_chunk', content: { type: 'text', text } } } })

const TOOLS = new Set(['command_execution', 'dynamic_tool', 'file_change', 'file_search', 'web_search']) // What T3 Code makes of an ACP tool (provider-acp, adapter.ts).
/** After the measured time, when the driver asks: what T3 Code has of each child, through its own tool for reading a thread. */
async function readBack(session, round) {
  for (const child of session.children) {
    const all = { entries: [], limited: false }
    try {
      for (let position = -1, pages = 0; position !== null; pages++) {
        if (pages === 100) throw new Ended('unknown-answer')
        const ask = (more) => t3Tool(session, 'tool_call', { name: 't3_thread_read', arguments: { threadId: child.childThreadId, view: 'activity', maxCharsPerItem: 20_000, runLimit: 1, ...more } })
        const page = await ask({ limit: 100, afterPosition: position })
        for (const item of page.items) {
          let text = item.text ?? '', next = item.textTruncated ? item.nextTextOffset ?? null : null
          while (next !== null) { const rest = (await ask({ itemId: item.itemId, textOffset: next })).items[0]; text += rest?.text ?? ''; next = rest?.textTruncated ? rest.nextTextOffset ?? null : null }
          if (item.type === 'assistant_message') all.entries.push(['text', text])
          else if (item.type === 'user_message') all.entries.push(['asked', text])
          else if (TOOLS.has(item.type)) all.entries.push(['tool', `${item.title ?? ''} ${item.commandInput ?? ''} ${text} ${item.commandOutput ?? ''}`])
        }
        position = page.hasMore ? page.nextPosition : null
      }
    } catch (error) { event('fault', { who: 'reader', word: error instanceof Ended ? error.message : 'script-fault' }); all.entries = [] }
    event('got', { round, child: child.number, ...received(all, child.number, PLAN) })
  }
}

async function prompt(session, text) {
  if (session.role === 'parent') { await wake(session, text); return 'noted' }
  const role = session.known ? null : ROLE[product].exec(text.trimEnd())
  if (!session.known && !role && text.includes('STAGE-C-')) event('other-first-input', {}) // Such as a request for a title.
  session.known = true // Only the first input of a chat can give it a role.
  if (!role || !first(`${role[1]}-${role[2]}`)) return 'ok'
  Object.assign(session, { role: role[1].toLowerCase(), number: Number(role[2]), text })
  if (session.role === 'child') { await childWork(session); return null }
  event('parent', { parent: session.number })
  if (product === 't3') (async () => { for (const round of [1, 2]) { while (!existsSync(`${work}\\read-${round}`)) await pause(SECOND); await readBack(session, round) } })() // Also when a delegation fails.
  await parentWork(session)
  return 'delegated'
}

async function handle(method, params) {
  if (method === 'initialize') return { protocolVersion: 1, agentCapabilities: { loadSession: false }, agentInfo: { name: 'stand-in', version: '1.2.0' }, authMethods: [] }
  if (method === 'session/new') {
    const id = randomUUID(), server = product === 't3' && (params.mcpServers ?? []).find((one) => one.name === 't3-code' && one.command)
    sessions.set(id, { id, children: [], bridge: server ? new Bridge(server) : undefined })
    return { sessionId: id, models: MODELS, configOptions: OPTIONS }
  }
  if (method === 'session/set_config_option') return { configOptions: OPTIONS }
  if (method !== 'session/prompt') return {}
  const session = sessions.get(params.sessionId)
  let text
  try { text = await prompt(session, params.prompt.map((part) => part.text ?? '').join('\n')) } catch (error) {
    event('fault', { who: session?.role ? `${session.role}-${session.number}` : 'other', word: error instanceof Ended ? error.message : 'script-fault' })
    text = 'failed'
  }
  if (text !== null) say(session, text)
  return { stopReason: 'end_turn' }
}

const MADE = Math.round(Date.now() - process.uptime() * 1000)
event('process', { pid: process.pid, made: MADE })
let last = 0
const tell = () => { const cpu = used(); if (cpu - last > 20) { last = cpu; event('cpu', { pid: process.pid, made: MADE, cpu }) } } // The meter is compared with this.
setInterval(tell, 10_000).unref()
createInterface({ input: process.stdin }).on('line', async (line) => {
  try {
    const { id, method, params } = JSON.parse(line)
    if (!method) return
    const result = await handle(method, params ?? {})
    if (id !== undefined) write({ id, result })
  } catch { event('fault', { who: 'other', word: 'script-fault' }) }
}).on('close', () => { event('cpu', { pid: process.pid, made: MADE, cpu: used() }); for (const { bridge } of sessions.values()) bridge?.child.kill(); process.exit() })
