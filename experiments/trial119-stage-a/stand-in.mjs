// The stand-in for an AI CLI: speaks ACP on stdin/stdout, as the parent or the child. Uses no AI and no network.
// Writes "<step> <reason>" in fixed words to the log, and "seen <step> <field> <word>" for how each expected thing was. Arguments: product, work folder.
import { execFile, spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { appendFileSync, existsSync, readFileSync, writeFileSync } from 'node:fs'
import { createInterface } from 'node:readline'
import { compare, there } from './details.mjs'

const [product, work] = process.argv.slice(2)
const log = (step, reason) => appendFileSync(`${work}\\log`, `${step} ${reason}\n`)
const see = (step, field, word) => { log('seen', `${step} ${field} ${word}`); return word }
/** What comes before a role, told for the role that is still open. */
const early = (field, word) => { const open = !existsSync(`${work}\\parent`) ? 'parent-started' : !existsSync(`${work}\\child`) ? 'report-accepted' : null; if (open) see(open, field, word) }
const MODELS = { currentModelId: 'stand-in', availableModels: [{ modelId: 'stand-in', name: 'stand-in' }] }
const OPTIONS = [{ id: 'model', name: 'Model', category: 'model', type: 'select', currentValue: 'stand-in', options: [{ value: 'stand-in', name: 'stand-in' }] }]
const sessions = new Map()
const write = (message) => process.stdout.write(`${JSON.stringify({ jsonrpc: '2.0', ...message })}\n`)
/** An end that the product caused. Any other error is a fault of this script. */
class Ended extends Error {}
/** What the child alone made: its random text, and the delegation that it worked for. */
const report = () => { try { return JSON.parse(readFileSync(`${work}\\report`, 'utf8')) } catch { return {} } }
/** Each role is taken once, so that a copy of the prompt, such as in a request for a title, starts nothing. */
const first = (role) => { try { writeFileSync(`${work}\\${role}`, '', { flag: 'wx' }); return true } catch { return false } }

/** The one form of the first input that gives a role: the text that the driver or the parent sent, on a line of its own, in the product's own frame. */
const ROLE = { t3: /<user_request>\n(?:\[T3 Code: [^\n]*\]\n\n)?STAGE-A-(PARENT|CHILD)\n<\/user_request>/, orca: /(?:^|\n=== TASK ===\n)STAGE-A-(CHILD)$|(?:^|\n)STAGE-A-(PARENT)$/ }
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
/** Runs Orca's public CLI, which Orca put in this process's environment together with the chat's identity. Reads the short view, which is the default: {ok, result} or {ok, error}. */
const orcaCli = (session, ...args) => new Promise((resolve, reject) => {
  if (see(session.step, 'orca-command', there(process.env.ORCA_CLI_COMMAND)) !== 'present') return reject(new Ended('tools-missing'))
  execFile(process.env.ORCA_CLI_COMMAND, ['orchestration', ...args, '--json'], { timeout: 120_000, windowsHide: true }, (error, stdout) => {
    if (error && typeof error.code !== 'number') return reject(new Ended(error.killed ? 'timeout' : 'tools-failed'))
    let reply; try { reply = JSON.parse(stdout) } catch {}
    const code = reply?.error?.code
    see(session.step, 'reply-ok', compare(reply?.ok, true)); see(session.step, 'reply-result', there(reply?.result)); see(session.step, 'error-code', there(code))
    if (!error && reply?.ok === true && reply.result) resolve(reply.result)
    else if (code === 'invalid_argument') reject(new Error('call'))
    else reject(new Ended(code ? REFUSAL.test(code) ? 'refused' : 'command-failed' : reply?.ok === false && reply.result ? 'start-failed' : 'unknown-answer'))
  })
})

/** The parent's one delegation. What it returns names the delegation that everything later must belong to. */
async function delegate(session) {
  if (product === 't3') {
    const { taskId, childThreadId } = await t3Tool(session, 'delegate_task', { task: 'STAGE-A-CHILD', title: 'child' })
    see(session.step, 'task-id', there(taskId)); see(session.step, 'child-thread-id', there(childThreadId))
    return taskId && childThreadId ? { taskId, childThreadId } : Promise.reject(new Ended('unknown-answer'))
  }
  const { taskId, dispatchId, mode } = await orcaCli(session, 'worker-start', '--spec', 'STAGE-A-CHILD', '--agent', 'aug', '--worktree', 'current')
  see(session.step, 'mode', compare(mode, 'structured')); see(session.step, 'task-id', there(taskId)); see(session.step, 'dispatch-id', there(dispatchId))
  if (mode !== 'structured' || !taskId || !dispatchId) throw new Ended(mode === 'terminal' ? 'terminal' : 'unknown-answer')
  return { taskId, dispatchId }
}
/** A later input of the parent. Neither this program nor the driver ever sends one. */
async function wake(session, text) {
  const { taskId, childThreadId, dispatchId } = await session.delegation
  const made = report()
  const same = (field, value, wanted) => see(session.step, field, compare(value, wanted)) === 'match'
  if (product === 't3') {
    // One line of T3 Code's own form: the child's thread, the last four characters of the task, and the whole task only where no result follows.
    const note = /^Delegated task (?:"[^"\n]*" )?\[\w+\] in child thread (\S+) \(…(.{4})\)(?::|\. Use task_status with taskId (\S+) to read the result\.)$/m.exec(text)
    if (see(session.step, 'wake-line', there(note)) === 'absent') throw new Ended('unidentified')
    if (![same('wake-thread', note[1], childThreadId), same('wake-task-end', note[2], taskId.slice(-4)), same('wake-task', note[3] ?? taskId, taskId)].every(Boolean)) throw new Ended('other-delegation')
    log('parent-woken', 'ok')
    session.step = 'report-accepted'
    const result = await t3Tool(session, 'task_status', { taskId })
    const own = [same('result-task', result.taskId, taskId), see(session.step, 'made-text', there(made.nonce)) === 'present' && same('result-text', `${result.summary}`.includes(made.nonce), true)]
    if (!same('status', result.status, 'completed')) throw new Ended('not-completed')
    if (!own.every(Boolean)) throw new Ended('other-delegation')
    log('report-accepted', 'ok')
  } else {
    const mail = /^──── From: [^\n]* \(worker_done\) ────\nSubject: done\n(\S+)\n\[Payload: (\{[^\n]*\})\]$/m.exec(text)
    for (const [field, form] of [['mail-heading', /^──── From: [^\n]* \(worker_done\) ────$/m], ['mail-subject', /^Subject: done$/m], ['mail-payload', /^\[Payload: \{[^\n]*\}\]$/m]]) see(session.step, field, there(form.test(text)))
    if (![see(session.step, 'made-text', there(made.nonce)) === 'present', same('mail-text', mail?.[1], `${made.nonce}`)].every(Boolean)) throw new Ended('unidentified')
    const sent = JSON.parse(mail[2])
    if (![same('mail-dispatch', sent.dispatchId, dispatchId), same('mail-task', sent.taskId, taskId), same('made-dispatch', made.dispatchId, dispatchId), same('made-task', made.taskId, taskId)].every(Boolean)) throw new Ended('other-delegation')
    log('parent-woken', 'ok')
  }
}
async function childWork(session) { // The child.
  const made = { nonce: randomUUID() }
  if (product === 't3') { writeFileSync(`${work}\\report`, JSON.stringify(made)); return made.nonce } // Its answer is its report.
  const ids = /--task-id (\S+) --dispatch-id (\S+)/.exec(session.text)
  if (see(session.step, 'order-ids', there(ids)) === 'absent') throw new Ended('unidentified')
  Object.assign(made, { taskId: ids[1], dispatchId: ids[2] })
  writeFileSync(`${work}\\report`, JSON.stringify(made))
  const { messageId, lifecycle } = await orcaCli(session, 'send', '--type', 'worker_done', '--subject', 'done', '--body', made.nonce, '--task-id', ids[1], '--dispatch-id', ids[2], '--outcome', 'succeeded')
  see(session.step, 'message-id', there(messageId)); see(session.step, 'lifecycle', compare(lifecycle, 'completed'))
  if (!messageId || typeof lifecycle !== 'string') throw new Ended('unknown-answer')
  if (lifecycle !== 'completed') throw new Ended('not-completed')
  log('report-accepted', 'ok')
  return 'reported' // Without the random text: it must reach the parent by mail alone.
}

async function prompt(session, text) {
  if (session.role === 'parent') { session.step = 'parent-woken'; await wake(session, text); return 'received' }
  const role = session.known ? null : ROLE[product].exec(text.trimEnd())
  if (!session.known) { early('first-input-mark', there(text.includes('STAGE-A-'))); early('first-input', role ? 'match' : 'differs') }
  session.known = true // Only the first input of a chat can give it a role.
  if ((role?.[1] ?? role?.[2]) === 'CHILD' && first('child')) {
    Object.assign(session, { role: 'child', step: 'report-accepted', text })
    log('child-started', 'ok')
    return childWork(session)
  }
  if (!role || (role[1] ?? role[2]) !== 'PARENT' || !first('parent')) return 'ok'
  Object.assign(session, { role: 'parent', step: 'delegation-accepted' })
  log('parent-started', 'ok')
  session.delegation = delegate(session)
  await session.delegation
  log('delegation-accepted', 'ok')
  return 'delegated'
}

async function handle(method, params) {
  if (method === 'initialize') return { protocolVersion: 1, agentCapabilities: { loadSession: false }, agentInfo: { name: 'stand-in', version: '1.2.0' }, authMethods: [] }
  if (method === 'session/new') {
    const sessionId = randomUUID()
    early('chat-opened', 'present')
    sessions.set(sessionId, { mcpServers: params.mcpServers ?? [] })
    return { sessionId, models: MODELS, configOptions: OPTIONS }
  }
  if (method === 'session/set_config_option') return { configOptions: OPTIONS }
  if (method !== 'session/prompt') return {}
  const session = sessions.get(params.sessionId)
  let text
  try { text = await prompt(session, params.prompt.map((part) => part.text ?? '').join('\n')) } catch (error) {
    log(session?.step ?? 'parent-started', error instanceof Ended ? error.message : 'script-fault')
    text = 'failed'
  }
  write({ method: 'session/update', params: { sessionId: params.sessionId, update: { sessionUpdate: 'agent_message_chunk', content: { type: 'text', text } } } })
  return { stopReason: 'end_turn' }
}

early('cli-started', 'present')
createInterface({ input: process.stdin }).on('line', async (line) => {
  try {
    const { id, method, params } = JSON.parse(line)
    if (!method) return
    const result = await handle(method, params ?? {})
    if (id !== undefined) write({ id, result })
  } catch { log('parent-started', 'script-fault') }
}).on('close', () => process.exit())
