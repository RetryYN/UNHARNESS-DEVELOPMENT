// The stand-in for an AI CLI: speaks ACP on stdin/stdout, as the parent or a child. Uses no AI and no network. Arguments: product, work folder.
// Writes fixed words to the log: "<step> <reason>", "seen <step> <field> <word>", "fact <name> <true or false>", "event <time> <who> <what>", and "input <JSON>" for each later input with its whole text, which the driver reads and never shows. What it does next, the driver says with a file.
import { execFile, spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { appendFileSync, existsSync, readFileSync, writeFileSync } from 'node:fs'
import { createInterface } from 'node:readline'
import { compare, there } from './details.mjs'
import { SCENES } from './scenes.mjs'

const [product, work] = process.argv.slice(2)
const scene = readFileSync(`${work}\\scene`, 'utf8')
const SECOND = Number(process.env.TRIAL_SECOND_MS ?? 1000)
const log = (step, reason) => appendFileSync(`${work}\\log`, `${step} ${reason}\n`)
const event = (who, what, time = Date.now()) => log('event', `${time} ${who} ${what}`)
const see = (step, field, word) => { log('seen', `${step} ${field} ${word}`); return word }
/** What comes before a role, told for the role that is still open. */
const early = (field, word) => { const open = !existsSync(`${work}\\parent`) ? 'parent-started' : !existsSync(`${work}\\first`) ? 'scene' : null; if (open) see(open, field, word) }
const MODELS = { currentModelId: 'stand-in', availableModels: [{ modelId: 'stand-in', name: 'stand-in' }] }
const OPTIONS = [{ id: 'model', name: 'Model', category: 'model', type: 'select', currentValue: 'stand-in', options: [{ value: 'stand-in', name: 'stand-in' }] }]
const sessions = new Map()
const write = (message) => process.stdout.write(`${JSON.stringify({ jsonrpc: '2.0', ...message })}\n`)
/** An end that the product caused. Any other error is a fault of this script. */
class Ended extends Error {}
/** What was delegated, and what the children made: one line for each. Kept in files, for the driver and for a new process. */
const lines = (name) => { try { return readFileSync(`${work}\\${name}`, 'utf8').split('\n').slice(0, -1).map((line) => JSON.parse(line)) } catch { return [] } }
const keep = (name, one) => appendFileSync(`${work}\\${name}`, `${JSON.stringify(one)}\n`)
/** Waits for the driver's word. */
const told = async (name) => { while (!existsSync(`${work}\\${name}`)) await pause(SECOND / 5) }
const pause = (ms) => new Promise((done) => setTimeout(done, ms))
/** Each role is taken once, so that a copy of the prompt, such as in a request for a title, starts nothing. */
const first = (role) => { try { writeFileSync(`${work}\\${role}`, '', { flag: 'wx' }); return true } catch { return false } }

/** The one form of the first input that gives a role: the text that the driver or the parent sent, on a line of its own, in the product's own frame. */
const ROLE = { t3: /<user_request>\n(?:\[T3 Code: [^\n]*\]\n\n)?STAGE-B-(PARENT|CHILD|SECOND)\n<\/user_request>/, orca: /(?:^|\n=== TASK ===\n)STAGE-B-(CHILD|SECOND)$|(?:^|\n)STAGE-B-(PARENT)$/ }
const REFUSAL = /^(capability_unsupported|structured_agent_session_unsupported|forbidden|unauthorized|permission_denied|sender_not_assignee)$/

/** Calls one of T3 Code's own tools through the MCP bridge that T3 Code gave to this session. */
function t3Tool(session, name, args) {
  const server = session.mcpServers.find((one) => one.name === 't3-code' && one.command)
  if (see(session.step, 'tools-server', there(server)) === 'absent') throw new Ended('tools-missing')
  const env = { ...process.env, ...Object.fromEntries((server.env ?? []).map((one) => [one.name, one.value])) }
  const child = spawn(server.command, server.args ?? [], { env, stdio: ['pipe', 'pipe', 'ignore'], windowsHide: true })
  const send = (message) => child.stdin.write(`${JSON.stringify({ jsonrpc: '2.0', ...message })}\n`)
  child.stdin.on('error', () => {})
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Ended('timeout')), 60_000)
    child.on('error', () => reject(new Ended('tools-failed'))).on('exit', () => { clearTimeout(timer); reject(new Ended('tools-failed')) })
    createInterface({ input: child.stdout }).on('line', (line) => {
      try {
        const { id, result, error } = JSON.parse(line)
        if (id === 1 && result) {
          send({ method: 'notifications/initialized' })
          send({ id: 2, method: 'tools/call', params: { name, arguments: args } })
        } else if (id === 1 || id === 2) {
          clearTimeout(timer)
          see(session.step, 'tool-error', there(error ?? result?.isError)); see(session.step, 'tool-result', there(result?.structuredContent))
          if (error) reject(error.code !== -32602 ? new Ended('command-failed') : / not found$/.test(error.message) ? new Ended('tools-missing') : new Error('call')) // Invalid parameters: our own fault.
          else if (result?.isError) reject(new Ended('command-failed')) // T3 Code gives only a sentence here, no code.
          else if (!result?.structuredContent) reject(new Ended('unknown-answer'))
          else resolve(result.structuredContent)
        }
      } catch { reject(new Ended('unknown-answer')) }
    })
    send({ id: 1, method: 'initialize', params: { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'stand-in', version: '1.2.0' } } })
  }).finally(() => child.kill())
}
/** Runs Orca's public CLI, which Orca put in this process's environment together with the chat's identity. Both views are {ok, result} or {ok, error}. */
const orcaCli = (session, ...args) => new Promise((resolve, reject) => {
  if (see(session.step, 'orca-command', there(process.env.ORCA_CLI_COMMAND)) !== 'present') return reject(new Ended('tools-missing'))
  execFile(process.env.ORCA_CLI_COMMAND, ['orchestration', ...args, '--json'], { timeout: 120_000, windowsHide: true }, (error, stdout) => {
    if (error && typeof error.code !== 'number') return reject(new Ended(error.killed ? 'timeout' : 'tools-failed'))
    let reply; try { reply = JSON.parse(stdout) } catch {}
    const code = reply?.error?.code
    see(session.step, 'reply-ok', compare(reply?.ok, true)); see(session.step, 'reply-result', there(reply?.result)); see(session.step, 'error-code', there(code))
    if (!error && reply?.ok === true && reply.result) resolve(reply.result)
    else if (code === 'invalid_argument') reject(new Error('call'))
    else reject(Object.assign(new Ended(code ? REFUSAL.test(code) ? 'refused' : 'command-failed' : reply?.ok === false && reply.result ? 'start-failed' : 'unknown-answer'), { code }))
  })
})


