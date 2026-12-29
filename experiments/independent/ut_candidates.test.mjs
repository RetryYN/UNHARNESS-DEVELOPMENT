// 合成の候補と、一箇所だけ弱めた候補を比べる。実物の実装やホストは使わない。
import assert from 'node:assert/strict'
import {spawnSync} from 'node:child_process'
import {cpSync, mkdtempSync, readFileSync, rmSync, writeFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {fileURLToPath} from 'node:url'
import {test} from 'node:test'

const SAMPLE = fileURLToPath(new URL('fixtures/candidate/',import.meta.url))
const start = (script,...args) => spawnSync(process.execPath,['--no-warnings','--experimental-vm-modules',
  fileURLToPath(new URL(script,import.meta.url)),...args],{encoding:'utf8'})

function weakened(script, file, from, to) {
  const dir = mkdtempSync(join(tmpdir(),'candidate-'))
  try {
    cpSync(SAMPLE,dir,{recursive:true})
    const text = readFileSync(join(dir,file),'utf8')
    assert.equal(text.split(from).length,2,from)
    writeFileSync(join(dir,file),text.replace(from,()=>to))
    const unpinned = start(script,dir)
    assert.equal(unpinned.status,2)
    const run = start(script,dir,unpinned.stderr.match(/[0-9a-f]{64}/)[0])
    if (!run.stdout) throw Error(run.stderr)
    assert.equal(run.status,1,run.stderr)
    return JSON.parse(run.stdout).cases.filter(c=>!c.ok).map(c=>c.name.split(' ')[0])
  } finally { rmSync(dir,{recursive:true,force:true}) }
}

test('合成の候補は全ての反例を通る', () => {
  for (const [script,count] of [['ut_candidates.mjs',10],['ut_followup.mjs',4]]) {
    const run = start(script)
    assert.equal(run.status,0,run.stdout+run.stderr)
    const {synthetic,cases} = JSON.parse(run.stdout)
    assert.deepEqual([synthetic,cases.length,cases.every(c=>c.ok)],[true,count,true])
  }
})

test('弱めた候補は対応する反例だけで不一致になる', () => {
  for (const [file,from,to,failed] of [
    ['review.ts','&& !coauthors.includes(family)','',['14']],
    ['review.ts','record.model?.startsWith(','record.editor.startsWith(',['14']],
    ['review.ts','return { code: 0, recorded: false }','return { code: 0, recorded: true }',['29']],
    ['review.ts','a.id === b.id && a.head === b.head','a.id === b.id',['19']],
    ['work.ts','JSON.stringify([n.producer, n.operation])','n.producer',['15']],
    ['work.ts','JSON.stringify([from, to, at, summary])','[from, to, at.slice(0, 19)].join()',['16']],
    ['work.ts','if (a.subject === subject) count','count',['17']],
    ['work.ts','reasons.filter((r) => r !== "terminal_missing")','[]',['18']],
    ['work.ts','!holder && !ahead.length ? "attempt" : waited >= limit ? "give_up" : "wait"',
      'waited >= limit ? "give_up" : holder || ahead.length ? "wait" : "attempt"',['28']],
  ]) assert.deepEqual(weakened('ut_candidates.mjs',file,from,to),failed,from)
})

test('切替え・受信・重複の弱い候補を検出する', () => {
  for (const [from,to,failed] of [
    ['if (JSON.stringify(current(root)) !== JSON.stringify(previous))','if (false)',['26']],
    ['else renameSync(old, `${root}/current`);','',['26']],
    ['if (!existsSync(binding)) { held.push(name); continue; }','if (!existsSync(binding)) { foreign += 1; continue; }',['27']],
    ['other.id !== request.id && ','',['30']],
  ]) assert.deepEqual(weakened('ut_followup.mjs','followup.ts',from,to),failed,from)
})

test('確認した版と違う入力や、許可していない入出力を実行しない', () => {
  assert.match(start('ut_candidates.mjs',SAMPLE,'0'.repeat(64)).stderr,/different source version/)
  assert.deepEqual(weakened('ut_candidates.mjs','review.ts','try { append(line); }',
    'try { append(line); appendFileSync("x", line); }'),['29','差し替えていない入出力を呼ばない'])
  assert.throws(()=>weakened('ut_candidates.mjs','review.ts','"node:fs"','"node:child_process"'),/unlisted import/)
})
