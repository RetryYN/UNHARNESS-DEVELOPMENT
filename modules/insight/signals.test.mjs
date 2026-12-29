import test from 'node:test'
import assert from 'node:assert/strict'
import { selectors, summarize } from './signals.mjs'

const pick = Object.fromEntries(selectors.map(s => [s.id, s.choose]))
const candidates = [
  {id:'A', version:1, tags:['monitor', 'mobile']},
  {id:'B', version:2, tags:['reply', 'desktop']},
  {id:'C', version:1, tags:['monitor', 'desktop']}
]
const base = {candidates, task:'reply', device:'mobile'}
const event = (trial, kind, ms, patch={}) => ({
  schema:1, trial, kind, ms, task:'reply', device:'mobile',
  view:'A', version:1, selector:'research', ...patch
})

test('research ranks by task, device and original order, including a previously unseen view', () => {
  assert.equal(pick.research(base).id, 'B')
  assert.equal(pick.research({...base, task:'monitor'}).id, 'A')
  const more = Object.freeze([...candidates, {id:'new', version:4, tags:['reply', 'mobile']}])
  assert.equal(pick.research({...base, candidates:more}).id, 'new')
  for (const s of selectors) {
    assert.throws(() => s.choose({...base, candidates:[]}), RangeError)
  }
})

test('preference points are limited to offered views, and ties use task fit', () => {
  const choose = votes => pick.feeling({...base, votes}).id
  assert.equal(choose({A:3,B:1,other:5}), 'A')
  assert.equal(choose({A:3,B:3}), 'B')
  assert.equal(choose({A:NaN,B:0,C:Infinity}), 'B')
  assert.equal(choose(), 'B')
})

test('group by task, device, view and version with a separate selector breakdown', () => {
  const events = []
  for (const [i, patch] of [{},{selector:'feeling'},{task:'monitor'},{device:'desktop'},{version:2},{view:'B'}].entries()) {
    const key = String(i)
    events.push(event(key, 'start', 0, patch), event(key, 'finish', 10+i, patch))
  }
  const {stats, bySelector, invalid} = summarize(events)
  assert.equal(invalid, 0)
  assert.equal(stats.length, 5)
  assert.equal(bySelector.length, 6)
  assert.deepEqual(stats[0], {device:'mobile',task:'reply',view:'A',version:1,
    starts:2, finished:2, wrong:0, cancelled:0, medianMs:10.5})
  assert.equal(bySelector[1].selector, 'feeling')
})

test('partial trials are missing, cancellations are not finishes, and errors count once per trial', () => {
  const {stats, invalid} = summarize([
    event('partial','start',0), event('p','start',0), event('q','start',0),
    event('p','wrong',2), event('q','wrong',3), event('q','wrong',5),
    event('p','cancel',7), event('q','finish',15),
    event('other','start',0,{device:'desktop'})
  ])
  assert.equal(invalid, 0)
  assert.deepEqual(stats[0], {device:'mobile',task:'reply',view:'A',version:1,
    starts:3, finished:1, wrong:2, cancelled:1, medianMs:15})
  assert.equal(stats[1].medianMs, null)
})

test('foreign, conflicting, duplicate and reversed events cannot double count or change attribution', () => {
  const events = [
    event('x','finish',3), event('a','start',0), event('a','start',0),
    ...[{task:'monitor'},{view:'another'},{selector:'insight'},{version:2},{device:'desktop'}]
      .map(patch => event('a','finish',1,patch)),
    event('a','wrong',3), event('a','finish',2), event('a','finish',8),
    event('a','finish',8), event('a','cancel',9)
  ]
  const {stats, invalid} = summarize(events)
  assert.equal(invalid, events.length - 3)
  assert.deepEqual(stats, [{device:'mobile',task:'reply',view:'A',version:1,
    starts:1, finished:1, wrong:1, cancelled:0, medianMs:8}])
})

test('unknown signals do not leak into the aggregate', () => {
  const bad = [null, {}, ...[{trial:''},{view:null},{version:NaN},{selector:1},{schema:2},
    {task:'x'},{device:'x'},{kind:'x'},{ms:-1},{ms:1},{ms:0.1},{ms:Infinity}]
      .map(p => event('x','start',0,p))]
  assert.deepEqual(summarize(bad), {invalid:bad.length, stats:[], bySelector:[]})
})

function sample(view, version, medianMs, patch={}) {
  return {task:'reply',device:'mobile',starts:3,finished:3,wrong:0,cancelled:0,
    view,version,medianMs,...patch}
}

test('insight prioritizes fewer wrong trials over speed, then completion, then duration', () => {
  const choose = stats => pick.insight({...base,stats}).id
  const a = sample('A',1,20)
  const b = sample('B',2,1)
  assert.equal(choose([a,{...b,wrong:1}]), 'A')
  assert.equal(choose([a,{...b,finished:2,cancelled:1}]), 'A')
  assert.equal(choose([a,b]), 'B')
  assert.equal(choose([a,{...b,wrong:1},{...a,view:'C',medianMs:10}]), 'C')
  assert.equal(choose([{...a,wrong:1,starts:9,finished:9},{...b,wrong:1}]), 'A')
})

test('missing, sparse, invalid and mismatched observations never count as evidence for a switch', () => {
  const a = sample('A',1,1)
  const b = sample('B',2,50)
  for (const patch of [{starts:2,finished:2},{starts:4},{wrong:-1},{medianMs:null},
    {finished:0,cancelled:3},{medianMs:NaN},{version:4},{device:'desktop'},
    {task:'monitor'}, {view:'gone'}]) {
    assert.equal(pick.insight({...base, stats:[{...a,...patch},b]}).id, 'B')
  }
  assert.equal(pick.insight({...base,stats:[a]}).id, 'B')
  assert.equal(pick.insight(base).id, 'B')
})