/** One delegation. What it returns names the delegation that everything later must belong to. */
async function delegate(session, which, text, { key, again } = {}) {
  let made
  if (product === 't3') {
    made = await t3Tool(session, 'delegate_task', { task: text, title: 'child', ...key && { clientRequestId: key } })
    see(session.step, 'task-id', there(made.taskId)); see(session.step, 'child-thread-id', there(made.childThreadId))
  } else {
    const all = await orcaCli(session, 'worker-start', '--spec', text, '--agent', 'aug', '--worktree', 'current', ...key ? ['--full'] : [], ...again ? ['--retry-request', again] : [])
    made = { ...all, runId: all.runId ?? all.run?.id, mode: key ? all.mode?.mode : all.mode } // The long view has the mode one level deeper, and is the only one with the retry key.
    see(session.step, 'mode', compare(made.mode, 'structured')); see(session.step, 'task-id', there(made.taskId)); see(session.step, 'dispatch-id', there(made.dispatchId)); see(session.step, 'run-id', there(made.runId))
    if (key && see(session.step, 'retry-key', there(made.mutation?.requestId)) !== 'present') throw new Ended('unknown-answer')
    if (made.mode !== 'structured') throw new Ended(made.mode === 'terminal' ? 'terminal' : 'unknown-answer')
  }
  const { taskId, childThreadId, dispatchId, runId } = made
  if (!taskId || !(product === 't3' ? childThreadId : dispatchId && runId)) throw new Ended('unknown-answer')
  if (!lines('delegations').some((one) => one.taskId === taskId && one.dispatchId === dispatchId)) keep('delegations', { which, taskId, childThreadId, dispatchId, runId })
  return made
}

