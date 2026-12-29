// Node 24 に同梱された構文解析器を試験だけで使う。追加の取得やリポジトリへの同梱はしない。
import assert from 'node:assert/strict'
import {execFileSync, spawnSync} from 'node:child_process'
import {mkdirSync, mkdtempSync, rmSync, writeFileSync} from 'node:fs'
import {tmpdir} from 'node:os'
import {dirname, join} from 'node:path'
import {fileURLToPath} from 'node:url'
import {test} from 'node:test'

const registry = new URL('./cms_registry.mjs', import.meta.url).href
const read = `import {createRequire} from 'node:module'
import {reader} from ${JSON.stringify(registry)}
const {parse} = createRequire(import.meta.url)('internal/deps/acorn/acorn/dist/acorn')
const {files, ...options} = JSON.parse(process.argv[1])
console.log(JSON.stringify(files.flatMap(reader(parse, options))))`

function titles(sources, files=['a.test.ts'], prefixes) {
  const root = mkdtempSync(join(tmpdir(),'registry-'))
  try {
    for (const [name,text] of Object.entries(sources)) {
      mkdirSync(dirname(join(root,name)),{recursive:true})
      writeFileSync(join(root,name),text)
    }
    const run = spawnSync(process.execPath,['--expose-internals','--input-type=module','-e',read,
      JSON.stringify({root,files,prefixes})],{encoding:'utf8'})
    if (run.status) throw Error(run.stderr)
    return JSON.parse(run.stdout)
  } finally { rmSync(root,{recursive:true,force:true}) }
}
const names = rows => rows.map(r=>r.names.join(' > '))

test('表・入れ子・型・別ファイルの定数から登録名を読む', () => {
  const rows = titles({
    'fixtures/cases.ts': `export const cases: {name: string}[] = [{name:'one'}, ...[{name:'two'}]]`,
    'a.test.ts': `import {cases as rows} from './fixtures/cases.ts'
import {describe, test} from 'node:test'
throw new Error('must not run')
describe('suite', () => { for (const {name} of rows) test('case ' + name, () => {}) })
const table = {x: 1, y: 2}
for (const [key, n] of Object.entries(table)) test(\`\${key}=\${n}\`, async t => { await t.test('inner', () => {}) })
test(demo('page'), () => {})`,
  },['a.test.ts'],{demo:'<root>/demo/'})
  assert.deepEqual(names(rows),['suite','suite > case one','suite > case two','x=1','x=1 > inner','y=2','y=2 > inner','<root>/demo/page'])
  assert.deepEqual(rows.filter(r=>r.suite).map(r=>r.line),[4])
})

test('静的に決まらない登録を推測しない', () => {
  for (const [body,reason] of [
    ['test(process.env.NAME, () => {})','unresolved test name'], ['for (const x of load()) test(x, () => {})','unresolved cases'],
    ["test.each([1])('n', () => {})",'unsupported registration'], ["['a'].forEach(x => test(x, () => {}))",'unsupported registration'],
    ["if (process.env.CI) test('ci', () => {})",'unsupported registration'], ['const x = 1','no registrations'],
    ["const rows = ['a']; rows.push(load()); for (const x of rows) test(x, () => {})",'unresolved cases'],
    ["let name = 'a'; name = load(); test(name, () => {})",'unresolved test name'],
    ["const name = 'a'; function add(name) { test(name, () => {}) }",'unresolved test name'],
  ]) assert.throws(()=>titles({'a.test.ts':body}),new RegExp(reason))
})

test('確認していない解析器を読み込まない', () => {
  const file = fileURLToPath(import.meta.url)
  assert.throws(()=>execFileSync(process.execPath,[fileURLToPath(registry),file,'0'.repeat(64)],
    {input:'{}',stdio:'pipe'}),/unreviewed parser/)
})
