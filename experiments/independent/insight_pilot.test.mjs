import test from 'node:test'
import {spawnSync} from 'node:child_process'
import {fileURLToPath} from 'node:url'
import assert from 'node:assert/strict'
import {compareWindows, firstActions, receiptSummary, syntheticDays, syntheticTrials, syntheticWindows} from './insight_pilot.mjs'

test('same plan, same intents, one-second change reverses the end-to-end ranking', () => {
  const inputs = syntheticWindows()
  const before = structuredClone(inputs)
  const r = compareWindows(inputs)
  assert.deepEqual(inputs, before)
  assert.equal(r.windows.length, 3)
  const [early, late, overload] = r.windows
  for (const w of [early, late]) {
    assert.equal(w.users, 54)
    assert.equal(w.fixed.bad + w.joint.bad, 0)
    assert.ok(w.joint.front < w.fixed.front)
  }
  assert.deepEqual([early.fixed.end, early.joint.end, late.fixed.end, late.joint.end], [10, 8, 9, 25])
  assert.ok(overload.joint.bad > 0)
  assert.equal(overload.deltaSeconds, null)
  const trials = syntheticTrials(r)
  assert.ok(trials.stats[1].medianMs < trials.stats[0].medianMs)
  assert.equal(trials.stats[1].wrong, 1)
  assert.equal(trials.candidate.id, r.fixed.view)
})

test('insufficient history gives no forecast', () => {
  const input = syntheticWindows()
  input.history.pop()
  assert.equal(compareWindows(input), null)
})

test('same treated time as forecast hides opposing drift and treatment', () => {
  const d = firstActions(syntheticDays())
  assert.equal(d.verdict, 'both')
  assert.deepEqual([d.drift.value, d.effect.value, d.total.value], [3, -3, 0])
})

test('a missing event, absent control, incomplete design or insufficient days holds the comparison', () => {
  for (const change of [
    d => d.days[0].events.pop(),
    d => d.days.forEach(day => day.assignment.fill(1)),
    d => { d.isolated = false },
    d => { d.randomized = false },
    d => d.days.pop(),
    d => { d.days[1].id = d.days[0].id },
    d => { d.days[1].context = 'monitor' }
  ]) {
    const input = syntheticDays()
    change(input)
    assert.equal(firstActions(input).verdict, 'hold')
  }
})

const base = {run:'r', step:'s', id:'item', delivered_version:'v1', recipient:'a',
  delivered:100, received:null}

test('receipt identity includes the version and all recipients, and retries never count twice', () => {
  const done = {...base, received:155}
  const rows = [base, done, done, {...base, recipient:'b'}, {...base, delivered_version:'v2'},
                {...base, run:'r2', received:100}]
  const x = receiptSummary(rows)
  assert.equal(x.received, 2)
  assert.equal(x.pending, 2)
  assert.equal(x.duplicates, 1)
  assert.equal(x.p95Ms, 55)
  assert.deepEqual(x, receiptSummary(rows.toReversed()))
  assert.equal(JSON.stringify(x).includes('item'), false)
})

test('unknown or contradictory time cannot be inferred as a successful receipt', () => {
  const x = receiptSummary([{...base, received:155}, {...base, received:150},
                            {...base, received:99}, {...base, received:undefined}, null])
  assert.equal(x.conflicts, 1)
  assert.equal(x.invalid, 3)
  assert.equal(x.received, 0)
  assert.equal(x.p95Ms, null)
  assert.equal(receiptSummary([]).p95Ms, null)
})

test('receipt CLI runs only the requested analysis and does not echo source data', () => {
  const script = fileURLToPath(new URL('insight_pilot.mjs', import.meta.url))
  const run = input => spawnSync(process.execPath, [script, '--receipts'], {input, encoding:'utf8'})
  const observed = run(JSON.stringify([base]))
  assert.equal(observed.status, 0)
  assert.deepEqual(JSON.parse(observed.stdout), {receipts:receiptSummary([base])})
  const invalid = run('sensitive sentinel')
  assert.notEqual(invalid.status, 0)
  assert.equal((invalid.stdout + invalid.stderr).includes('sentinel'), false)
})