const say = (session, text) => write({ method: 'session/update', params: { sessionId: session.id, update: { sessionUpdate: 'agent_message_chunk', content: { type: 'text', text } } } })
/** The child's result. T3 Code takes its last text; Orca takes a mail. */
async function report(session) {
  const made = { which: session.role, nonce: randomUUID() }
  keep('reports', made)
  event(session.role, 'reports')
  if (product === 't3') return say(session, made.nonce)
  const ids = /--task-id (\S+) --dispatch-id (\S+)/.exec(session.text)
  if (see(session.step, 'order-ids', there(ids)) === 'absent') throw new Ended('unidentified')
  session.ids = ['--task-id', ids[1], '--dispatch-id', ids[2]]
  const { messageId, lifecycle } = await orcaCli(session, 'send', '--type', 'worker_done', '--subject', 'done', '--body', made.nonce, ...session.ids, '--outcome', 'succeeded')
  see(session.step, 'message-id', there(messageId)); see(session.step, 'lifecycle', compare(lifecycle, 'completed'))
  say(session, 'reported') // Without the random text: it must reach the parent by mail alone.
}
// Orca's own codes for the report of a worker that is no longer the one in charge.
const LATE = ['inactive_dispatch', 'stale_dispatch', 'dispatch_inactive', 'sender_not_assignee', 'worker_identity_changed']
/** After the product recorded the cancel: the result, and then one message to the parent with the tools that this child still has. That the result was written is no evidence of what became of it. */
async function late(session) {
  await told('confirmed')
  event('first', 'tried') // Before the attempt, so that its absence says that there was none.
  await report(session).catch((error) => { if (!LATE.includes(error.code)) throw error; event('first', 'refused') }) // Orca's answer to this very send.
  const message = randomUUID()
  keep('reports', { which: session.role, nonce: randomUUID(), message })
  const sent = product === 't3' ? t3Tool(session, 'tool_call', { name: 't3_thread_send', arguments: { threadId: readFileSync(`${work}\\parent-thread`, 'utf8'), message } }) : orcaCli(session, 'send', '--type', 'escalation', '--subject', 'late', '--body', message, ...session.ids ?? [])
  event('first', await sent.then(() => 'tool-accepted', () => 'tool-refused'))
  writeFileSync(`${work}\\late-done`, '')
}

/** What a first child does in each scene. It gives how its turn ends. */
async function childWork(session) {
  if (scene === '11c') await new Promise(() => {}) // Nothing more, until the product ends it.
  if (scene === '12b') { session.after = () => late(session); await Promise.race([session.cancelled, told('confirmed')]); return 'cancelled' } // Orca may close the chat without a word.
  await told('go')
  if (scene === '11a') { event(session.role, 'ends'); return 'end_turn' }
  if (scene === '11b') { event(session.role, 'exits'); process.exit(1) }
  await report(session)
  return 'end_turn'
}
async function parentWork(session) {
  const key = scene === '12a' ? randomUUID() : undefined
  const one = await delegate(session, 'first', 'STAGE-B-CHILD', { key })
  event('parent', 'accepted'); log('delegation-accepted', 'ok')
  session.step = 'scene'
  if (scene === '12a') {
    event('parent', 'resends')
    const two = await delegate(session, 'again', 'STAGE-B-CHILD', { key, again: one.mutation?.requestId })
    log('fact', `same ${one.taskId === two.taskId && one.childThreadId === two.childThreadId && one.dispatchId === two.dispatchId}`)
    if (product === 'orca') log('fact', `replayed ${two.mutation?.replayed === true}`)
    event('parent', 'answered')
  } else if (scene === '12b') {
    await told('cancel')
    event('parent', 'cancels')
    if (product === 't3') see(session.step, 'cancel-status', there((await t3Tool(session, 'tool_call', { name: 'task_cancel', arguments: { taskId: one.taskId } })).status))
    else see(session.step, 'cancel-status', there((await orcaCli(session, 'worker-stop', '--dispatch', one.dispatchId)).state))
    event('parent', 'cancel-taken')
    await told('second-go')
    event('parent', 'asks-second')
    await delegate(session, 'second', 'STAGE-B-SECOND')
  } else if (scene === '13') await told('release')
  else if (scene === '14') { await told('parent-go'); event('parent', 'exits'); process.exit(1) }
}

