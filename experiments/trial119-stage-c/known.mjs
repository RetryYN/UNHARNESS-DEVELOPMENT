// Our own processes of known consumption, alone in a container: what Docker counts is compared with what they declare. One long one, ten short ones, and one that holds 300 MB. Imported by inside.mjs.
import { execFile, spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const SELF = fileURLToPath(new URL('inside.mjs', import.meta.url)), [mode, part] = process.argv.slice(2), SECOND = Number(process.env.TRIAL_SECOND_MS ?? 1000)
const used = (since) => { const { user, system } = process.cpuUsage(since); return (user + system) / 1000 }, pause = (ms) => new Promise((done) => setTimeout(done, ms))
const spin = (ms) => { const since = process.cpuUsage(); while (used(since) < ms); }
if (mode === 'known-part') {
  if (part === 'long') spin(10 * SECOND)
  if (part === 'short') spin(300)
  if (part === 'memory') { const held = Buffer.alloc(300e6, 1); process.stdout.write('held\n'); await new Promise((done) => process.stdin.on('data', done).on('end', done)); held[0] = 2 }
  process.stdout.write(`${process.pid} ${Math.round(Date.now() - process.uptime() * 1000)} ${used()}\n`, () => process.exit())
} else {
  const phase = async (name) => { console.log(`phase ${name} ${Date.now()}`); await pause(2000) }
  const go = (name) => new Promise((done) => execFile(process.execPath, [SELF, 'known-part', name], { windowsHide: true }, (error, out) => { const [pid, made, cpu] = error ? [] : out.trim().split(' ').map(Number); if (pid) console.log(`part ${pid} ${made} ${Math.round(cpu)}`); done(cpu ?? NaN) }))
  await phase('known-start')
  const before = process.cpuUsage()
  const all = await Promise.all([go('long'), (async () => { let sum = 0; for (let i = 0; i < 10; i++) sum += await go('short'); return sum })()])
  const own = used(before)
  await phase('known-end')
  console.log(`declared ${Math.round(all.reduce((a, b) => a + b, 0) + own)}`)
  await phase('memory-before')
  const child = spawn(process.execPath, [SELF, 'known-part', 'memory'], { stdio: ['pipe', 'pipe', 'ignore'], windowsHide: true })
  await new Promise((done) => child.stdout.once('data', done))
  await pause(2000)
  console.log(`holder ${child.pid}`)
  await phase('memory-after')
  child.stdin.end('x')
  console.log('done'); process.exit()
}