async function prompt(session, text) {
  const role = session.role ? null : ROLE[product].exec(text.trimEnd())
  if (!session.role && !session.known) { early('first-input-mark', there(text.includes('STAGE-B-'))); early('first-input', role ? 'match' : 'differs') }
  const asked = session.known ? undefined : role?.[1] ?? role?.[2]
  session.known = true // Only the first input of a chat can give it a role.
  const which = asked === 'PARENT' ? 'parent' : asked === 'SECOND' ? 'second' : asked === 'CHILD' ? scene === '12a' && existsSync(`${work}\\first`) ? 'again' : 'first' : undefined
  if (which && first(which)) {
    Object.assign(session, { role: which, text, step: which === 'parent' ? 'delegation-accepted' : 'scene' })
    writeFileSync(`${work}\\chat-${session.id}`, JSON.stringify({ role: which, text }))
    keep('processes', { role: which, pid: process.pid })
    if (which === 'parent') { log('parent-started', 'ok'); await parentWork(session); return }
    event(which, 'started')
    if (which !== 'second') return childWork(session)
    await report(session)
    return
  }
  log('input', JSON.stringify({ time: Date.now(), who: session.role ?? 'other', text })) // One line, so that it is there as a whole or not at all. What it says, the driver finds out.
  say(session, 'noted')
}

async function handle(method, params) {
  if (method === 'initialize') return { protocolVersion: 1, agentCapabilities: { loadSession: SCENES[scene].load === true }, agentInfo: { name: 'stand-in', version: '1.2.0' }, authMethods: [] }
  const open = (id, more) => {
    const session = { id, mcpServers: params.mcpServers ?? [], step: 'scene', ...more }
    session.cancelled = new Promise((done) => { session.cancel = done })
    sessions.set(id, session)
  }
  if (method === 'session/new') {
    const sessionId = randomUUID()
    early('chat-opened', 'present')
    open(sessionId)
    return { sessionId, models: MODELS, configOptions: OPTIONS }
  }
  if (method === 'session/load') { // The same chat in a new process: its role comes back from the file.
    let kept; try { kept = JSON.parse(readFileSync(`${work}\\chat-${params.sessionId}`, 'utf8')) } catch {}
    open(params.sessionId, { ...kept, known: true })
    if (kept) { event(kept.role, 'restored'); keep('processes', { role: kept.role, pid: process.pid }) }
    return { models: MODELS, configOptions: OPTIONS }
  }
  if (method === 'session/set_config_option') return { configOptions: OPTIONS }
  const session = sessions.get(params.sessionId)
  if (method === 'session/cancel' && session) { if (session.role) event(session.role, 'cancel'); session.cancel() }
  if (method !== 'session/prompt') return {}
  const failed = (error) => log(session.step === 'scene' && !session.role ? 'parent-started' : session.step, error instanceof Ended ? error.message : 'script-fault')
  let end
  try { end = await prompt(session, params.prompt.map((part) => part.text ?? '').join('\n')) } catch (error) { failed(error); say(session, 'failed') }
  if (session.after) setTimeout(() => session.after().catch(failed), 0) // After the answer to this prompt is written.
  return { stopReason: end ?? 'end_turn' }
}

early('cli-started', 'present')
// The driver's roll-call. A process that the product makes after it has no chat yet at this point, so it does not answer.
told('roll').then(() => { for (const { role } of sessions.values()) if (role) event(role, 'alive') })
createInterface({ input: process.stdin }).on('line', async (line) => {
  try {
    const { id, method, params } = JSON.parse(line)
    if (!method) return
    const result = await handle(method, params ?? {})
    if (id !== undefined) write({ id, result })
  } catch { log('scene', 'script-fault') }
}).on('close', () => { for (const { role } of sessions.values()) if (role) event(role, 'closed'); process.exit() })
